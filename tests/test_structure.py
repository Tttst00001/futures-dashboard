import unittest

from scripts.market_structure import detect_structure

HOURLY = dict(min_gap=5, max_gap=80, max_age=120)


def build(anchors, extremes=None, dates=None):
    """按锚点 (下标, 收盘) 线性插值合成 K 线。

    extremes: {下标: (high, low)} 覆盖指定根的高低价，用来钉住
    双顶价、颈线价等关键极值。默认 high/low 为实体外扩 2。
    """
    extremes = extremes or {}
    dates = dates or {}
    closes = {}
    for (i1, c1), (i2, c2) in zip(anchors, anchors[1:]):
        for i in range(i1, i2 + 1):
            closes[i] = c1 + (c2 - c1) * (i - i1) / (i2 - i1)
    rows = []
    for i in range(anchors[-1][0] + 1):
        close = closes[i]
        open_ = closes[i - 1] if i else close
        high, low = max(open_, close) + 2, min(open_, close) - 2
        if i in extremes:
            high, low = extremes[i]
        rows.append({
            "date": dates.get(i, f"2026-01-01 {i:02d}:00"),
            "open": open_, "high": high, "low": low, "close": close,
        })
    return rows


def double_top(tail, second_high=1000, neck_low=970):
    """标准等高双顶：两顶 1000（下标 10/30），颈线 neck_low（下标 20）。"""
    anchors = [(0, 940), (10, 998), (20, neck_low + 2), (30, 998), *tail]
    extremes = {10: (1000, 993), 20: (neck_low + 5, neck_low), 30: (second_high, 993)}
    return build(anchors, extremes)


class StructureTest(unittest.TestCase):
    def detect(self, rows, tick=1):
        return detect_structure(rows, tick, **HOURLY)

    def test_forming(self):
        sig = self.detect(double_top([(38, 985)]))
        self.assertEqual(sig["type"], "double_top")
        self.assertEqual(sig["direction"], "偏空")
        self.assertEqual(sig["status"], "forming")
        self.assertEqual(sig["level"], 1000)
        self.assertEqual(sig["neckline"], 970)
        self.assertEqual(sig["invalidation"], 1001)
        self.assertEqual(sig["target"], 940)
        self.assertFalse(sig["target_reached"])

    def test_broken(self):
        sig = self.detect(double_top([(38, 960)]))
        self.assertEqual(sig["status"], "broken")
        self.assertFalse(sig["target_reached"])

    def test_retest(self):
        sig = self.detect(double_top([(38, 955), (46, 968)]))
        self.assertEqual(sig["status"], "retest")

    def test_target_reached(self):
        sig = self.detect(double_top([(40, 935)]))
        self.assertEqual(sig["status"], "target_reached")
        self.assertTrue(sig["target_reached"])

    def test_invalidated_not_reported(self):
        # 第二顶后收盘站上 1000+1tick，结构作废
        self.assertIsNone(self.detect(double_top([(36, 1005)])))

    def test_double_bottom(self):
        rows = build(
            [(0, 1060), (10, 1010), (20, 1028), (30, 1010), (38, 1025)],
            {10: (1015, 1000), 20: (1030, 1025), 30: (1015, 1000)},
        )
        sig = self.detect(rows)
        self.assertEqual(sig["type"], "double_bottom")
        self.assertEqual(sig["direction"], "偏多")
        self.assertEqual(sig["status"], "forming")
        self.assertEqual(sig["level"], 1000)
        self.assertEqual(sig["neckline"], 1030)
        self.assertEqual(sig["invalidation"], 999)
        self.assertEqual(sig["target"], 1060)

    def test_price_gap_beyond_tolerance_not_reported(self):
        # 两顶差 8 > max(1 tick, 1000 的 0.05%=5)
        self.assertIsNone(self.detect(double_top([(38, 985)], second_high=1008)))

    def test_shallow_pullback_not_reported(self):
        # 中间回调仅 1000->995 = 0.5% < 0.8%
        self.assertIsNone(self.detect(double_top([(38, 985)], neck_low=995)))

    def test_eb2702_shape(self):
        """EB2702 小时线形状：12.17/12.22 两顶同为 9006，颈线 8782，
        破位最低 8546（量度目标 8558 已到），现价 8787 回测颈线。
        状态优先级 retest > target_reached，故判 retest，
        target_reached 字段保留 True。"""
        rows = build(
            [(0, 8800), (10, 8855), (25, 8790), (35, 8932), (55, 8560), (70, 8787)],
            {10: (9006, 8854), 25: (8795, 8782), 35: (9006, 8910), 55: (8570, 8546)},
            {10: "2026-12-17 22:00", 35: "2026-12-22 22:00"},
        )
        sig = self.detect(rows)
        self.assertEqual(sig["type"], "double_top")
        self.assertEqual(sig["direction"], "偏空")
        self.assertEqual(sig["level"], 9006)
        self.assertEqual(sig["neckline"], 8782)
        self.assertEqual(sig["invalidation"], 9007)
        self.assertEqual(sig["target"], 8558)
        self.assertEqual(sig["status"], "retest")
        self.assertTrue(sig["target_reached"])
        self.assertEqual(sig["first_date"], "2026-12-17 22:00")
        self.assertEqual(sig["second_date"], "2026-12-22 22:00")


if __name__ == "__main__":
    unittest.main()
