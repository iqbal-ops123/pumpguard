"""Tests with made-up data (no network). Run: python3 -m unittest discover tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import bscflows as bf  # noqa: E402
import history  # noqa: E402

A = lambda n: "0x" + format(n, "040x")
SUPPLY = 1_000_000.0
EXCH = A(900)
POOL = A(901)
HUB = A(100)
RELAY = A(200)
VAULT1, VAULT2 = A(1), A(2)
LABELS = {EXCH: {"label": "TestEx", "confidence": "likely", "source": "test"}}


def tr(f, t, v, blk=100):
    return (blk, f, t, v, "0xtx")


class FlowTests(unittest.TestCase):
    def setUp(self):
        # Two vaults empty into a hub. The hub sends part through a relay to an exchange wallet.
        self.tr = [
            tr(VAULT1, HUB, 30000), tr(VAULT2, HUB, 20000),
            tr(HUB, RELAY, 12000), tr(RELAY, EXCH, 12000),
            tr(A(300), POOL, 500), tr(POOL, A(301), 480),
        ]
        self.info = {
            VAULT1: {"kind": "contract", "balance": 0.0}, VAULT2: {"kind": "contract", "balance": 0.0},
            HUB: {"kind": "wallet", "balance": 38000.0}, RELAY: {"kind": "wallet", "balance": 0.0},
            EXCH: {"kind": "wallet", "balance": 12000.0}, POOL: {"kind": "pool", "balance": 900.0},
        }
        self.t = bf.analyze(self.tr, self.info, LABELS, SUPPLY, hours=14)

    def test_hub_found(self):
        self.assertEqual([h["address"] for h in self.t["hubs"]], [HUB])
        self.assertEqual(self.t["hubs"][0]["balance"], 38000.0)

    def test_relay_found(self):
        self.assertEqual(self.t["pass_through"], [RELAY])

    def test_drained_found(self):
        self.assertEqual({d["address"] for d in self.t["drained"]}, {VAULT1, VAULT2})

    def test_exchange_inflow_and_route(self):
        ex = self.t["exchanges"][0]
        self.assertEqual(ex["net"], 12000)
        self.assertEqual(len(self.t["routes"]), 1)
        self.assertEqual(self.t["routes"][0]["from"], HUB)

    def test_dex_totals(self):
        self.assertEqual(self.t["dex"]["sold_into_pools"], 500)
        self.assertEqual(self.t["dex"]["bought_from_pools"], 480)

    def test_score_adds_points_and_explains(self):
        pts, reasons = bf.score_trace(self.t)
        self.assertEqual(pts, 20)  # 1.2% of supply to an exchange (15) + hub routing (5)
        self.assertTrue(reasons)

    def test_quiet_market_scores_zero(self):
        t = bf.analyze([tr(A(300), A(301), 10)], {A(300): {"kind": "wallet", "balance": 1.0}}, LABELS, SUPPLY, hours=14)
        self.assertEqual(bf.score_trace(t)[0], 0)
        self.assertEqual(t["hubs"], [])

    def test_blind_spots_always_listed(self):
        self.assertTrue(self.t["blind_spots"])


def candles(prices):
    return [{"t": 86400 * i, "high": p * 1.02, "low": p * 0.98, "close": p} for i, p in enumerate(prices)]


class HistoryTests(unittest.TestCase):
    def test_finds_spike_and_drop(self):
        base = [1.0] * 40
        up = [1.0, 1.3, 1.8, 2.4, 3.0]
        down = [2.0, 1.6, 1.4, 1.3, 1.2] + [1.1] * 40
        h = history.analyze(candles(base + up + down))
        self.assertEqual(len(h["spikes"]), 1)
        s = h["spikes"][0]
        self.assertLessEqual(s["worst_14d"], -0.3)
        self.assertEqual(h["summary"]["fell_30pct_within_14d"], 1)
        self.assertIsNone(h["current"])

    def test_current_run_in_progress(self):
        prices = [1.0] * 60 + [1.0, 1.5, 2.5, 4.0, 5.0, 3.5]
        h = history.analyze(candles(prices))
        self.assertIsNotNone(h["current"])
        self.assertLess(h["current"]["from_peak_now"], 0)

    def test_short_history_says_so(self):
        h = history.analyze(candles([1.0] * 10))
        self.assertTrue(h["notes"])
        self.assertTrue(history.lines(h))


if __name__ == "__main__":
    unittest.main()
