"""细微结构信号筛查：等高双顶 / 等低双底。

与 Brooks 计划互补：Brooks 计划要等信号棒触发才给止损，这里只负责把
「两个摆动极值几乎等高/等低」这类容易被漏看的结构筛出来，标出方向、
颈线、失效位和量度目标，最终是否交易由人决定。

口径（参数可调，默认值即上线口径）：
- 摆动点：分形，左右各 2 根。极值须不低于（不高于）窗口内全部 K 线，
  且严格高于（低于）右侧 2 根——平台等高时只认最后一根，与
  market_brooks.pivot 一致。EB2702 那种 22:00 冲高 9006 后快速回落的
  尖顶，左右邻居都更低，能被抓到；代价是第二个顶要等右侧 2 根走完
  才确认，forming 信号天然晚 2 根。
- 等高容忍：两顶（底）价差 <= max(1 tick, 价格的 0.05%)。
- 间隔：两顶（底）相距 min_gap..max_gap 根（小时线 5-80、日线 3-40，
  由调用方传入）。
- 中间回调深度：顶到颈线（两顶之间最低点）>= 价格的 0.8%，太浅的
  只是横盘噪声，不报。两顶之间若出现高于顶+容忍的更高点，也不算
  干净双顶，不报（双底镜像）。
- 失效：第二个顶之后任一根收盘站上顶+1 tick（双底：收盘跌破底-1
  tick），结构作废，不报。
- 过期：第二个顶距今 > max_age 根（小时线 120、日线 60）不报。
- 相关性：顶颈差 > 价格的 6% 的不算双顶（那是两段行情）；现价离顶（底）
  超过 2.5 倍顶颈差的视为已走远，不报。用 2026-12-14 本地缓存 215 个
  小时线文件试扫，不加这两条约 29% 文件命中、徽标满天飞；加上后明显收敛。

状态判定（按当前所处阶段，优先级从高到低）：
1. retest：已收盘破颈线，且最新收盘回到颈线 ±0.6% 内——破位后回测，
   是当前最可操作的状态，优先于 target_reached 展示（EB 即此类：
   量度目标已到、又回到颈线，标 retest，target_reached 字段仍为 True）。
2. target_reached：破颈线后极值已达量度目标（颈线 ∓ 顶颈差），
   且现价不在颈线附近——这一轮基本走完。
3. broken：已收盘破颈线，未达目标、也不在颈线附近。
4. forming：颈线未破，结构形成中。

多个候选只保留一个：先比状态优先级（retest > broken > forming >
target_reached），再比第二个顶（底）的新旧，最后比离现价远近。
"""

# 等高容忍（占价格比例）与中间回调最小深度
EQUAL_TOL_PCT = 0.0005
MIN_DEPTH_PCT = 0.008
MAX_HEIGHT_PCT = 0.06
MAX_DISTANCE_HEIGHTS = 2.5
# 回测判定带宽：现价距颈线 ±0.6% 内算回测
RETEST_BAND_PCT = 0.006

_STATUS_RANK = {"retest": 0, "broken": 1, "forming": 2, "target_reached": 3}


def _swings(rows, side):
    """分形摆动点。side=1 找摆动高点，side=-1 找摆动低点。

    返回 [(下标, 价格), ...]。极值须为左右各 2 根窗口内的最值，
    且严格胜过右侧 2 根（平台只认最后一根）。
    """
    key = "high" if side > 0 else "low"
    points = []
    for i in range(2, len(rows) - 2):
        price = rows[i][key]
        window = [rows[j][key] for j in range(i - 2, i + 3)]
        if side > 0:
            if price == max(window) and all(price > rows[j][key] for j in (i + 1, i + 2)):
                points.append((i, price))
        else:
            if price == min(window) and all(price < rows[j][key] for j in (i + 1, i + 2)):
                points.append((i, price))
    return points


def _candidate(rows, tick, side, first, second):
    """校验一对摆动点是否构成等高双顶（side=1）/等低双底（side=-1）。

    成立返回信号 dict，否则 None。side=1 表示顶部结构、方向偏空。
    """
    i1, p1 = first
    i2, p2 = second
    level = max(p1, p2) if side > 0 else min(p1, p2)
    if level <= 0:
        return None
    tol = max(tick, level * EQUAL_TOL_PCT)
    if abs(p1 - p2) > tol:
        return None

    between = rows[i1 + 1:i2]
    if not between:
        return None
    if side > 0:
        # 两顶之间不能冒出明显更高的高点，否则不是干净双顶
        if max(b["high"] for b in between) > level + tol:
            return None
        neckline = min(b["low"] for b in between)
        height = level - neckline
    else:
        if min(b["low"] for b in between) < level - tol:
            return None
        neckline = max(b["high"] for b in between)
        height = neckline - level
    if height < level * MIN_DEPTH_PCT or height > level * MAX_HEIGHT_PCT:
        return None
    if abs(rows[-1]["close"] - level) > MAX_DISTANCE_HEIGHTS * height:
        return None

    invalidation = level + tick if side > 0 else level - tick
    target = neckline - height if side > 0 else neckline + height
    after = rows[i2 + 1:]
    # 失效：第二顶（底）后收盘站上顶+1tick（跌破底-1tick）即作废
    if any((b["close"] - invalidation) * side > 0 for b in after):
        return None

    broken = any((neckline - b["close"]) * side > 0 for b in after)
    reached = broken and any(
        (target - (b["low"] if side > 0 else b["high"])) * side >= 0 for b in after
    )
    last_close = rows[-1]["close"]
    if not broken:
        status = "forming"
    elif abs(last_close - neckline) <= neckline * RETEST_BAND_PCT:
        status = "retest"
    elif reached:
        status = "target_reached"
    else:
        status = "broken"

    return {
        "type": "double_top" if side > 0 else "double_bottom",
        "direction": "偏空" if side > 0 else "偏多",
        "level": round(level, 5),
        "neckline": round(neckline, 5),
        "status": status,
        "invalidation": round(invalidation, 5),
        "target": round(target, 5),
        "target_reached": bool(reached),
        "first_date": rows[i1].get("date"),
        "second_date": rows[i2].get("date"),
        "height_pct": round(height / level * 100, 3),
        "_second_index": i2,
        "_distance": abs(last_close - level) / level,
    }


def detect_structure(rows, tick, *, min_gap, max_gap, max_age):
    """检测最近、最相关的一个等高双顶/等低双底信号，无信号返回 None。

    rows：已收盘 K 线列表，每根含 date/open/high/low/close。
    tick：最小跳动。min_gap/max_gap：两顶（底）间隔根数范围。
    max_age：第二个顶（底）距今超过该根数视为过期。
    """
    if not rows or len(rows) < min_gap + 5:
        return None
    tick = tick or 1
    candidates = []
    for side in (1, -1):
        points = _swings(rows, side)
        for a in range(len(points)):
            for b in range(a + 1, len(points)):
                gap = points[b][0] - points[a][0]
                if gap > max_gap:
                    break
                if gap < min_gap:
                    continue
                if len(rows) - 1 - points[b][0] > max_age:
                    continue
                found = _candidate(rows, tick, side, points[a], points[b])
                if found:
                    candidates.append(found)
    if not candidates:
        return None
    candidates.sort(key=lambda c: (_STATUS_RANK[c["status"]], -c["_second_index"], c["_distance"]))
    best = candidates[0]
    del best["_second_index"], best["_distance"]
    return best
