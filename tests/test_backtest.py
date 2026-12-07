"""Backtest tests: no look-ahead, correct outcome, sane metrics (no network)."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import backtest as bt  # noqa: E402

D = 86400 * 1000
T0 = 1_700_000_000_000 // D * D


def candles(closes, lows=None):
    lows = lows or closes
    return [[T0 + i * D, c * 1.01, lows[i], c, 1_000_000.0] for i, c in enumerate(closes)]


def funding(n_days, rate=0.0001, every_h=8):
    out, t = [], T0
    while t < T0 + n_days * D:
        out.append([t, rate])
        t += every_h * 3600 * 1000
    return out


class PointInTime(unittest.TestCase):
    def test_features_ignore_the_future(self):
        closes = [100 + i for i in range(40)]
        a = bt.build_rows("XUSDT", candles(closes), candles(closes), funding(40))
        changed = list(closes)
        for i in range(30, 40):          # rewrite the last 10 days
            changed[i] = 5
        b = bt.build_rows("XUSDT", candles(changed), candles(changed), funding(40))
        keys = ("change_24h", "change_7d", "futures_to_spot", "funding_8h", "funding_interval_hours")
        for ra, rb in zip(a, b):
            if ra["t"] < T0 / 1000 + 25 * 86400:     # days whose feature window ends before the rewrite
                for k in keys:
                    self.assertEqual(ra[k], rb[k], k)

    def test_outcome_uses_the_next_14_days_only(self):
        closes = [100.0] * 40
        lows = list(closes)
        lows[20] = 60.0                  # a 40% dip on day 20
        rows = bt.build_rows("XUSDT", candles(closes, lows), None, None)
        by_day = {round((r["t"] - T0 / 1000) / 86400): r["outcome"] for r in rows}
        self.assertEqual(by_day[7], 1)
        self.assertEqual(by_day[10], 1)   # day 20 is inside days 11..24
        self.assertEqual(by_day[19], 1)
        self.assertEqual(by_day[20], 0)   # the dip day itself is not "after" the scan
        self.assertEqual(by_day[8], 1)    # dip is 12 days ahead, inside the 14-day window

    def test_last_days_without_outcome_are_dropped(self):
        rows = bt.build_rows("XUSDT", candles([100.0] * 40), None, None)
        self.assertEqual(max(round((r["t"] - T0 / 1000) / 86400) for r in rows), 40 - 1 - bt.HORIZON)

    def test_funding_interval_is_inferred(self):
        rows = bt.build_rows("XUSDT", candles([100.0] * 40), None, funding(40, rate=0.0002, every_h=1))
        r = rows[5]
        self.assertEqual(r["funding_interval_hours"], 1.0)
        self.assertAlmostEqual(r["funding_8h"], 0.0002 * 8, places=9)   # 1h rate scaled to 8h


class Metrics(unittest.TestCase):
    def test_auc_perfect_random_and_ties(self):
        self.assertEqual(bt.auc([1, 2, 3, 4], [0, 0, 1, 1]), 1.0)
        self.assertEqual(bt.auc([4, 3, 2, 1], [0, 0, 1, 1]), 0.0)
        self.assertEqual(bt.auc([1, 1, 1, 1], [0, 1, 0, 1]), 0.5)
        self.assertIsNone(bt.auc([1, 2], [0, 0]))

    def test_threshold_and_decile(self):
        scores = [0] * 90 + [50] * 10
        labels = [0] * 90 + [1] * 5 + [0] * 5
        t = bt.at_threshold(scores, labels, 25)
        self.assertEqual(t["flagged_days"], 10)
        self.assertAlmostEqual(t["precision"], 0.5)
        self.assertAlmostEqual(t["recall"], 1.0)
        d = bt.top_decile(scores, labels)
        self.assertAlmostEqual(d["lift"], 0.5 / 0.05)

    def test_episodes_use_cooldown(self):
        day = 86400
        rows = [{"symbol": "A", "t": i * day} for i in range(5)] + [{"symbol": "A", "t": 40 * day}]
        scores = [50] * 6
        labels = [1, 0, 0, 0, 0, 0]
        e = bt.episodes(rows, scores, labels, 25)
        self.assertEqual(e["episodes"], 2)
        self.assertAlmostEqual(e["hit_rate"], 0.5)

    def test_run_end_to_end_on_synthetic_coins(self):
        rows = []
        for n in range(6):
            closes = [100.0 * (1.02 ** i) for i in range(60)]
            lows = [c * (0.6 if n % 2 and 30 < i < 40 else 0.99) for i, c in enumerate(closes)]
            rows += bt.build_rows(f"C{n}USDT", candles(closes, lows), candles(closes), funding(60))
        rep = bt.run(rows, n_boot=20)
        self.assertEqual(rep["coins"], 6)
        self.assertEqual(len(rep["models"]), len(bt.MODELS))
        self.assertIn("caveats", rep)
        bt.print_report(rep)


if __name__ == "__main__":
    unittest.main()
