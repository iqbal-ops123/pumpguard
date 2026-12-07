"""Transfer-by-transfer attribution tests (no network).

The EVAA cases use the real wallet addresses seen in the Nov 25 2026 scans. The amounts and
transaction hashes are made up for the test, except that the 23,780.7 relay amount is the one
reported in that scan.  Run: python3 -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import bscflows as bf  # noqa: E402

HUB = "0x53f78a071d04224b8e254e243fffc6d9f2f3fa23"
RELAY_566B = "0x566b30470d7ad97419a48900dc869bd7148736b8"
RELAY_035A = "0x035ae7d933dcbfe617ffba194a88af0c2867b90c"
RELAY_6AAB = "0x6aaba3c4c0c373c64fbaa0c850f45bf33b7032d2"
OTHER_9F2F = "0x9f2fa8543a0458c5e33c83693f5889237a8fec60"
OTHER_8782 = "0x8782163068c7cd74d2510768a61135c1e4eb07b3"
BITGET = "0xed9ab5bc05a0152b9dc2f7902e8369af7bc18771"
GATE1 = "0x0d0707963952f2fba59dd06f2b425ace40b492fe"
SUPPLY = 30_000_000.0
LABELS = {
    BITGET: {"label": "Bitget", "confidence": "likely", "source": "inferred from flows"},
    GATE1: {"label": "Gate 1", "confidence": "confirmed", "source": "public explorer label"},
}
LATEST, SPB, NOW = 10_000, 0.45, 1_800_000_000


def txh(n):
    return "0x" + format(n, "064x")


def T(blk, f, t, v, n, idx=0):
    return (blk, f, t, v, txh(n), idx)


def wallet(balance=0.0):
    return {"kind": "wallet", "balance": balance}


def run(transfers, info, **kw):
    base = {BITGET: wallet(371_355.0), GATE1: wallet(1_351_036.0)}
    base.update(info)
    return bf.analyze(transfers, base, LABELS, SUPPLY, hours=14, latest=LATEST, spb=SPB, now=NOW, **kw)


class CleanRoute(unittest.TestCase):
    def setUp(self):
        # hub -> 0x566b -> Bitget, same amount, 45 seconds apart
        self.t = run([T(9000, HUB, RELAY_566B, 23780.7, 1), T(9100, RELAY_566B, BITGET, 23780.7, 2)],
                     {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})

    def test_route_found_from_the_hub(self):
        self.assertEqual(len(self.t["routes"]), 1)
        r = self.t["routes"][0]
        self.assertEqual((r["from"], r["via"], r["to"]), (HUB, [RELAY_566B], BITGET))
        self.assertEqual(self.t["unattributed"], [])

    def test_two_separate_confidence_ratings(self):
        r = self.t["routes"][0]
        self.assertEqual(r["route_confidence"], "high")             # the transfer match is solid
        self.assertEqual(r["exchange_label"]["confidence"], "likely")  # but the last wallet is only likely Bitget
        self.assertEqual(r["exchange_label"]["name"], "Bitget")

    def test_every_leg_has_evidence(self):
        r = self.t["routes"][0]
        self.assertEqual(len(r["legs"]), 2)
        for leg in r["legs"]:
            self.assertTrue(leg["url"].startswith("https://bscscan.com/tx/0x"))
            self.assertIn("time_utc", leg)
            self.assertIn("block", leg)
            self.assertGreater(leg["amount"], 0)
        self.assertEqual({l["tx"] for l in r["legs"]}, {txh(1), txh(2)})
        self.assertTrue(r["route_reasons"])

    def test_wallet_activity_lists_who_is_sending(self):
        names = {w["address"]: w for w in self.t["wallet_activity"]}
        self.assertIn(RELAY_566B, names)
        self.assertEqual(names[RELAY_566B]["sent_to_exchanges"], 23780.7)
        self.assertIsNotNone(names[RELAY_566B]["last_sent_hours_ago"])


class EvaaRegression(unittest.TestCase):
    """The old rule said a relay was 'fed by' its biggest sender over the whole window. That is wrong
    when the big sender's coins already left. Transfer-by-transfer matching must not make that mistake."""

    def setUp(self):
        self.tr = [
            T(8900, OTHER_9F2F, RELAY_566B, 60000.0, 3),      # a bigger deposit from another wallet...
            T(8950, RELAY_566B, HUB, 60000.0, 4),             # ...which goes straight on to the hub
            T(9000, HUB, RELAY_566B, 23780.7, 1),             # then the hub sends 23,780.7
            T(9100, RELAY_566B, BITGET, 23780.7, 2),          # which goes to Bitget (likely)
        ]
        self.t = run(self.tr, {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0), OTHER_9F2F: wallet(0.0)})

    def test_old_rule_would_have_blamed_the_wrong_wallet(self):
        by_total = {}
        for _b, f, t, v, _h, _i in self.tr:
            if t == RELAY_566B:
                by_total[f] = by_total.get(f, 0) + v
        self.assertEqual(max(by_total, key=by_total.get), OTHER_9F2F)  # what the old code would pick

    def test_new_code_attributes_by_transfer(self):
        bitget_routes = [r for r in self.t["routes"] if r["to"] == BITGET]
        self.assertEqual(len(bitget_routes), 1)
        self.assertEqual(bitget_routes[0]["from"], HUB)
        self.assertEqual(bitget_routes[0]["via"], [RELAY_566B])
        self.assertEqual(bitget_routes[0]["route_confidence"], "high")
        self.assertEqual(bitget_routes[0]["exchange_label"]["confidence"], "likely")
        self.assertEqual(self.t["unattributed"], [])


class Ambiguity(unittest.TestCase):
    def setUp(self):
        self.t = run([
            T(9000, HUB, RELAY_035A, 100000.0, 5),
            T(9010, OTHER_8782, RELAY_035A, 100000.0, 6),
            T(9100, RELAY_035A, GATE1, 100000.0, 7),
            T(9110, RELAY_035A, GATE1, 100000.0, 8),
        ], {HUB: wallet(500_000.0), OTHER_8782: wallet(0.0), RELAY_035A: wallet(0.0)})

    def test_not_blamed_on_either_sender(self):
        self.assertEqual([r for r in self.t["routes"] if r["to"] == GATE1], [])
        self.assertEqual(len(self.t["unattributed"]), 2)
        self.assertEqual(sum(u["amount"] for u in self.t["unattributed"]), 200000.0)

    def test_candidates_and_reason_are_listed(self):
        first = max(self.t["unattributed"], key=lambda u: u["block"] * -1)  # the earlier deposit
        senders = {c["sender"] for c in first["candidates"]}
        self.assertEqual(senders, {HUB, OTHER_8782})
        self.assertIn("more than one sender", first["reason"])
        self.assertTrue(all(c["url"].startswith("https://bscscan.com/tx/") for c in first["candidates"]))
        self.assertTrue(first["url"].startswith("https://bscscan.com/tx/"))

    def test_second_send_is_not_forced_onto_a_sender(self):
        # after an ambiguous send, the coins left are of uncertain origin, so the next send is not matched either
        self.assertTrue(all(u["reason"] for u in self.t["unattributed"]))

    def test_exchange_totals_split_into_attributed_and_not(self):
        gate = next(e for e in self.t["exchanges"] if e["address"] == GATE1)
        self.assertEqual(gate["unattributed_in"], 200000.0)
        self.assertEqual(gate["attributed_in"], 0.0)

    def test_confirmed_label_is_separate_from_route_status(self):
        self.assertEqual(self.t["unattributed"][0]["exchange_label"]["confidence"], "confirmed")


class SplitsAndFees(unittest.TestCase):
    def test_split_transfer_is_attributed_to_the_one_sender(self):
        t = run([T(9000, HUB, RELAY_6AAB, 250000.0, 9), T(9100, RELAY_6AAB, BITGET, 100000.0, 10),
                 T(9110, RELAY_6AAB, BITGET, 150000.0, 11)],
                {HUB: wallet(1_000_000.0), RELAY_6AAB: wallet(0.0)})
        routes = sorted(t["routes"], key=lambda r: r["amount"])
        self.assertEqual([r["from"] for r in routes], [HUB, HUB])
        self.assertEqual([r["amount"] for r in routes], [100000.0, 150000.0])
        self.assertEqual(routes[0]["route_confidence"], "medium")   # part of a bigger deposit: not an exact match
        self.assertEqual(t["unattributed"], [])

    def test_small_fee_is_tolerated_and_recorded(self):
        t = run([T(9000, HUB, RELAY_6AAB, 20000.0, 12), T(9010, RELAY_6AAB, BITGET, 19800.0, 13)],
                {HUB: wallet(500_000.0), RELAY_6AAB: wallet(200.0)})
        # 200 tokens stayed behind (or were taken as a fee): still matched, but not rated high
        self.assertEqual(len(t["routes"]), 1)
        r = t["routes"][0]
        self.assertEqual(r["from"], HUB)
        self.assertEqual(r["route_confidence"], "medium")

    def test_merge_of_deposits_from_one_sender(self):
        t = run([T(9000, HUB, RELAY_6AAB, 60000.0, 14), T(9005, HUB, RELAY_6AAB, 40000.0, 15),
                 T(9100, RELAY_6AAB, BITGET, 100000.0, 16)],
                {HUB: wallet(500_000.0), RELAY_6AAB: wallet(0.0)})
        self.assertEqual(len(t["routes"]), 1)
        r = t["routes"][0]
        self.assertEqual(r["from"], HUB)
        self.assertEqual(len(r["legs"]), 3)   # the deposit into the exchange plus both deposits that fed it
        self.assertEqual(r["route_confidence"], "medium")

    def test_merge_of_deposits_from_two_senders_names_both(self):
        t = run([T(9000, HUB, RELAY_6AAB, 60000.0, 17), T(9005, OTHER_9F2F, RELAY_6AAB, 40000.0, 18),
                 T(9100, RELAY_6AAB, BITGET, 100000.0, 19)],
                {HUB: wallet(500_000.0), OTHER_9F2F: wallet(0.0), RELAY_6AAB: wallet(0.0)})
        r = t["routes"][0]
        self.assertTrue(str(r["from"]).startswith("several senders"))
        self.assertTrue(r["upstream_note"])


class OrderAndTiming(unittest.TestCase):
    def test_send_before_the_deposit_cannot_be_matched_to_it(self):
        t = run([T(9000, RELAY_566B, BITGET, 20000.0, 20), T(9010, HUB, RELAY_566B, 20000.0, 21)],
                {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})
        self.assertEqual(t["routes"], [])
        self.assertEqual(len(t["unattributed"]), 1)

    def test_same_block_uses_log_index(self):
        before = run([T(9000, HUB, RELAY_566B, 20000.0, 22, idx=3), T(9000, RELAY_566B, BITGET, 20000.0, 23, idx=5)],
                     {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})
        after = run([T(9000, HUB, RELAY_566B, 20000.0, 22, idx=5), T(9000, RELAY_566B, BITGET, 20000.0, 23, idx=3)],
                    {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})
        self.assertEqual(len(before["routes"]), 1)
        self.assertEqual(len(after["routes"]), 0)

    def test_old_deposit_is_not_matched_to_a_much_later_send(self):
        lag = int(bf.MAX_LAG_HOURS * 3600 / SPB)
        t = run([T(1000, HUB, RELAY_566B, 20000.0, 24), T(1000 + lag + 50, RELAY_566B, BITGET, 20000.0, 25)],
                {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})
        self.assertEqual(t["routes"], [])
        self.assertEqual(len(t["unattributed"]), 1)

    def test_wallet_balance_not_checked_means_no_attribution(self):
        # without the wallet's balance we cannot rule out older coins, so nothing is blamed on a sender
        t = bf.analyze([T(9000, HUB, RELAY_566B, 20000.0, 26), T(9100, RELAY_566B, BITGET, 20000.0, 27)],
                       {HUB: wallet(500_000.0), BITGET: wallet(1.0)}, LABELS, SUPPLY, hours=14, latest=LATEST, spb=SPB, now=NOW)
        # RELAY is not in info, so it is not treated as a relay at all: a plain single-hop deposit
        self.assertEqual(t["routes"], [])
        self.assertEqual(len(t["direct_deposits"]), 1)


class RealTimes(unittest.TestCase):
    def test_block_times_replace_estimates(self):
        t = run([T(9000, HUB, RELAY_566B, 23780.7, 1), T(9100, RELAY_566B, BITGET, 23780.7, 2)],
                {HUB: wallet(500_000.0), RELAY_566B: wallet(0.0)})
        self.assertEqual(t["routes"][0]["legs"][0]["time_source"], "estimated")
        bf.attach_times(t, {9000: 1_799_990_000, 9100: 1_799_990_045})
        sources = {l["time_source"] for l in t["routes"][0]["legs"]}
        self.assertEqual(sources, {"block"})
        self.assertEqual(sorted(l["timestamp"] for l in t["routes"][0]["legs"]), [1_799_990_000, 1_799_990_045])


if __name__ == "__main__":
    unittest.main()
