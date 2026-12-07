"""Tests for the live price, since-last-scan comparison, volatility and funding-fetch fixes (no network)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import backtest as bt  # noqa: E402
import scan  # noqa: E402

T0 = 1_700_000_000_000


def k(i, o, h, l, c):
    return [T0 + i * 60000, str(o), str(h), str(l), str(c), "1", 0, "1"]


class Volatility(unittest.TestCase):
    def test_candle_stats_counts_flips_and_range(self):
        closes = [100, 110, 100, 110, 100, 110]
        kl = [k(i, c, c * 1.01, c * 0.99, c) for i, c in enumerate(closes)]
        s = scan.candle_stats(kl)
        self.assertEqual(s["direction_flips"], 4)           # every move after the first reverses
        self.assertEqual(s["moves"], 5)
        self.assertAlmostEqual(s["range_percent"], (110 * 1.01 / (100 * 0.99) - 1) * 100, places=6)
        self.assertEqual(s["up_candles"], 3)
        self.assertAlmostEqual(s["net_change_percent"], 10.0)

    def test_biggest_moves_sorted_by_size_either_way(self):
        kl = [k(0, 100, 101, 99, 101), k(1, 100, 101, 90, 92), k(2, 100, 106, 99, 105)]
        m = scan.biggest_moves(kl, top=2)
        self.assertEqual([round(x["move_percent"]) for x in m], [-8, 5])

    def test_too_few_candles(self):
        self.assertIsNone(scan.candle_stats([k(0, 1, 1, 1, 1)]))


class LivePrice(unittest.TestCase):
    def test_live_price_and_drift(self):
        def fake_get(base, path, params=None):
            if path.endswith("premiumIndex"):
                return {"markPrice": "1.2791", "indexPrice": "1.2794", "lastFundingRate": "0.00005"}
            return {"price": "1.2777"}
        with mock.patch.object(scan, "get", side_effect=fake_get):
            row = scan.add_live({"symbol": "EVAAUSDT", "price": 1.3275})
        self.assertEqual(row["live"]["mark_price"], 1.2791)
        self.assertAlmostEqual(row["live"]["moved_since_scan_percent"], (1.2791 / 1.3275 - 1) * 100, places=6)

    def test_live_price_survives_binance_block(self):
        with mock.patch.object(scan, "get", side_effect=SystemExit("blocked")):
            row = scan.add_live({"symbol": "EVAAUSDT", "price": 1.0})
        self.assertIsNone(row["live"])


class SinceLast(unittest.TestCase):
    def rec(self, minutes_ago, **kw):
        t = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
        base = {"scanned_at": t, "symbol": "EVAAUSDT", "price": 1.50, "score": 40, "stage": "Pumping",
                "reasons": ["old flag", "shared flag"],
                "chains": [{"chain": "BNB Chain", "bsc_findings": ["same finding", "old finding"]}]}
        base.update(kw)
        return base

    def test_diff_lists_only_changes(self):
        prev = self.rec(90)
        row = {"symbol": "EVAAUSDT", "price": 1.20, "score": 40, "stage": "Post-dump",
               "reasons": ["shared flag", "new flag"],
               "holders": {"chains": [{"bsc_trace": {"findings": ["same finding", "new finding"]}}]}}
        d = scan.diff_scan(prev, row)
        fields = {c["field"]: c for c in d["changes"]}
        self.assertNotIn("score", fields)                        # unchanged
        self.assertAlmostEqual(fields["price"]["change_percent"], -20.0)
        self.assertEqual(fields["stage"]["after"], "Post-dump")
        self.assertEqual(d["new_reasons"], ["new flag"])
        self.assertEqual(d["dropped_reasons"], ["old flag"])
        self.assertEqual(d["new_or_changed_findings"], ["new finding"])
        self.assertEqual(d["no_longer_listed"], ["old finding"])
        self.assertAlmostEqual(d["minutes_ago"], 90, delta=1)

    def test_no_previous_scan(self):
        self.assertIsNone(scan.diff_scan(None, {"symbol": "X"}))

    def test_last_logged_picks_latest_for_symbol_and_skips_other_records(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "log.jsonl"
            lines = [self.rec(300, price=1.0), {"scanned_at": "x", "mode": "wallets-only", "coin": "EVAA"},
                     self.rec(200, symbol="OTHERUSDT", price=9), self.rec(100, price=2.0), "not json"]
            p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
            self.assertEqual(scan.last_logged(str(p), "EVAAUSDT")["price"], 2.0)
            self.assertIsNone(scan.last_logged(str(p), "NOPEUSDT"))
            self.assertIsNone(scan.last_logged(str(Path(d) / "missing.jsonl"), "EVAAUSDT"))

    def test_log_rows_keeps_live_block(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d) / "l.jsonl")
            scan.log_rows(p, [{"symbol": "EVAAUSDT", "price": 1.0, "live": {"mark_price": 1.1}}])
            self.assertEqual(json.loads(Path(p).read_text())["live"]["mark_price"], 1.1)


class FundingFetch(unittest.TestCase):
    def test_funding_starts_at_first_candle_and_pages_forward(self):
        calls = []

        def fake(base, path, params=None):
            calls.append(params["startTime"])
            if len(calls) == 1:
                return [{"fundingTime": 1000 + i, "fundingRate": "0.0001"} for i in range(1000)]
            return [{"fundingTime": 5000, "fundingRate": "0.0002"}]
        with mock.patch.object(bt, "_get", side_effect=fake), mock.patch.object(bt.time, "sleep"):
            out = bt.fetch_funding("XUSDT", since_ms=123456)
        self.assertEqual(calls[0], 123456)
        self.assertEqual(calls[1], 1999 + 1)        # last time + 1
        self.assertEqual(len(out), 1001)


if __name__ == "__main__":
    unittest.main()
