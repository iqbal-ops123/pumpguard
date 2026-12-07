import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import verdict  # noqa: E402


def row(**kw):
    base = {"oi_to_market_cap": 1.03, "change_24h": 0.94, "futures_to_spot": None, "funding_8h": 0.0005,
            "top_trader_long_short": 1.53, "all_account_long_short": 0.47, "market_cap_usd": 4.2e7}
    base.update(kw)
    return base


class Verdict(unittest.TestCase):
    def test_extreme_market_is_very_high(self):
        v = verdict.build(row())
        self.assertEqual(v["risk"], "Very high")
        self.assertTrue(any("no spot" in s.lower() for s in v["story"]))
        self.assertIn("Wallet flows were not checked in this scan.", v["could_not_verify"])

    def test_calm_market_is_low(self):
        v = verdict.build(row(oi_to_market_cap=0.05, change_24h=0.01, futures_to_spot=3.0,
                              funding_8h=0.0001, top_trader_long_short=1.0, all_account_long_short=1.0))
        self.assertEqual(v["risk"], "Low")

    def test_busy_wallet_routes_are_not_a_seller(self):
        holders = {"chains": [{"bsc_trace": {"routes": [{"origin_kind": "service-like", "amount": 5e4, "route_confidence": "high"}],
                                             "service_like": [{"address": "0x1"}], "exchanges": [], "supply": 3e7,
                                             "window_hours": 14, "unattributed": []}}]}
        v = verdict.build(row(holders=holders))
        text = " ".join(v["story"])
        self.assertIn("no clear sign of one big holder selling", text)
        self.assertNotIn("splitting a sale", text)

    def test_exchange_to_exchange_route_is_not_a_seller(self):
        holders = {"chains": [{"bsc_trace": {"routes": [{"origin_kind": "exchange wallet", "amount": 1.3e4, "route_confidence": "high"}],
                                             "service_like": [], "exchanges": [], "supply": 3e7,
                                             "window_hours": 14, "unattributed": []}}]}
        text = " ".join(verdict.build(row(holders=holders))["story"])
        self.assertIn("no clear sign of one big holder selling", text)

    def test_text_has_no_em_dash_and_no_advice(self):
        v = verdict.build(row())
        blob = " ".join(v["story"] + v["could_not_verify"] + [v["note"]]).lower()
        self.assertNotIn("—", blob)
        for w in ("you should buy", "you should sell", "short it", "go long"):
            self.assertNotIn(w, blob)


if __name__ == "__main__":
    unittest.main()
