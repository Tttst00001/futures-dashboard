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
    m30, h60 = states["m30"], states["h60"]
    def fresh(state):
        return state["dir"] is not None and state["ago"] is not None and state["ago"] <= T0_FRESH_BARS
    m30_flip = opposite is not None and m30["dir"] == opposite and fresh(m30)
    h60_flip = opposite is not None and h60["dir"] == opposite and fresh(h60)
    # 同一件事有两个方向，语义完全不同，必须分开：
    #   日线空 + 30/60 转多 → 观察池，是向上链条的前兆
    #   日线多 + 60 分转空  → 预警，是已有链条开始走坏（60 分是链条第二环）
    t0 = direction == 0 and m30_flip and h60_flip
    warn = direction == 1 and h60_flip

    crosses = {
        "m30": _crossed(item.get("main_min30") or [], "30", now),
        "h60": _crossed(item.get("main_hourly") or [], "60", now),
        "day": _crossed(item.get("main_daily") or [], "daily", now),
    }
    # 周线翻转只看已收完的周，否则每周一开盘都会误报一次
    crosses["week"] = False
    if len(weekly_confirmed) >= MIN_WEEKS + 1:
        crosses["week"] = state_of(weekly_confirmed)["dir"] != state_of(weekly_confirmed[:-1])["dir"]

    def cross_date(rows, state):
        """最近一次交叉那根的日期；同一天多次构建靠它去重。"""
        ago = state.get("ago")
        if ago is None or ago >= len(rows):
            return None
        return str(rows[-1 - ago].get("date"))[:10]

    day_cross_date = cross_date(daily, states["day"])
    week_cross_date = cross_date(weekly_confirmed, week_confirmed) if weekly_confirmed else None

    def turn_of(rows, state):
        """某一环是哪根、哪天转的。date 用原始时间戳，便于看出夜盘还是日盘。"""
        ago = state.get("ago") if state else None
        if ago is None or ago >= len(rows):
            return None
        row = rows[-1 - ago]
        return {"dir": state.get("dir"), "date": str(row.get("date"))[:16], "bars": ago}

    turns = {
        "m30": turn_of(min30, states["m30"]),
        "h60": turn_of(hourly, states["h60"]),
        "day": turn_of(daily, states["day"]),
        "week": turn_of(weekly_confirmed, week_confirmed) if weekly_confirmed else None,
    }

    day_k, day_d = states["day"].get("k"), states["day"].get("d")
    week_dir = week_confirmed.get("dir")
    side = "多" if direction == 1 else "空"
    kd = f"K {day_k:.2f} / D {day_d:.2f}" if day_k is not None and day_d is not None else ""
    # 文案优先级跟告警一致：链条走坏先说，其次是观察池，最后才是等级
    if warn:
        verdict = "日线还多，60 分已转空，链条回退一环"
        invalid = "60 分重新转多并站住，预警解除"
    elif t0:
        verdict = "30/60 已转多，日线未动，观察池"
        invalid = "30 分或 60 分任一回头，即退出观察池"
    elif level == "T2":
        verdict = f"日线与周线同为{side}，链条完整"
        invalid = f"日线收盘 K 反向穿越 D 即降级，周线转空即摘 T2。{kd}".strip("。")
    elif level == "T1":
        week_text = "周线反向，只算候选" if week_dir is not None else "周线样本不足"
        verdict = f"日线转{side}，{week_text}"
        move = "跌回 D 下方" if direction == 1 else "升破 D 上方"
        invalid = f"日线收盘{move}即失效。{kd}".strip("。")
    elif level is not None:
        verdict = f"日线为{side}，低周期尚未跟上"
        invalid = "日线反向穿越即失效"
    else:
        verdict = "日线方向未明"
        invalid = "—"

    return {
        "states": states,
        "week_confirmed": week_confirmed,
        "dir": direction,
        "level": level,
        "t0": t0,
        "t0_dir": opposite if t0 else None,
        "warn": warn,
        "warn_dir": opposite if warn else None,
        "crosses": crosses,
        "day_cross_date": day_cross_date,
        "week_cross_date": week_cross_date,
        "turns": turns,
        "verdict": verdict,
        "invalid": invalid,
    }


ARROW = {1: "▲", 0: "▼", None: "—"}
DIR_TEXT = {1: "多", 0: "空"}


def chain_text(result):
    """30▲ 1小时▲ 日线▲ 周▲ 这种一行链条串。

    周线显示的是「已收完那一周」的方向，本周未收盘时补一个省略号，
    避免出现"周…"却已经给了 T2 的自相矛盾。
    """
    parts = []
    for key in PERIODS:
        state = result["states"].get(key) or {}
        if key == "week":
            if state.get("warm"):
                parts.append("周△")
                continue
            confirmed = result.get("week_confirmed") or {}
            arrow = ARROW.get(confirmed.get("dir"), "—")
            parts.append(f"周{arrow}" + ("…" if state.get("pending") else ""))
            continue
        parts.append(f"{PERIOD_LABEL[key]}{ARROW.get(state.get('dir'), '—')}")
    return " ".join(parts)


def build_alert(item, result, before=None):
    """把单个品种的状态变化翻译成一条 Alert；无事件返回 None。

    只报「变化」不报「现状」：T2 要求本周才确认，T0 要求上一次还没进观察池，
    否则每刷一次页面就会把同一件事重报一遍。
    """
    before = before or {}
    crosses = result["crosses"]
    level = result["level"]
    direction = result["dir"]
    contract = item.get("main_contract") or item.get("symbol")
    name = item.get("name")

    # 同一根日线的交叉只报一次：17:05 抓完日线报过之后，22:05 / 23:05 不再重报
    if crosses["day"] and direction is not None and before.get("day_cross_date") != result.get("day_cross_date"):
        if direction == 1:
            kind = level or "T1"
            desc = "日线转多，方向许可生效" + ("；周线同向，趋势级" if kind == "T2" else "")
            return {
                "theme": "success", "kind": kind, "level": kind, "code": item["code"], "name": name,
                "contract": contract, "desc": desc, "detail": chain_text(result),
            }
        return {
            "theme": "error", "kind": "降级", "code": item["code"], "name": name, "contract": contract,
            "desc": "日线转空，多头链失效", "detail": chain_text(result),
        }

    if (crosses.get("week") and level == "T2"
            and before.get("week_cross_date") != result.get("week_cross_date")):
        return {
            "theme": "success", "kind": "T2", "code": item["code"], "name": name, "contract": contract,
            "desc": "周线确认，升趋势级", "detail": chain_text(result),
        }

    # 日线还给方向、60 分先掉头：已有链条走坏，优先级排在开新仓之前
    if result.get("warn") and not before.get("warn"):
        return {
            "theme": "warning", "kind": "预警", "code": item["code"], "name": name, "contract": contract,
            "desc": "60分转向，多头链回退一环", "detail": chain_text(result),
        }

    if result["t0"] and not before.get("t0"):
        return {
            "theme": "info", "kind": "T0", "code": item["code"], "name": name, "contract": contract,
            "desc": "30/60转多，日线未动，进观察池", "detail": chain_text(result),
        }
    return None


ALERT_ORDER = {"降级": 0, "预警": 1, "T1": 2, "T2": 3, "T0": 4}


def collect_alerts(products, prev=None):
    """全市场扫一遍，只保留本次真正发生变化的，按紧急度排序。

    prev 是上一版快照的 code -> {level, dir, t0}，用于压掉重复的观察池提示。
    """
    prev = prev or {}
    alerts = []
    for product in products:
        result = product.get("multiframe")
        if not result:
            continue
        item = {
            "code": product["code"], "name": product["name"],
            "main_contract": product.get("main_contract"), "symbol": product.get("symbol"),
        }
        alert = build_alert(item, result, prev.get(product["code"]) or {})
        if alert:
            alert["turnover_hint"] = abs(product.get("daily_change", {}).get(5) or 0)
            alert["date"] = dt.date.today().isoformat()
            alert["price"] = product.get("close")
            alert["chg"] = (product.get("daily_change") or {}).get(1)
            alert["cross_days"] = (product.get("signal") or {}).get("cross_days")
            states = result.get("states") or {}
            alert["states"] = {
                "m30": (states.get("m30") or {}).get("dir"),
                "h60": (states.get("h60") or {}).get("dir"),
                "day": (states.get("day") or {}).get("dir"),
                # 周线显示已收完那一周，本周未收只是虚线标记
                "week": (result.get("week_confirmed") or {}).get("dir"),
            }
            alert["week_pending"] = bool((states.get("week") or {}).get("pending"))
            alerts.append(alert)
    alerts.sort(key=lambda a: (ALERT_ORDER.get(a["kind"], 9), -a["turnover_hint"]))
    return alerts


def previous_levels(snapshot):
    """从上一版快照里抽出用于比对的状态，只留比对需要的字段。"""
    levels = {}
    for product in (snapshot or {}).get("products", []):
        frame = product.get("multiframe") or {}
        levels[product.get("code")] = {
            "level": frame.get("level"),
            "dir": frame.get("dir"),
            "t0": bool(frame.get("t0")),
            "warn": bool(frame.get("warn")),
            "day_cross_date": frame.get("day_cross_date"),
            "week_cross_date": frame.get("week_cross_date"),
        }
    return levels
