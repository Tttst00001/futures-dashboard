import json
from pathlib import Path
import unittest

from scripts.market_brooks import Attempts, advance, breakout, new_plan, pivot, replay, reversal, snapshot


def bar(low, high, bullish=True):
    return dict(low=low, high=high, open=low if bullish else high, close=high if bullish else low)


class BrooksTest(unittest.TestCase):
    def test_count_and_reset(self):
        seq = [(10, 20), (8, 14), (9, 15), (7, 13), (8, 14), (6, 12), (7, 13), (9, 21)]
        for d, label in [(1, "H"), (-1, "L")]:
            tracker = Attempts()
            prev = bar(10, 20)
            found = []
            for lo, hi in seq:
                b = bar(lo, hi) if d == 1 else bar(30-hi, 30-lo, False)
                value = tracker.step(d, prev, b)
                if value:
                    found.append(value)
                prev = b
            self.assertEqual(found, [label+str(i) for i in range(1, 4)])
            self.assertEqual(tracker.count, 0)

    def test_abc_requires_separate_legs(self):
        from scripts.market_brooks import correction
        rows = [bar(8, 12), bar(10, 15), bar(7, 13), bar(9, 14)]
        self.assertEqual(correction(rows, 1, 2, 1), [])
        self.assertEqual([p["p"] for p in correction(rows, 1, 3, 1)], [8, 15, 7])

    def test_pivot_confirmation(self):
        p = pivot([bar(1, x) for x in (4, 5, 8, 7, 6)], 4)
        self.assertEqual((p["i"], p["confirmed"]), (2, 4))

    def test_breakout(self):
        p, name, _ = breakout(None, bar(8, 11), 1, 5, 10, 1)
        self.assertEqual(name, "突破")
        self.assertEqual(breakout(p, bar(9, 12, False), 2, 5, 11, 1)[1:], ("假突破", -1))
        p, name, _ = breakout(p, bar(11, 12), 2, 5, 11, 1)
        self.assertEqual(name, "有效突破")
        self.assertEqual(breakout(p, bar(10, 12), 3, 5, 12, 1)[1:], ("突破回踩", 1))

    def test_reversal(self):
        r = dict(i=2, side=1, extreme=8)
        self.assertEqual(reversal(r, bar(6, 7), 3, 1)[1], "反转失效")
        r, stage = reversal(r, bar(8, 9), 3, 1)
        self.assertEqual(stage, "回测原极值")
        self.assertEqual(reversal(r, bar(9, 10), 4, 1)[1], "三步反转")

    def test_plan(self):
        plan = new_plan(5, "H2", 1, bar(9, 10), .5, [], 2)
        self.assertEqual(advance(plan.copy(), bar(9, 10), 9), "过期")
        self.assertEqual(advance(plan, bar(10, 11), 6), "已触发")
        self.assertEqual(advance(plan, bar(8, 15), 7), "失败")
        self.assertEqual(advance(plan, bar(11, 15), 7), "到达目标")

    def test_replay_iron(self):
        path = Path(__file__).resolve().parents[1] / "data/market/daily/I0.json"
        bars = json.loads(path.read_text(encoding="utf-8"))[-150:]
        history = replay(bars, .5)["events"]
        self.assertTrue(history)
        for n in range(40, len(bars)):
            self.assertEqual(replay(bars[:n], .5)["events"], [e for e in history if e["i"] < n])
        result = snapshot(bars, .5, 80, [1, 0, 1], None)
        self.assertTrue(all(0 <= e["i"] < 80 for e in result["events"]))
        self.assertEqual(len(result["ema"]), 80)
