import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import tempfile
import time
import urllib.request
from pathlib import Path

from market_config import DAILY_DIR, HOURLY_DIR, MAIN_MONTH_WINDOW, MARKET_DATA_DIR, MIN30_DIR, PRODUCTS

SINA_DAILY = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_data_=/InnerFuturesNewService.getDailyKLine?symbol={symbol}"
SINA_MIN60 = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_data_=/InnerFuturesNewService.getFewMinLine?symbol={symbol}&type=60"
SINA_MIN30 = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_data_=/InnerFuturesNewService.getFewMinLine?symbol={symbol}&type=30"

TTL_BY_PERIOD = {"daily": 6 * 3600, "60": 30 * 60, "30": 30 * 60}


def daily_is_fresh(path):
    """日线一天一次：今天的 bar 已入库，或现在还没收盘（昨天的就是最新），或今天已经抓过。"""
    rows = load_json(path, [])
    if not rows:
        return False
    if rows[-1]["date"] == dt.date.today().isoformat():
        return True
    if dt.datetime.now().hour < 16:
        return True
    return path.stat().st_mtime >= time.mktime(dt.date.today().timetuple())


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def fetch_sina(symbol, period, retries=2):
    if period == "daily":
        api = SINA_DAILY
    elif period == "30":
        api = SINA_MIN30
    else:
        api = SINA_MIN60
    url = api.format(symbol=symbol)
    last_error = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", "ignore")
            match = re.search(r"\((\[.*\])\)", text, re.S)
            if not match:
                raise RuntimeError("新浪响应格式异常")
            rows = json.loads(match.group(1))
            return normalize_rows(rows, period)
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last_error))


def normalize_rows(rows, period):
    out = []
    for row in rows:
        try:
            date = str(row["d"])
            if period == "daily":
                date = date[:10]
            out.append({
                "date": date,
                "open": float(row["o"]),
                "high": float(row["h"]),
                "low": float(row["l"]),
                "close": float(row["c"]),
                "volume": float(row["v"]),
                "hold": float(row["p"]) if row.get("p") not in (None, "") else None,
                "settle": float(row["s"]) if row.get("s") not in (None, "") else None,
            })
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda x: x["date"])
    return out


def candidate_symbols(code, ref_date, window=MAIN_MONTH_WINDOW):
    out = []
    for offset in range(window):
        total = ref_date.month - 1 + offset
        out.append(f"{code}{(ref_date.year + total // 12) % 100:02d}{total % 12 + 1:02d}")
    return out


def contract_month(symbol, code):
    """合约 YYMM 转成连续月份序号（从 0 起算），用于判断近月/远月。"""
    match = re.fullmatch(re.escape(code) + r"(\d{2})(\d{2})", symbol or "")
    if not match:
        return None
    return (2000 + int(match.group(1))) * 12 + int(match.group(2)) - 1


def forward_symbols(code, symbol, count):
    """返回 symbol 之后 count 个自然月的合约代码。"""
    key = contract_month(symbol, code)
    if key is None:
        return []
    return [f"{code}{(key + step) // 12 % 100:02d}{(key + step) % 12 + 1:02d}" for step in range(1, count + 1)]


def is_later_contract(symbol, main, code):
    """次主力必须严格晚于主力：早于或等于主力的合约已进入交割路径，图表没有参考价值。"""
    key, main_key = contract_month(symbol, code), contract_month(main, code)
    return key is not None and main_key is not None and key > main_key


def rank_contracts(rows_by_symbol, tie_ratio=0.15):
    """按最新一日持仓量排序；前两名持仓接近时，主力改取成交量更大者。

    不用单日成交量作主判据：换月期旧合约靠清仓刷量，成交量会短暂虚高——RB2701 在 11-30
    冲到 749,572 手，次日腰斩到 362,706 手，足以把旧合约顶成主力，导致换月滞后一整天。
    持仓量是"资金还在不在场内"的直接度量，换月时随仓位迁移单调下降，刷量干扰不到它。
    """
    scored = []
    for symbol, rows in rows_by_symbol.items():
        if not rows:
            continue
        last = rows[-1]
        scored.append((symbol, float(last.get("hold") or 0.0), float(last.get("volume") or 0.0)))
    if not scored:
        return []
    scored.sort(key=lambda item: (item[1], item[2]), reverse=True)
    main = scored[0][0]
    if len(scored) > 1 and scored[0][1] > 0:
        best, runner_up = scored[0], scored[1]
        if (best[1] - runner_up[1]) / best[1] < tie_ratio:
            main = runner_up[0] if runner_up[2] >= best[2] else best[0]
    ordered = [item for item in scored if item[0] == main]
    ordered.extend(item for item in scored if item[0] != main)
    return [
        {"contract": symbol, "open_interest": hold, "volume": volume}
        for symbol, hold, volume in ordered
    ]


def pick_by_open_interest(rows_by_symbol, tie_ratio=0.15):
    ranked = rank_contracts(rows_by_symbol, tie_ratio)
    return ranked[0]["contract"] if ranked else None


def discover_contracts(product, ref_date, window=MAIN_MONTH_WINDOW, ahead_months=6):
    code = product["code"]
    rows_by_symbol = {}
    failures = []
    symbols = candidate_symbols(code, ref_date, window)
    for symbol in symbols:
        try:
            rows_by_symbol[symbol] = fetch_sina(symbol, "daily")
        except Exception as exc:
            failures.append(f"{symbol}:{exc}")
    ranked = rank_contracts(rows_by_symbol)
    if not ranked:
        raise RuntimeError(" ".join(failures) or "没有可用候选合约")
    main = ranked[0]["contract"]
    # 主力落在候选窗口尾部时（如 RU 12 月的主力已是次年 05），窗口里没有更远的月份，
    # 补抓主力之后的月份，否则"次主力"只能取到即将交割的旧合约。
    main_key = contract_month(main, code)
    last_key = contract_month(symbols[-1], code)
    if main_key is not None and last_key is not None and main_key >= last_key - 2:
        extra = [s for s in forward_symbols(code, main, ahead_months) if s not in rows_by_symbol]
        for symbol in extra:
            try:
                rows_by_symbol[symbol] = fetch_sina(symbol, "daily", retries=0)
            except Exception:
                rows_by_symbol.pop(symbol, None)
        if rows_by_symbol:
            ranked = rank_contracts(rows_by_symbol)
            main = ranked[0]["contract"]
    main = ranked[0]["contract"]
    secondary = next(
        (item["contract"] for item in ranked[1:] if is_later_contract(item["contract"], main, code)),
        None,
    )
    return {"main": main, "secondary": secondary, "candidates": ranked}


def discover_main_contract(product, ref_date, window=MAIN_MONTH_WINDOW):
    return discover_contracts(product, ref_date, window)["main"]


def update_main_contracts(products=None, force=False, max_workers=4, ref_date=None):
    path = MARKET_DATA_DIR / "main_contract.json"
    cache = load_json(path, {}) or {}
    contracts = dict(cache.get("contracts") or {})
    secondary_contracts = dict(cache.get("secondary_contracts") or {})
    errors = []
    selected = PRODUCTS if products is None else products
    missing = [
        p for p in selected
        if p["code"] not in contracts or p["code"] not in secondary_contracts
    ]
    # 旧缓存里可能留着"次主力早于主力"的错误结果，遇到就重新识别
    stale_secondary = [
        p for p in selected
        if contracts.get(p["code"]) and secondary_contracts.get(p["code"])
        and not is_later_contract(secondary_contracts[p["code"]], contracts[p["code"]], p["code"])
    ]
    if force or not contracts or not secondary_contracts or missing or stale_secondary or not is_fresh(path, 6 * 3600):
        ref_date = ref_date or dt.date.today()
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(discover_contracts, p, ref_date): p for p in selected}
            for future in concurrent.futures.as_completed(futures):
                product = futures[future]
                try:
                    result = future.result()
                    contracts[product["code"]] = result["main"]
                    secondary_contracts[product["code"]] = result.get("secondary")
                except Exception as exc:
                    errors.append({"code": product["code"], "error": str(exc)})
        if errors:
            # 换月识别失败多是单次请求抖动：只把失败的品种再跑一遍
            time.sleep(2)
            for item in list(errors):
                product = next((p for p in selected if p["code"] == item["code"]), None)
                if product is None:
                    continue
                try:
                    result = discover_contracts(product, ref_date)
                    contracts[product["code"]] = result["main"]
                    secondary_contracts[product["code"]] = result.get("secondary")
                    errors.remove(item)
                except Exception as exc:
                    item["error"] = str(exc)
        atomic_json(path, {
            "generated_at": now_iso(),
            "ref_date": str(ref_date),
            "contracts": contracts,
            "secondary_contracts": secondary_contracts,
        })
    return contracts, secondary_contracts, errors


def cache_path(symbol, period):
    directory = {"daily": DAILY_DIR, "60": HOURLY_DIR, "30": MIN30_DIR}[period]
    return directory / f"{symbol}.json"


def merge_rows(existing, incoming):
    merged = {}
    for row in existing or []:
        merged[row["date"]] = row
    for row in incoming:
        merged[row["date"]] = row
    return [merged[key] for key in sorted(merged)]


def is_fresh(path, ttl_seconds):
    return path.exists() and time.time() - path.stat().st_mtime < ttl_seconds


def update_one(symbol, period, force=False):
    path = cache_path(symbol, period)
    fresh = daily_is_fresh(path) if period == "daily" else is_fresh(path, TTL_BY_PERIOD[period])
    if not force and fresh:
        rows = load_json(path, [])
        return {"symbol": symbol, "period": period, "status": "fresh", "rows": len(rows), "path": str(path)}
    try:
        incoming = fetch_sina(symbol, period)
        existing = load_json(path, [])
        rows = merge_rows(existing, incoming)
        atomic_json(path, rows)
        return {
            "symbol": symbol, "period": period, "status": "updated", "rows": len(rows),
            "latest": rows[-1]["date"] if rows else None, "path": str(path),
        }
    except Exception as exc:
        rows = load_json(path, [])
        return {
            "symbol": symbol, "period": period, "status": "stale" if rows else "error",
            "rows": len(rows), "error": str(exc), "path": str(path),
        }


RETRY_PASSES = 2   # 抓取失败后单独补抓的轮数：只重试失败项，不动已成功的缓存


def run_jobs(jobs, force, max_workers):
    results = []
    if not jobs:
        return results
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(update_one, symbol, period, force) for symbol, period in jobs]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())
    return results


def update_market(symbols=None, force=False, max_workers=4):
    selected = [p for p in PRODUCTS if symbols is None or p["symbol"] in symbols or p["code"] in symbols]
    missing = set(symbols or []) - {p["symbol"] for p in selected} - {p["code"] for p in selected}
    if missing:
        raise ValueError("未知品种: " + ", ".join(sorted(missing)))
    MARKET_DATA_DIR.mkdir(parents=True, exist_ok=True)
    contracts, secondary_contracts, contract_errors = update_main_contracts(selected, force, max_workers)
    jobs = []
    for product in selected:
        jobs.append((product["symbol"], "daily"))
        jobs.append((product["symbol"], "60"))
        main = contracts.get(product["code"])
        secondary = secondary_contracts.get(product["code"])
        if main:
            jobs.extend([(main, "daily"), (main, "60"), (main, "30")])
        if secondary and secondary != main:
            jobs.extend([(secondary, "daily"), (secondary, "60"), (secondary, "30")])
    results = run_jobs(jobs, force, max_workers)
    for attempt in range(1, RETRY_PASSES + 1):
        failed = sorted({(r["symbol"], r["period"]) for r in results if r["status"] in ("stale", "error")})
        if not failed:
            break
        time.sleep(2.0 * attempt)
        retried = run_jobs(failed, True, min(max_workers, len(failed)) or 1)
        by_key = {(r["symbol"], r["period"]): r for r in results}
        by_key.update({(r["symbol"], r["period"]): r for r in retried})
        results = list(by_key.values())
    manifest = load_json(MARKET_DATA_DIR / "manifest.json", {"entries": {}, "errors": []})
    entries = manifest.setdefault("entries", {})
    errors = []
    for result in results:
        entry = entries.setdefault(result["symbol"], {})
        period = {"60": "hourly", "30": "min30"}.get(result["period"], result["period"])
        entry[period] = {k: v for k, v in result.items() if k not in ("symbol", "period")}
        if result["status"] in ("stale", "error"):
            errors.append(result)
    manifest.update({
        "source": "新浪财经",
        "generated_at": now_iso(),
        "selected_count": len(selected),
        "main_contracts": contracts,
        "secondary_contracts": secondary_contracts,
        "contract_errors": contract_errors,
        "errors": errors,
    })
    atomic_json(MARKET_DATA_DIR / "manifest.json", manifest)
    return manifest, selected


def tail(symbol, period, bars=None):
    """取缓存尾部若干根；bars 为 None 时返回全部历史。

    主力日线必须走全量：周线由日线合成，截断日线会让周K少掉开头几周，
    KDJ(21,21,21) 的预热段被改写，方向可能直接翻反（i2701 曾因此由空翻多）。
    """
    if not symbol:
        return []
    rows = load_json(cache_path(symbol, period), [])
    return rows if bars is None else rows[-bars:]


def closed_intraday(rows, now=None):
    """只留已经收完的分钟 K。

    新浪的 60/30 分钟线按区间结束时刻打戳，正在走的那根一开盘就带着"未来"
    时间返回（10:05 抓到的最后一根标的是 11:15）。这里按"时间戳晚于当前时刻
    的一律丢掉"逐根过滤，与 market_multiframe.trim_incomplete 同一口径，只是
    不依赖"只有最后一根超前"这个前提。
    """
    now = now or dt.datetime.now()
    keep = []
    for row in rows or []:
        try:
            stamp = dt.datetime.fromisoformat(str(row.get("date")))
        except (TypeError, ValueError):
            keep.append(row)
            continue
        if stamp <= now:
            keep.append(row)
    return keep


def build_raw_snapshot(products, daily_bars=300, hourly_bars=180, main_daily_bars=None, main_intraday_bars=1023):
    manifest = load_json(MARKET_DATA_DIR / "manifest.json", {})
    contract_cache = load_json(MARKET_DATA_DIR / "main_contract.json", {}) or {}
    contracts = manifest.get("main_contracts") or contract_cache.get("contracts", {})
    secondary_contracts = manifest.get("secondary_contracts") or contract_cache.get("secondary_contracts", {})
    now = dt.datetime.now()
    items = []
    missing = []
    for product in products:
        daily = load_json(cache_path(product["symbol"], "daily"), [])
        if not daily:
            missing.append(product["symbol"])
            continue
        main = contracts.get(product["code"])
        secondary = secondary_contracts.get(product["code"])
        if not main or not secondary or not is_later_contract(secondary, main, product["code"]):
            secondary = None
        items.append({
            **product,
            "main_contract": main,
            "secondary_contract": secondary,
            "daily": daily[-daily_bars:],
            "hourly": closed_intraday(load_json(cache_path(product["symbol"], "60"), [])[-hourly_bars:], now),
            "main_daily": tail(main, "daily", main_daily_bars),
            "main_hourly": closed_intraday(tail(main, "60", main_intraday_bars), now),
            "main_min30": closed_intraday(tail(main, "30", main_intraday_bars), now),
            "secondary_daily": tail(secondary, "daily", main_daily_bars),
            "secondary_hourly": closed_intraday(tail(secondary, "60", main_intraday_bars), now),
            "secondary_min30": closed_intraday(tail(secondary, "30", main_intraday_bars), now),
        })
    return {
        "generated_at": now_iso(),
        "source": "新浪财经",
        "continuous_contract": True,
        "products": items,
        "missing": missing,
        "status": manifest,
    }


def main():
    parser = argparse.ArgumentParser(description="抓取期货主力合约与连续合约的日线、60分钟、30分钟数据")
    parser.add_argument("--symbols", help="逗号分隔的品种代码或新浪代码，如 RB,I0,IF0")
    parser.add_argument("--force", action="store_true", help="忽略缓存强制更新")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    symbols = [x.strip() for x in args.symbols.split(",") if x.strip()] if args.symbols else None
    manifest, selected = update_market(symbols, args.force, args.workers)
    errors = manifest.get("errors", [])
    identified = [p for p in selected if manifest.get("main_contracts", {}).get(p["code"])]
    print(f"更新完成: {len(selected)} 个品种, 主力合约 {len(identified)} 个, 数据任务失败 {len(errors)} 个")
    if manifest.get("contract_errors"):
        print("主力合约识别失败（沿用上一次结果）:")
        for error in manifest["contract_errors"]:
            print(f"  {error['code']}: {error['error']}")
    if errors:
        print("以下数据保留了旧缓存或抓取失败:")
        for error in errors:
            print(f"  {error['symbol']} {error['period']}: {error.get('error', error['status'])}")


if __name__ == "__main__":
    main()
