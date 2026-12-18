"""逐根处理已收盘的 K 线。结构点保留极值时刻和确认时刻，事件只记在确认时刻。"""

from statistics import fmean


def strength(b):
    span = b["high"] - b["low"]
    if span <= 0:
        return 0, .5
    return (b["close"] - b["open"]) / span, (b["close"] - b["low"]) / span


def quality(b, side, threshold=.5):
    body, pos = strength(b)
    return body * side >= threshold and (pos if side > 0 else 1-pos) >= (.66 if threshold >= .6 else .6)


def pivot(rows, i):
    """Two bars on each side. In a plateau only the last extreme qualifies."""
    j = i-2
    window = rows[j-2:i+1]
    for key, op, kind in (("high", max, "H"), ("low", min, "L")):
        p = rows[j][key]
        if p == op(b[key] for b in window) and all(b[key] != p for b in window[3:]):
            return dict(kind=kind, i=j, p=p, confirmed=i)
    return None


def structure(pts, side):
    for kind in "HL":
        pair = [p["p"] for p in pts if p["kind"] == kind][-2:]
        if len(pair) < 2 or (pair[1]-pair[0])*side <= 0:
            return False
    return True


def trend(rows, i, ema, pts, forces):
    side_count = sum(rows[k]["close"] > ema[k] for k in range(i-19, i+1))
    below = sum(rows[k]["close"] < ema[k] for k in range(i-19, i+1))
    slope = ema[i]-ema[i-3]
    diff = rows[i]["close"]-ema[i]
    balance = sum(forces[-20:])
    def score(d, count):
        return sum([d*slope > 0, d*diff > 0, count >= 14, balance*d > 0, structure(pts, d)])
    bull, bear = score(1, side_count), score(-1, below)
    if bull == bear or max(bull, bear) < 3:
        return 0, "震荡区间"
    side = 1 if bull > bear else -1
    share = side_count if side > 0 else below
    label = "强趋势" if share >= 18 and abs(balance) >= 5 else "紧密通道" if share >= 15 else "宽幅通道"
    return side, ("多头" if side > 0 else "空头")+label


def channel(rows, pts, side, i):
    anchors = [p for p in pts if p["kind"] == ("L" if side > 0 else "H")]
    if not side or len(anchors) < 2:
        return None
    a, b = anchors[-2:]
    span = b["i"]-a["i"]
    if span < 3 or side*(b["p"]-a["p"]) <= 0:
        return None
    slope = (b["p"]-a["p"])/span
    def value(k):
        return a["p"] + slope*(k-a["i"])
    key = "high" if side > 0 else "low"
    offset = side*max(side*(rows[k][key]-value(k)) for k in range(a["i"], i+1))
    return dict(i1=a["i"], p1=a["p"], i2=b["i"], p2=b["p"], vEnd=round(value(i), 5),
                offset=round(offset, 5), broken=side*(rows[i]["close"]-value(i)) < 0)


def levels(pts, price, atr):
    groups = []
    for p in pts:
        group = next((g for g in groups if abs(g["p"]-p["p"]) <= .35*atr), None)
        if group:
            group["n"] += 1
        else:
            groups.append(dict(p=p["p"], n=1, kind=p["kind"]))
    result = []
    for side in (-1, 1):
        options = [g for g in groups if (g["p"]-price)*side > 0]
        for g in sorted(options, key=lambda x: abs(x["p"]-price))[:2]:
            label = ("压转撑" if g["kind"] == "H" else "支撑") if side < 0 else (
                "撑转压" if g["kind"] == "L" else "压力")
            result.append(dict(p=g["p"], n=g["n"], label=label))
    return result


def pattern(rows, pts, atr):
    last = pts[-1]
    side = 1 if last["kind"] == "H" else -1
    same = [p for p in pts if p["kind"] == last["kind"]][-3:]
    if len(same) < 2:
        return None
    suffix = "顶" if side == 1 else "底"
    gap = (last["p"]-same[-2]["p"])*side
    if abs(gap) <= .3*atr:
        return dict(name="双"+suffix, points=same[-2:], side=-side)
    if len(same) < 3 or last["i"]-same[0]["i"] > 40:
        return None
    first = (same[1]["p"]-same[0]["p"])*side
    if min(first, gap) <= 0:
        return None
    def body_wick(p):
        b = rows[p["i"]]
        return abs(b["close"]-b["open"]), min(abs(p["p"]-b[k]) for k in ("open", "close"))
    prev, tail = body_wick(same[1])
    now, wick = body_wick(last)
    fading = sum((gap < first, now < prev, wick > tail)) >= 2
    return dict(name="三推楔形"+suffix+("·衰竭" if fading else "候选"), points=same,
                fading=fading, side=-side)


class Attempts:
    def __init__(self):
        self.side = self.count = 0
        self.armed = False
        self.extreme = None

    def step(self, side, prev, b):
        if not side:
            self.__init__()
            return
        key, other = ("high", "low") if side > 0 else ("low", "high")
        if self.side != side or side*(b[key]-self.extreme) > 0:
            self.side, self.count, self.armed, self.extreme = side, 0, False, b[key]
            return
        if self.armed and side*(b[key]-prev[key]) > 0:
            self.count += 1
            self.armed = False
            return ("H" if side > 0 else "L")+str(self.count)
        if side*(b[other]-prev[other]) < 0 or side*(b[key]-prev[key]) < 0:
            self.armed = True

def correction(rows, first, second, side):
    # A ends before attempt 1, B between the two attempts, C before attempt 2.
    if first < 1 or second-first < 2:
        return []
    key, other = ("high", "low") if side > 0 else ("low", "high")
    a = first-1
    b = max(range(first, second-1), key=lambda k: side*rows[k][key])
    c = min(range(b+1, second), key=lambda k: side*rows[k][other])
    if (rows[b][key]-rows[a][other])*side <= 0 or (rows[b][other]-rows[c][other])*side <= 0:
        return []
    return [dict(i=k, p=rows[k][field]) for k, field in ((a, other), (b, key), (c, other))]


def breakout(pending, b, i, lo, hi, atr):
    price = b["close"]
    if pending:
        d, level = pending["side"], pending["level"]
        age = i-pending["i"]
        if d*(price-level) < 0:
            return None, "假突破", -d
        if age > 8 or (not pending["ok"] and age > 2):
            return None, "突破过期", 0
        if not pending["ok"]:
            if d*(price-pending["close"]) > 0:
                pending["ok"] = True
                return pending, "有效突破", d
        elif d*((b["low"] if d > 0 else b["high"])-level) <= .35*atr:
            pending["tested"] = True
        if pending["tested"] and quality(b, d):
            return None, "突破回踩", d
        return pending, None, 0
    for d, level, key in ((1, hi, "high"), (-1, lo, "low")):
        if (b[key]-level)*d <= 0:
            continue
        if (price-level)*d < 0 and quality(b, -d):
            return None, "假突破", -d
        if (price-level)*d >= atr*.1 and quality(b, d):
            return dict(i=i, side=d, level=level, close=price, ok=False, tested=False), "突破", d
    return None, None, 0


def reversal(rev, b, i, atr):
    d = rev["side"]
    test = b["low"] if d == 1 else b["high"]
    if i-rev["i"] > 15 or (b["close"]-rev["extreme"])*d < -atr*.5:
        return None, "反转失效"
    if "trigger" not in rev:
        if abs(test-rev["extreme"]) <= .6*atr:
            rev["trigger"] = b["high"] if d == 1 else b["low"]
            return rev, "回测原极值"
    elif (b["close"]-rev["trigger"])*d > 0 and quality(b, d):
        return None, "三步反转"
    return rev, None


def new_plan(i, name, d, b, tick, zones, atr):
    entry = round((b["high"] if d > 0 else b["low"])+d*tick, 6)
    stop = round((b["low"] if d > 0 else b["high"])-d*tick, 6)
    risk = abs(entry-stop)
    room = min([(g["p"]-entry)*d for g in zones if (g["p"]-entry)*d > 0] + [2*risk, 3*atr])
    room = int(room/tick+1e-7)*tick
    return dict(i=i, name=name, side=d, entry=entry, stop=stop, target=round(entry+d*room, 6),
                rr=round(room/risk, 2), status="等待突破")


def advance(plan, b, i):
    d = plan["side"]
    best, worst = (b["high"], b["low"]) if d > 0 else (b["low"], b["high"])
    age = i-plan["i"]
    if age > (3 if plan["status"] == "等待突破" else 12):
        return "过期"
    # OHLC does not tell us whether the stop or the target was hit first.
    if (worst-plan["stop"])*d <= 0:
        return "失败" if plan["status"] == "已触发" else "失效"
    if (best-plan["entry"])*d >= 0:
        if (best-plan["target"])*d >= 0:
            return "到达目标"
        if plan["status"] == "等待突破":
            plan["status"] = "已触发"
            return "已触发"


def replay(rows, tick):
    """All indices are absolute until the final chart projection."""
    ema, tr, forces, points, events = [], [], [], [], []
    count = Attempts()
    pending = rev = shape = plan = last_line = None
    cooldown = -1
    abc, first = [], -1
    for i, b in enumerate(rows):
        c, h, l = b["close"], b["high"], b["low"]
        prev = rows[max(i-1, 0)]
        ema.append(c if not i else ema[-1]+2/21*(c-ema[-1]))
        tr.append(max(h, prev["close"])-min(l, prev["close"]))
        forces.append(int(quality(b, 1, .6))-int(quality(b, -1, .6)))
        if i < 4:
            continue
        atr = max(fmean(tr[-6:]), tick)
        pt = pivot(rows, i)
        if pt:
            points.append(pt)
            points = [p for p in points if i-p["i"] < 60]
        if i < 39:
            continue
        points = [p for p in points if i-p["i"] < 60]
        side, market = trend(rows, i, ema, points, forces)
        line = channel(rows, points, side, i)
        win = rows[i-20:i]
        hi = max(x["high"] for x in win)
        lo = min(x["low"] for x in win)
        attempt = count.step(side, prev, b)
        choices = []

        def emit(name, d, candidate=False):
            if not name:
                return
            events.append(dict(i=i, name=name, side=d))
            if candidate:
                choices.append((name, d))

        if plan:
            status = advance(plan, b, i)
            if status:
                emit(plan["name"]+status, plan["side"])
                if status != "已触发":
                    plan = None
        if pt:
            found = pattern(rows, points, atr)
            if found:
                shape = found
                emit(shape["name"], shape["side"])
        if shape and i-shape["points"][-1]["confirmed"] > 12:
            shape = None
        if attempt:
            if count.count == 1:
                first = i
            elif count.count == 2:
                abc = correction(rows, first, i, side)
            emit(attempt, side, count.count == 2 and bool(abc))
            if count.count == 2 and not abc:
                emit("ABC 未确认", side)
        if not side and hi-lo >= 2*atr:
            pos = (c-lo)/(hi-lo)
            if 0 <= pos <= .2 and quality(b, 1):
                emit("下沿反弹", 1, True)
            elif .8 <= pos <= 1 and quality(b, -1):
                emit("上沿回落", -1, True)
        pending, name, direction = breakout(pending, b, i, lo, hi, atr)
        emit(name, direction, name in ("假突破", "突破回踩"))
        if rev:
            d = rev["side"]
            rev, stage = reversal(rev, b, i, atr)
            if stage == "三步反转" and shape and shape.get("fading") and shape["side"] == d:
                stage = "楔形反转"
            emit(stage, d, stage in ("三步反转", "楔形反转"))
        elif line and line["broken"] and last_line != (side, line["i1"], line["i2"]):
            last_line = side, line["i1"], line["i2"]
            rev = dict(i=i, side=-side, extreme=hi if side > 0 else lo)
            emit("趋势线破位", -side)
        if abs(sum(forces[-3:])) == 3:
            cooldown = i+2
            emit("买入高潮" if forces[-1] > 0 else "卖出高潮", forces[-1])
        if choices and not plan and i > cooldown:
            name, d = choices[-1]
            if quality(b, d):
                plan = new_plan(i, name, d, b, tick, levels(points, c, atr), atr)
                if plan["rr"] < 1:
                    emit(name+"空间不足", d)
                    plan = None
            else:
                emit(name+"弱信号棒", d)
    if len(rows) < 40:
        return None
    legs = []
    for a, z in zip(points, points[1:]):
        if side and a["kind"] != z["kind"] and (z["p"]-a["p"])*side > 0:
            legs.append(dict(a=a, b=z))
    if side:
        zone = dict(name="多头回调区" if side > 0 else "空头反弹区",
                    lo=ema[-1]-atr*(1 if side > 0 else .3), hi=ema[-1]+atr*(.3 if side > 0 else 1))
    else:
        zone = dict(name="震荡箱体", lo=lo, hi=hi)
    zone["from"] = max(0, i-20)
    tag = "等待回调" if side else "区间中部"
    if not side:
        if c <= lo+.2*(hi-lo):
            tag = "下沿" if c >= lo else "下破"
        elif c >= hi-.2*(hi-lo):
            tag = "上沿" if c <= hi else "上破"
    elif count.count:
        tag = ("H" if side > 0 else "L")+str(count.count)+" 后"
    if shape:
        tag = shape["name"]
    if pending:
        tag = "回踩待确认" if pending["tested"] else "等回踩" if pending["ok"] else "突破待跟进"
    if rev:
        tag = "回测待确认" if "trigger" in rev else "破线等回测"
    if plan:
        tag = plan["name"]+" "+plan["status"]
    return dict(market=market, tag=tag, dir={0: None, 1: 1, -1: 0}[side], ema=ema, abc=abc,
                swings=points, legs=legs[-2:], trendline=line, levels=levels(points, c, atr),
                zone=zone, shape=shape, events=events, plan=plan, climax=i <= cooldown,
                asof=rows[-1]["date"])


def snapshot(rows, tick, width, votes, vp):
    result = replay(rows, tick)
    if not result:
        return None
    # Chart indices are relative to the displayed tail, not the full history.
    start = max(0, len(rows)-width)
    result["events"] = [e for e in result["events"] if e["i"] >= start]
    result["ema"] = [round(v, 5) for v in result["ema"][start:]]
    if result["abc"] and result["abc"][0]["i"] < start:
        result["abc"] = []
    for p in result["abc"]:
        p["i"] -= start
    for p in result["swings"]:
        p["i"] -= start
        p["confirmed"] -= start
    for e in result["events"]:
        e["i"] -= start
    if result["trendline"]:
        for k in ("i1", "i2"):
            result["trendline"][k] -= start
    result["zone"]["from"] -= start
    plan = result["plan"]
    grade = "观察"
    reasons = []
    if plan:
        plan["i"] -= start
        aligned = sum(x == int(plan["side"] > 0) for x in votes)
        reasons.append(f"KDJ 同向 {aligned}/3")
        reasons.append("量价 "+(vp or {}).get("state_text", "样本不足"))
        if aligned < 2:
            reasons.append("共振不足")
        elif not vp or vp.get("state") in ("B", "C", "D"):
            reasons.append("量价未通过")
        elif result["dir"] != int(plan["side"] > 0):
            reasons.append("趋势未确认")
        else:
            grade = "A" if aligned == 3 and plan["rr"] >= 1.5 and (vp or {}).get("state") == "A" else "B"
        reasons.append("多" if plan["side"] == 1 else "空")
        reasons.append("触发 {entry} / 止损 {stop} / 目标 {target} / {rr}R".format(**plan))
    else:
        recent = result["events"][-1:]
        reasons.append(recent[0]["name"] if recent and recent[0]["i"] >= len(result["ema"])-3 else "暂无合格信号棒")
    if result["climax"]:
        grade = "禁追"
        reasons.insert(0, "连续趋势棒高潮")
    result.update(grade=grade, note=" · ".join(reasons))
    return result
