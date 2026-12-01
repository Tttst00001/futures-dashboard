"""四周期状态机：30分 / 1小时 / 日线 / 周线。

判据只有一条，不加任何过滤：
    K > D 为多，K <= D 为空（KDJ 参数固定 21/21/21，seed=50）

三条消噪规则（顺序有意义）：
    1. 只用已走完的 K 线——未收完的那根直接剔除，避免同一根 K 上金叉死叉反复翻转。
    2. 状态只在交叉时翻转，中间的涨跌、放量、回撤都不改变状态。
    3. 周线必须收盘确认才算数：周中给的只是"未完成周"，不参与等级。

等级（方向永远由日线决定）：
    T0  30分与60分同时转向、且与日线相反，且都是近 3 根内交叉 —— 反转预备，只观察
    T1  日线有方向 —— 唯一可交易档
    T2  日线方向 + 周线（已收盘确认）同向 —— 趋势级
"""

import datetime as dt

from market_indicators import MIN_WEEKS, directions, kdj, last_cross, weekly_rows

PERIODS = ("m30", "h60", "day", "week")
PERIOD_LABEL = {"m30": "30分", "h60": "1小时", "day": "日线", "week": "周线"}

# 日线收盘界：15:05 之后当天那根才算走完
DAY_CLOSE = dt.time(15, 5)

# 夜盘起算点：20:00 之后的分钟线归属下一交易日
NIGHT_START = dt.time(20, 0)

# T0 要求 30/60 在近几根内完成交叉，否则视为老状态不算"预备"
T0_FRESH_BARS = 3


def _now(now=None):
    return now or dt.datetime.now()


def trading_day(stamp):
    """K 线时间戳 → 所属交易日。

    夜盘（20:00 之后）归属下一个交易日：12-01 22:00 那根属于 12-02 的交易日。
    周五夜盘归下周一。不做这一步，回放和标注会整体错开一个交易日。
    """
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return dt.date.fromisoformat(str(stamp)[:10])
    if moment.time() < NIGHT_START:
        return moment.date()
    day = moment.date() + dt.timedelta(days=1)
    while day.weekday() >= 5:
        day += dt.timedelta(days=1)
    return day


def trim_incomplete(rows, period, now=None):
    """剔除尚未走完的最后一根 K。

    日线：当天那根在 15:05 前不算数。
    分钟线：时间戳晚于当前时刻的那根不算数（新浪给的是区间结束时间）。
    """
    if not rows:
        return rows
    now = _now(now)
    last = rows[-1]["date"]
    if period == "daily":
        if last[:10] == now.date().isoformat() and now.time() < DAY_CLOSE:
            return rows[:-1]
        return rows
    try:
        stamp = dt.datetime.fromisoformat(last)
    except ValueError:
        return rows
    return rows[:-1] if stamp > now else rows


def state_of(rows):
    """单周期状态。dir 为 1 多 / 0 空 / None 数据不足。"""
    series = kdj(rows)
    empty = {"dir": None, "k": None, "d": None, "j": None, "ago": None, "bars": len(rows or []), "warm": False}
    if len(series) < 2:
        return dict(empty, warm=bool(rows))
    point = series[-1]
    flags = directions(series)
    return {
        "dir": flags[-1],
        "k": round(point["K"], 2),
        "d": round(point["D"], 2),
        "j": round(point["J"], 2),
        "ago": last_cross(series),
        "bars": len(rows),
        "warm": False,
    }


def split_weekly(day_rows, now=None):
    """拆出周线全量、以及"已收盘确认"的部分。

    最后一根若是本周且未到周五 15:05，视为未完成周，从确认序列里剔除。
    """
    weekly = weekly_rows(day_rows)
    now = _now(now)
    if not weekly:
        return weekly, weekly
    last_day = dt.date.fromisoformat(weekly[-1]["date"][:10])
    same_week = last_day.isocalendar()[:2] == now.date().isocalendar()[:2]
    friday_closed = now.weekday() == 4 and now.time() >= DAY_CLOSE
    if same_week and not friday_closed:
        return weekly, weekly[:-1]
    return weekly, weekly


def weekly_state(weekly_rows_full):
    """周线状态；周 K 不足以让 KDJ(21) 收敛时标 warm，不给方向。"""
    if len(weekly_rows_full) < MIN_WEEKS:
        return {"dir": None, "k": None, "d": None, "j": None, "ago": None, "bars": len(weekly_rows_full), "warm": True}
    return state_of(weekly_rows_full)


def _crossed(rows, period, now=None):
    """最后一根是否发生了方向翻转（与上一根比）。"""
    trimmed = trim_incomplete(rows, period, now)
    if len(trimmed) < 3:
        return False
    today = state_of(trimmed)["dir"]
    yesterday = state_of(trimmed[:-1])["dir"]
    return today is not None and yesterday is not None and today != yesterday


def evaluate(item, now=None):
    """单个品种的四周期状态与等级。item 需含 main_min30 / main_hourly / main_daily。"""
    now = _now(now)
    min30 = trim_incomplete(item.get("main_min30") or [], "30", now)
    hourly = trim_incomplete(item.get("main_hourly") or [], "60", now)
    daily = trim_incomplete(item.get("main_daily") or [], "daily", now)

    states = {
        "m30": state_of(min30),
        "h60": state_of(hourly),
        "day": state_of(daily),
    }
    weekly_full, weekly_confirmed = split_weekly(daily, now)
    states["week"] = weekly_state(weekly_full)
    week_confirmed = weekly_state(weekly_confirmed)
    # 周中时 week 是未完成周，只有 week_confirmed 参与评级
    states["week"]["pending"] = len(weekly_full) != len(weekly_confirmed)

    direction = states["day"]["dir"]
    level = None
    if direction is not None:
        level = "T2" if week_confirmed["dir"] == direction else "T1"

    opposite = None if direction is None else 1 - direction
    t0 = False
    if opposite is not None:
        m30, h60 = states["m30"], states["h60"]
        t0 = (
            m30["dir"] == opposite
            and h60["dir"] == opposite
            and (m30["ago"] is not None and m30["ago"] <= T0_FRESH_BARS)
            and (h60["ago"] is not None and h60["ago"] <= T0_FRESH_BARS)
        )

    crosses = {
        "m30": _crossed(item.get("main_min30") or [], "30", now),
        "h60": _crossed(item.get("main_hourly") or [], "60", now),
        "day": _crossed(item.get("main_daily") or [], "daily", now),
    }

    return {
        "states": states,
        "week_confirmed": week_confirmed,
        "dir": direction,
        "level": level,
        "t0": t0,
        "t0_dir": opposite if t0 else None,
        "crosses": crosses,
    }


ARROW = {1: "▲", 0: "▼", None: "—"}
DIR_TEXT = {1: "多", 0: "空"}


def chain_text(result):
    """30✓60✓日✓周— 这种一行链条串。"""
    parts = []
    for key in PERIODS:
        state = result["states"].get(key) or {}
        if key == "week" and state.get("pending"):
            parts.append("周…")
        elif state.get("warm"):
            parts.append("周△" if key == "week" else f"{PERIOD_LABEL[key]}△")
        else:
            parts.append(f"{PERIOD_LABEL[key]}{ARROW.get(state.get('dir'), '—')}")
    return " ".join(parts)


def build_alert(item, result):
    """把单个品种的状态翻译成一条 Alert；无事件返回 None。"""
    day = result["states"]["day"]
    crosses = result["crosses"]
    level = result["level"]
    direction = result["dir"]
    contract = item.get("main_contract") or item.get("symbol")
    name = item.get("name")

    if crosses["day"] and direction is not None:
        if direction == 1:
            return {
                "theme": "warning", "kind": "T1", "code": item["code"], "name": name, "contract": contract,
                "title": f"↑多 {name} {contract}　日线转多",
                "detail": chain_text(result),
            }
        return {
            "theme": "error", "kind": "降级", "code": item["code"], "name": name, "contract": contract,
            "title": f"↓空 {name} {contract}　日线转空，多头链失效",
            "detail": chain_text(result),
        }

    week = result["week_confirmed"]
    if level == "T2" and week.get("dir") == direction and not week.get("pending"):
        return {
            "theme": "success", "kind": "T2", "code": item["code"], "name": name, "contract": contract,
            "title": f"{'↑多' if direction == 1 else '↓空'} {name} {contract}　周线确认，趋势级",
            "detail": chain_text(result),
        }

    if result["t0"]:
        side = result["t0_dir"]
        return {
            "theme": "info", "kind": "T0", "code": item["code"], "name": name, "contract": contract,
            "title": f"{'↑多' if side == 1 else '↓空'} {name} {contract}　30/60已转，日线未动",
            "detail": chain_text(result),
        }
    return None


ALERT_ORDER = {"降级": 0, "T1": 1, "T2": 2, "T0": 3}


def collect_alerts(products):
    """全市场扫一遍，按紧急度排序。products 是 analyze 后的产品列表。"""
    alerts = []
    for product in products:
        result = product.get("multiframe")
        if not result:
            continue
        item = {
            "code": product["code"], "name": product["name"],
            "main_contract": product.get("main_contract"), "symbol": product.get("symbol"),
        }
        alert = build_alert(item, result)
        if alert:
            alert["turnover_hint"] = abs(product.get("daily_change", {}).get(5) or 0)
            alerts.append(alert)
    alerts.sort(key=lambda a: (ALERT_ORDER.get(a["kind"], 9), -a["turnover_hint"]))
    return alerts
