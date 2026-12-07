"""Coverage-reporting tests for flows.enrich and scan wallets-only (no network)."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import flows  # noqa: E402
import holders  # noqa: E402

SUPPLY = 1_000_000.0


def holder(addr, pct, label=""):
    return {"address": addr, "percent": pct, "label": label, "is_contract": False, "balance": pct * SUPPLY}


def report(top):
    chain = {"chain": "TON", "address": "EQJETTON", "total_supply": SUPPLY, "top_holders": top,
             "is_main_chain": True, "holder_count": 100}
    return {"chains": [holders.summarize(chain)], "notes": []}


class Coverage(unittest.TestCase):
    def setUp(self):
        flows._ton_kind_cache.clear()

    def run_enrich(self, top, kinds, history):
        def kind(addr):
            return kinds.get(addr, ("", False, True))

        def moves(h, jetton, supply, now, window=flows.WEEK):
            return history[h["address"]]

        with mock.patch.object(flows, "ton_wallet_kind", side_effect=kind), \
             mock.patch.object(flows, "ton_movements", side_effect=moves):
            return flows.enrich(report(top), bsc_trace=False)["chains"][0]

    def test_exchange_like_wallet_is_not_counted_as_followed(self):
        top = [holder("A", 0.10), holder("B", 0.08), holder("C", 0.05)]
        kinds = {"A": ("exchange hot wallet", True, True)}
        ok = {"ok": True, "events": 3, "oldest_ts": time.time() - 3600, "newest_ts": time.time(), "truncated": False}
        hist = {"B": (set(), [], ok), "C": (set(), [], ok)}
        c = self.run_enrich(top, kinds, hist)
        self.assertEqual(c["wallets_followed"], 2)
        self.assertEqual(c["wallets_skipped"], 1)
        self.assertEqual(c["wallets_listed"], 3)
        status = {w["address"]: w["status"] for w in c["wallet_checks"]}
        self.assertIn("NOT loaded", status["A"])
        self.assertEqual(status["B"], "history loaded")

    def test_failed_history_is_reported_not_counted(self):
        top = [holder("A", 0.10), holder("B", 0.08)]
        bad = {"ok": False, "events": 0, "oldest_ts": None, "newest_ts": None, "truncated": False}
        ok = {"ok": True, "events": 1, "oldest_ts": time.time() - 60, "newest_ts": time.time(), "truncated": False}
        c = self.run_enrich(top, {}, {"A": (set(), [], bad), "B": (set(), [], ok)})
        self.assertEqual(c["wallets_followed"], 1)
        self.assertEqual(c["wallets_failed"], 1)

    def test_limit_and_small_holders_are_listed_as_skipped(self):
        top = [holder(f"W{i}", 0.05) for i in range(flows.MAX_WALLETS + 2)] + [holder("TINY", 0.001)]
        ok = {"ok": True, "events": 1, "oldest_ts": time.time() - 60, "newest_ts": time.time(), "truncated": False}
        hist = {f"W{i}": (set(), [], ok) for i in range(flows.MAX_WALLETS + 2)}
        c = self.run_enrich(top, {}, hist)
        self.assertEqual(c["wallets_followed"], flows.MAX_WALLETS)
        statuses = [w["status"] for w in c["wallet_checks"]]
        self.assertEqual(sum(s.startswith("not looked at") for s in statuses), 2)
        self.assertTrue(statuses[-1].startswith("skipped: holds under"))

    def test_truncated_history_reports_shorter_lookback(self):
        top = [holder("A", 0.10)]
        cut = {"ok": True, "events": 100, "oldest_ts": time.time() - 5 * 3600, "newest_ts": time.time(), "truncated": True}
        c = self.run_enrich(top, {}, {"A": (set(), [], cut)})
        self.assertLess(c["lookback_hours_reached_min"], 6)
        self.assertTrue(any("only goes back" in line for line in flows.coverage_lines(c)))

    def test_exchange_move_is_found(self):
        top = [holder("A", 0.10)]
        now = time.time()
        ok = {"ok": True, "events": 1, "oldest_ts": now - 60, "newest_ts": now, "truncated": False}
        sent = [{"to": "X", "to_name": "Binance deposit", "amount": 20000.0, "ts": now - 600}]
        c = self.run_enrich(top, {}, {"A": (set(), sent, ok)})
        self.assertEqual(len(c["exchange_moves"]), 1)
        self.assertAlmostEqual(c["exchange_moves"][0]["to_exchanges_24h"], 20000.0)

    def test_failures_are_recorded(self):
        del holders.FAILURES[:]
        holders.note_failure("https://example.test/x", "HTTP 500")
        self.assertEqual(len(holders.FAILURES), 1)
        del holders.FAILURES[:]


class WalletsOnly(unittest.TestCase):
    def test_ticker_split(self):
        import scan
        self.assertEqual(scan.split_ticker("1000PEPEUSDT"), ("PEPE", 1000))
        self.assertEqual(scan.split_ticker("evaa"), ("EVAA", 1))

    def test_wallets_only_does_not_need_binance(self):
        import scan
        rep = report([holder("A", 0.10)])
        rep["chains"][0].update(
            wallet_checks=[{"address": "A", "status": "history loaded"}], wallets_followed=1, wallets_skipped=0,
            wallets_failed=0, wallets_listed=1, lookback_hours_requested=24.0, lookback_hours_reached_min=24.0)
        with mock.patch.object(scan, "light_price", return_value=(None, None)), \
             mock.patch.object(scan.holders, "check", return_value=rep), \
             mock.patch.object(scan.flows, "enrich", side_effect=lambda r, **k: r):
            out = scan.wallets_only("EVAA", 24.0, trace=False)
        self.assertEqual(out["mode"], "wallets-only")
        self.assertEqual(out["requested_hours"], 24.0)
        self.assertIsNotNone(out["price_note"])


if __name__ == "__main__":
    unittest.main()
