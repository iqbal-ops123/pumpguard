"""A busy wallet that deals with many wallets must not be read as one big holder (no network)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import bscflows as bf  # noqa: E402

BUSY = "0x53f78a071d04224b8e254e243fffc6d9f2f3fa23"
QUIET = "0x9f2fa8543a0458c5e33c83693f5889237a8fec60"
RELAY = "0xc8e4000000000000000000000000000000002e2e"
BITGET = "0xed9ab5bc05a0152b9dc2f7902e8369af7bc18771"
SUPPLY = 30_000_000.0
LABELS = {BITGET: {"label": "Bitget", "confidence": "likely", "source": "inferred"}}


def h(n):
    return "0x" + format(n, "064x")


def build(origin, many):
    tr, n = [], 0
    if many:   # the origin trades with many different wallets
        for i in range(25):
            n += 1
            tr.append((100 + i, origin, "0x" + format(0xA000 + i, "040x"), 1000.0, h(n), 0))
    n += 1
    tr.append((200, origin, RELAY, 50_000.0, h(n), 0))
    n += 1
    tr.append((201, RELAY, BITGET, 50_000.0, h(n), 0))
    info = {origin: {"kind": "wallet", "balance": 100_000.0}, RELAY: {"kind": "wallet", "balance": 0.0},
            BITGET: {"kind": "wallet", "balance": 400_000.0}}
    return bf.analyze(tr, info, LABELS, SUPPLY, hours=14, latest=300, spb=0.45, now=1_800_000_000)


class ServiceLike(unittest.TestCase):
    def test_busy_origin_is_flagged_and_route_is_weakened(self):
        r = build(BUSY, many=True)
        self.assertEqual([s["address"] for s in r["service_like"]], [BUSY])
        route = next(x for x in r["routes"] if x["to"] == BITGET)
        self.assertEqual(route["origin_kind"], "service-like")
        self.assertTrue(any("exchange or service" in t for t in route["route_reasons"]))
        self.assertTrue(any("weak evidence" in f for f in r["findings"]))

    def test_quiet_origin_is_not_flagged(self):
        r = build(QUIET, many=False)
        self.assertEqual(r["service_like"], [])
        route = next(x for x in r["routes"] if x["to"] == BITGET)
        self.assertEqual(route["origin_kind"], "unknown wallet")

    def test_service_route_does_not_add_hub_points(self):
        trace = {"supply": SUPPLY, "window_hours": 14, "exchanges": [],
                 "hubs": [{"address": "x"}], "routes": [{"origin_kind": "service-like"}]}
        self.assertEqual(bf.score_trace(trace)[0], 0)
        trace["routes"] = [{"origin_kind": "unknown wallet"}]
        self.assertEqual(bf.score_trace(trace)[0], 5)


if __name__ == "__main__":
    unittest.main()
