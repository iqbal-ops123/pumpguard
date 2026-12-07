"""
PumpGuard BNB Chain flow trace: where are the coins really going?

Reads every transfer of one BNB Chain token over the last few hours (free public
RPC nodes, no key) and answers, in plain English:

  - How much was sold into DEX pools, and how much was bought out of them?
  - Which wallets collected coins from several sources (a "hub")?
  - Which wallets just passed coins along (a "pass-through" wallet)?
  - Which stashes were emptied?
  - Are coins flowing into labeled exchange wallets, and through which wallets?
  - Which wallets are sending coins right now?

How a route is built (version 0.3): every deposit into an exchange wallet is matched,
one transfer at a time, to the transfers that fed the relay wallet before it. The match
uses event order, amount, and timing. It handles splits (one big deposit sent on in
pieces), merges (several deposits sent on together) and small fees. When more than one
sender could have supplied the coins, the transfer is reported as UNATTRIBUTED instead
of guessing. Every route lists its transactions, so you can check it yourself.

Two confidence ratings are kept apart on purpose:
  - route confidence: how sure we are the coins really went from A to B to C
  - exchange label confidence: how sure we are the last wallet is that exchange

A coin arriving at an exchange wallet is not a sale. It is what usually comes
before one, so PumpGuard reports it as a warning sign, never as proof.

Blind spots (always shown in the report): trades inside exchanges, private
sales, and wallets nobody has labeled.

Standard library only. Usage:
  python3 bscflows.py 0xTOKEN_ADDRESS [--hours 14] [--json]
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

UA = "pumpguard-bscflows/0.3 (+https://github.com/iqbal-ops123/pumpguard)"
RPCS = ["https://bsc-rpc.publicnode.com", "https://bsc-dataseed.bnbchain.org"]
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 40
TIMEOUT = 25
LABELS_FILE = Path(__file__).with_name("labels.json")
SEL = {"decimals": "0x313ce567", "totalSupply": "0x18160ddd", "token0": "0x0dfe1681",
       "token1": "0xd21220a7", "balanceOf": "0x70a08231"}
TX_URL = "https://bscscan.com/tx/"

FEE_TOL = 0.01          # an outgoing transfer up to 1% below an incoming one still counts as the same coins
MAX_LAG_HOURS = 6.0     # coins older than this (inside a relay wallet) are not matched to a later send
EPS_REL = 1e-9
MAX_MERGE_LOTS = 12     # how many recent deposits to try when looking for a merge
MAX_MERGE_SIZE = 4      # how many deposits can be merged into one send
SERVICE_MIN_COUNTERPARTIES = 12   # a wallet that deals with this many different wallets acts like an exchange or service
SERVICE_MIN_TRANSFERS = 20        # ...and moved coins at least this many times in the window

SERVICE_REASON = "the starting wallet deals with many different wallets, so it may be an exchange or service wallet and this does not show one big holder selling"

BLIND_SPOTS = [
    "Trades inside exchanges and private (OTC) sales cannot be seen on the blockchain.",
    "Only wallets with a label are known as exchanges. An unlabeled wallet could be an exchange.",
    "Only the biggest wallets, and the wallets that fed exchange deposits, were looked up in detail, so small pieces may be missed.",
]

PSEUDO = {
    "opening": "coins already in the wallet before the window",
    "missing": "coins the free nodes returned no transfer for",
    "unknown": "older coins (this wallet's balance was not checked)",
}

FAILURES: list = []     # lookups that failed in this run (shown in the report)
_last_error = {"reason": ""}


def _fail(what, reason):
    FAILURES.append({"source": "BNB Chain node", "what": what, "reason": reason})


# ---------------------------------------------------------------- RPC helpers

def rpc(method, params):
    """One JSON-RPC call to the public nodes. Returns None when no node answers."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for url in RPCS:
        for _ in range(2):
            try:
                req = urllib.request.Request(url, data=body, headers={"content-type": "application/json", "User-Agent": UA})
                with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                    d = json.loads(r.read().decode())
                if "result" in d:
                    return d["result"]
                _last_error["reason"] = str((d.get("error") or {}).get("message", "node refused the request"))[:120]
                break  # the node refused this request (for example a range that is too large)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                _last_error["reason"] = type(e).__name__
                time.sleep(1)
    return None


def call(to, data, block="latest"):
    res = rpc("eth_call", [{"to": to, "data": data}, block])
    if res is None and block != "latest":
        res = rpc("eth_call", [{"to": to, "data": data}, "latest"])  # node does not serve that block: use the newest
    return res


def to_int(x):
    try:
        return int(x, 16)
    except (TypeError, ValueError):
        return None


def pad(address):
    return "0x" + "0" * 24 + address[2:].lower()


def short(address):
    return address[:6] + "..." + address[-4:]


def fmt(x):
    x = abs(x)
    if x >= 1e6:
        return f"{x / 1e6:.2f}M"
    if x >= 1e3:
        return f"{x / 1e3:.1f}K"
    return f"{x:.0f}"


def disp(a):
    """Short form of an address, or the text itself when it is not an address (for example 'several senders')."""
    return short(a) if isinstance(a, str) and a.startswith("0x") and len(a) == 42 else a


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ------------------------------------------------------------------- labels

def load_labels(extra=None):
    """Exchange wallets we know about. Each has a confidence: 'confirmed' or 'likely'."""
    labels = {}
    try:
        data = json.loads(LABELS_FILE.read_text())
        for a, v in (data.get("addresses") or {}).items():
            labels[a.lower()] = v
    except (OSError, ValueError):
        pass
    try:
        import holders  # the older label list from the holder check
        for a, l in holders.KNOWN_WALLETS.items():
            if a.startswith("0x") and "(exchange)" in l and a.lower() not in labels:
                labels[a.lower()] = {"label": l.replace(" (exchange)", ""), "confidence": "confirmed",
                                     "source": "public explorer label"}
    except ImportError:
        pass
    for a, v in (extra or {}).items():
        labels[a.lower()] = v
    return labels


# ------------------------------------------------------------ fetching logs

def seconds_per_block(latest):
    a = rpc("eth_getBlockByNumber", [hex(latest), False])
    b = rpc("eth_getBlockByNumber", [hex(latest - 20000), False])
    try:
        return (int(a["timestamp"], 16) - int(b["timestamp"], 16)) / 20000
    except (TypeError, KeyError, ValueError):
        return 0.45


def get_logs(flt, first, last, max_seconds=100, step=25000):
    """eth_getLogs in chunks that shrink when a node refuses.

    Returns (logs, complete, gaps). gaps lists the block ranges that could not be loaded.
    """
    out, a, t0, gaps = [], first, time.time(), []
    while a <= last:
        if time.time() - t0 > max_seconds:
            gaps.append([a, last])
            return out, False, gaps
        b = min(a + step - 1, last)
        res = rpc("eth_getLogs", [dict(flt, fromBlock=hex(a), toBlock=hex(b))])
        if res is None:
            if step > 2000:
                step //= 2
                continue
            gaps.append([a, b])
            _fail(f"eth_getLogs blocks {a}-{b}", _last_error["reason"] or "no answer")
            a = b + 1
            continue
        out += res
        a = b + 1
    return out, not gaps, gaps


def fetch_transfers(token, hours, max_seconds=100):
    latest = to_int(rpc("eth_blockNumber", []))
    if latest is None:
        _fail("eth_blockNumber", _last_error["reason"] or "no answer")
        return None
    spb = seconds_per_block(latest)
    first = latest - int(hours * 3600 / spb)
    logs, complete, gaps = get_logs({"address": token, "topics": [TRANSFER]}, first, latest, max_seconds)
    return {"latest": latest, "first": first, "spb": spb, "complete": complete, "gaps": gaps, "logs": logs}


def parse_logs(logs, dec):
    """Transfers as (block, from, to, amount, tx, log_index)."""
    tr = []
    for l in logs:
        if len(l.get("topics", [])) < 3:
            continue
        tr.append((int(l["blockNumber"], 16), "0x" + l["topics"][1][-40:], "0x" + l["topics"][2][-40:],
                   int(l["data"], 16) / 10 ** dec, l["transactionHash"], to_int(l.get("logIndex")) or 0))
    return tr


def normalize(tr):
    """Transfers as 6-tuples (block, from, to, amount, tx, log_index). Older 5-tuples keep their list order."""
    return [(x[0], x[1], x[2], x[3], x[4], x[5] if len(x) > 5 else pos) for pos, x in enumerate(tr)]


def _order(x):
    return (x[0], x[5])


# ------------------------------------------------------- looking at wallets

def addr_info(addr, token, dec, block="latest"):
    """What kind of address is this, and how much of the token does it hold at that block?"""
    failed = []
    code = rpc("eth_getCode", [addr, "latest"])
    if code is None:
        failed.append("eth_getCode")
    is_contract = code not in (None, "0x")
    pool = False
    if is_contract:
        t = pad(token)
        pool = call(addr, SEL["token0"]) == t or call(addr, SEL["token1"]) == t
    bal = to_int(call(token, SEL["balanceOf"] + pad(addr)[2:], block))
    if bal is None:
        failed.append("balanceOf")
    return {"kind": "pool" if pool else ("contract" if is_contract else "wallet"),
            "balance": bal / 10 ** dec if bal is not None else None, "failed": failed}


def pick_addresses(tr, labels, per_side=15):
    sent, recv = defaultdict(float), defaultdict(float)
    for _b, f, t, v, *_ in tr:
        if f != ZERO and t != ZERO:
            sent[f] += v
            recv[t] += v
    top = set(sorted(sent, key=sent.get, reverse=True)[:per_side]) | set(sorted(recv, key=recv.get, reverse=True)[:per_side])
    return sorted(top | {a for a in labels if a in sent or a in recv})


def route_addresses(tr, labels, known, per_exchange=25, senders_each=3):
    """Wallets that fed exchange deposits, and the wallets that fed those, so relays are not missed."""
    tr = normalize(tr)
    feeders = set()
    for ex in labels:
        deps = sorted((r for r in tr if r[2] == ex and r[1] not in (ZERO, ex)), key=lambda r: -r[3])[:per_exchange]
        feeders |= {r[1] for r in deps}
    second = set()
    for w in feeders:
        ins = defaultdict(float)
        for r in tr:
            if r[2] == w and r[1] != ZERO:
                ins[r[1]] += r[3]
        second |= set(sorted(ins, key=ins.get, reverse=True)[:senders_each])
    return sorted((feeders | second) - set(known) - set(labels))


# ------------------------------------------- matching deposits to later sends

def _lot(kind, src, amount, order=None, tx=None, blk=None):
    return {"kind": kind, "src": src, "amount": amount, "remaining": amount, "order": order,
            "tx": tx, "blk": blk, "uncertain": False}


def _sender_key(lot):
    return lot["src"] if lot["kind"] == "transfer" else lot["kind"]


def _candidates(lots):
    return [{"sender": l["src"] if l["kind"] == "transfer" else PSEUDO[l["kind"]], "kind": l["kind"],
             "tx": l["tx"], "block": l["blk"], "amount": l["remaining"] if l["remaining"] != float("inf") else None}
            for l in lots]


def _consume_prorata(lots, amount):
    """Several senders could have supplied this send: take it from all of them in proportion and flag them."""
    finite = [l for l in lots if l["remaining"] != float("inf")]
    total = sum(l["remaining"] for l in finite)
    for l in lots:
        l["uncertain"] = True
    if total <= 0:
        return
    take = min(amount, total)
    for l in finite:
        l["remaining"] = max(l["remaining"] - take * l["remaining"] / total, 0.0)


def _unattributed(reason, lots, **extra):
    return dict({"status": "unattributed", "method": None, "legs": [], "fee": 0.0, "fee_fraction": 0.0,
                 "reason": reason, "candidates": _candidates(lots)}, **extra)


def _attribute_out(r, lots, lag_blocks, fee_tol):
    """Decide which earlier deposit(s) one outgoing transfer came from. Consumes the matched coins."""
    blk, _f, _t, a, _h, _idx = r
    eps = EPS_REL * max(1.0, a)
    elig = [l for l in lots if l["remaining"] > eps and (l["kind"] != "transfer" or blk - l["blk"] <= lag_blocks)]
    cover = [l for l in elig if l["remaining"] >= a * (1 - EPS_REL)]
    senders = {_sender_key(l) for l in cover}

    if cover and len(senders) == 1:
        exact = [l for l in cover if l["remaining"] * (1 - fee_tol) <= a * (1 + EPS_REL)]
        lot = (exact or cover)[0]
        if lot["kind"] != "transfer":
            if lot["remaining"] != float("inf"):
                lot["remaining"] = max(lot["remaining"] - a, 0.0)
            return _unattributed("these coins were already in the wallet before the window, or the wallet was not checked, "
                                 "so they cannot be tied to a transfer we can see", [lot])
        if lot["uncertain"]:
            lot["remaining"] = max(lot["remaining"] - a, 0.0)
            return _unattributed("an earlier send out of this wallet could have used part of this deposit, "
                                 "so the match is not certain", [lot])
        if exact:
            fee = lot["remaining"] - a
            frac = fee / lot["remaining"] if lot["remaining"] else 0.0
            lot["remaining"] = 0.0
            return {"status": "attributed", "method": "exact", "legs": [{"lot": lot, "taken": a + fee}],
                    "fee": fee, "fee_fraction": frac, "reason": "", "candidates": []}
        lot["remaining"] -= a
        return {"status": "attributed", "method": "split", "legs": [{"lot": lot, "taken": a}],
                "fee": 0.0, "fee_fraction": 0.0, "reason": "", "candidates": []}

    if len(senders) >= 2:
        _consume_prorata(cover, a)
        return _unattributed("more than one sender could have supplied these coins", cover)

    # Nothing covers the send alone: try merging several deposits.
    pool = elig[-MAX_MERGE_LOTS:]
    combos = []
    for size in range(2, MAX_MERGE_SIZE + 1):
        for combo in itertools.combinations(pool, size):
            if any(l["remaining"] == float("inf") for l in combo):
                continue
            s = sum(l["remaining"] for l in combo)
            if s >= a * (1 - EPS_REL) and s * (1 - fee_tol) <= a * (1 + EPS_REL):
                combos.append(combo)
    if not combos:
        return _unattributed("the wallet sent out more than the transfers we can see into it "
                             "(the free nodes may have missed some)", elig)
    sender_sets = {frozenset(_sender_key(l) for l in c) for c in combos}
    union = list({id(l): l for c in combos for l in c}.values())
    if len(sender_sets) == 1:
        combo = combos[0]
        if all(l["kind"] == "transfer" and not l["uncertain"] for l in combo):
            s = sum(l["remaining"] for l in combo)
            legs = [{"lot": l, "taken": l["remaining"]} for l in combo]
            for l in combo:
                l["remaining"] = 0.0
            return {"status": "attributed", "method": "merge", "legs": legs, "fee": s - a,
                    "fee_fraction": (s - a) / s if s else 0.0, "reason": "", "candidates": []}
    _consume_prorata(union, a)
    return _unattributed("more than one combination of deposits could have supplied these coins", union)


def attribute_wallet(wallet, rows, opening, lag_blocks, fee_tol=FEE_TOL):
    """Walk through one wallet's activity in order and match every send to the deposits before it.

    rows: all transfers touching the wallet. opening: coins held before the window (None = not known).
    Returns {(tx, log_index): result} for every outgoing transfer.
    """
    lots, results = [], {}
    tol = 1e-6
    if opening is None:
        lots.append(_lot("unknown", None, float("inf")))
    elif opening > tol:
        lots.append(_lot("opening", None, opening))
    elif opening < -tol:
        lots.append(_lot("missing", None, -opening))
    for r in sorted(rows, key=_order):
        blk, f, t, v, h, idx = r
        if t == wallet and f != wallet:
            lots.append(_lot("transfer", f, v, order=(blk, idx), tx=h, blk=blk))
        elif f == wallet and t != wallet:
            results[(h, idx)] = _attribute_out(r, lots, lag_blocks, fee_tol)
    return results


# ----------------------------------------------------------------- analysis

def _kind(addr, service_like, labels):
    if addr in labels:
        return "exchange wallet"
    return "service-like" if addr in service_like else "unknown wallet"


def analyze(tr, info, labels, supply, hours=None, latest=None, spb=0.45, now=None,
            fee_tol=FEE_TOL, max_lag_hours=MAX_LAG_HOURS):
    """Pure logic on transfers (block, from, to, amount, tx[, log_index]) and wallet info. Easy to test."""
    tr = normalize(tr)
    now = time.time() if now is None else now
    sent, recv = defaultdict(float), defaultdict(float)
    in_all, out_all = defaultdict(float), defaultdict(float)
    recv_from = defaultdict(lambda: defaultdict(float))
    sent_to = defaultdict(lambda: defaultdict(float))
    for _b, f, t, v, _h, _i in tr:
        out_all[f] += v
        in_all[t] += v
        if f == ZERO or t == ZERO:
            continue
        sent[f] += v
        recv[t] += v
        recv_from[t][f] += v
        sent_to[f][t] += v

    pools = {a for a, i in info.items() if i["kind"] == "pool"}
    exch = {a for a in labels if sent[a] or recv[a] or a in info}

    # Busy wallets that deal with many different wallets behave like exchange or service wallets,
    # not like one big holder. A route that starts at one is weak evidence of a single seller.
    cps, tcount = defaultdict(set), defaultdict(int)
    for _b, f, t, _v, _h, _i in tr:
        if f == ZERO or t == ZERO:
            continue
        cps[f].add(t)
        cps[t].add(f)
        tcount[f] += 1
        tcount[t] += 1
    service_like = {a for a in cps if a not in labels and a not in pools
                    and len(cps[a]) >= SERVICE_MIN_COUNTERPARTIES and tcount[a] >= SERVICE_MIN_TRANSFERS}
    floor = supply * 0.0005 if supply else 0.0
    bal = lambda a: (info.get(a) or {}).get("balance")

    pass_through = []
    for a, i in info.items():
        if a in pools or a in exch or a in service_like:
            continue
        r, s, b = recv[a], sent[a], i.get("balance")
        if r >= floor and r > 0 and b is not None and s >= 0.85 * r and b <= 0.15 * r:
            pass_through.append(a)
    pt = set(pass_through)

    def name(a):
        if a in labels:
            return f"{labels[a]['label']} ({labels[a]['confidence']})"
        if a in service_like:
            return f"busy wallet {short(a)} (acts like an exchange or service)"
        if a in pt:
            return f"pass-through wallet {short(a)}"
        if a in pools:
            return f"DEX pool {short(a)}"
        return short(a)

    sells = sum(v for _b, f, t, v, *_ in tr if t in pools)
    buys = sum(v for _b, f, t, v, *_ in tr if f in pools)

    hubs = []
    for a, i in info.items():
        if a in pools or a in exch or a in pt or a in service_like:
            continue
        net, b = recv[a] - sent[a], i.get("balance") or 0
        sources = sorted(((s, v) for s, v in recv_from[a].items() if v >= floor), key=lambda x: -x[1])
        if supply and net >= supply * 0.005 and len(sources) >= 2 and b >= 0.5 * net:
            dests = sorted(sent_to[a].items(), key=lambda x: -x[1])[:5]
            hubs.append({
                "address": a, "received": recv[a], "forwarded": sent[a], "balance": b,
                "share_of_supply": b / supply,
                "sources": [{"address": s, "amount": v, "kind": (info.get(s) or {}).get("kind")} for s, v in sources[:5]],
                "destinations": [{"address": d, "amount": v, "name": name(d)} for d, v in dests],
            })
    hubs.sort(key=lambda h: -h["balance"])

    drained = []
    for a, i in info.items():
        if a in pools or a in exch or a in pt or a in service_like:
            continue
        out, b = sent[a] - recv[a], i.get("balance")
        if supply and out >= supply * 0.005 and b is not None and b <= 0.05 * sent[a]:
            top = max(sent_to[a].items(), key=lambda x: x[1])
            drained.append({"address": a, "kind": i["kind"], "sent": sent[a], "balance": b,
                            "main_destination": top[0], "main_destination_name": name(top[0])})
    drained.sort(key=lambda d: -d["sent"])

    # ---- match every exchange deposit to the transfers that fed it, one transfer at a time
    lag_blocks = int(max_lag_hours * 3600 / spb) if spb else 10 ** 9
    books = {}

    def book(w):
        if w not in books:
            rows = [r for r in tr if r[1] == w or r[2] == w]
            b = bal(w)
            opening = None if b is None else b - (in_all[w] - out_all[w])
            books[w] = attribute_wallet(w, rows, opening, lag_blocks, fee_tol)
        return books[w]

    def leg(blk, f, t, v, h, idx, taken=None):
        d = {"tx": h, "url": (TX_URL + h) if h else None, "block": blk, "log_index": idx,
             "from": f, "to": t, "amount": v}
        if taken is not None and abs(taken - v) > 1e-9 * max(1.0, v):
            d["amount_used"] = taken
        if latest is not None:
            ts = now - max(latest - blk, 0) * spb
            d["timestamp"], d["time_utc"], d["time_source"] = int(ts), iso(ts), "estimated"
        return d

    def label_info(a):
        l = labels[a]
        return {"name": l["label"], "confidence": l["confidence"], "source": l.get("source", "")}

    def hop_confidence(res, lag_s):
        if res["method"] == "exact" and res["fee_fraction"] <= 0.001 and lag_s <= 3600:
            return "high"
        return "medium"

    def hop_reasons(res, lag_s):
        out = []
        if res["method"] == "exact":
            out.append("the amount sent on matches the amount received" +
                       (f" (difference {fmt(res['fee'])}, treated as a fee)" if res["fee"] > 0 else ""))
        elif res["method"] == "split":
            out.append("this send used part of a bigger deposit (a split)")
        elif res["method"] == "merge":
            out.append(f"this send combined {len(res['legs'])} deposits from the same sender")
        out.append(f"sent on {lag_s / 60:.0f} minutes after the deposit" if lag_s >= 60 else "sent on within a minute of the deposit")
        out.append("no other sender could have supplied these coins")
        return out

    routes, direct, unattributed = [], [], []
    ex_stats = defaultdict(lambda: {"analyzed": 0, "attributed": 0.0, "unattributed": 0.0})
    dep_floor = supply * 0.0002 if supply else 0.0
    for ex in sorted(exch):
        deposits = [r for r in tr if r[2] == ex and r[1] not in (ZERO, ex) and r[1] not in pools and r[3] >= dep_floor]
        deposits.sort(key=lambda r: -r[3])
        for dep in deposits[:25]:
            ex_stats[ex]["analyzed"] += 1
            sender = dep[1]
            dep_leg = leg(*dep)
            if sender not in pt:
                ex_stats[ex]["attributed"] += dep[3]
                svc = sender in service_like
                direct.append({"from": sender, "via": [], "to": ex, "amount": dep[3], "legs": [dep_leg],
                               "route_confidence": "high",
                               "route_reasons": ["a single transfer straight from this wallet to the exchange wallet"]
                               + ([SERVICE_REASON] if svc else []),
                               "origin_kind": _kind(sender, service_like, labels),
                               "exchange_label": label_info(ex)})
                continue
            legs, wallets, confs, reasons = [dep_leg], [sender], [], []
            cur, w, upstream_note, fail = dep, sender, None, None
            for _depth in range(3):
                if w not in pt:
                    break
                res = book(w).get((cur[4], cur[5]))
                if res is None:
                    break
                if res["status"] != "attributed":
                    fail = res
                    break
                srcs = {l["lot"]["src"] for l in res["legs"]}
                lag_s = (cur[0] - min(l["lot"]["blk"] for l in res["legs"])) * spb
                confs.append(hop_confidence(res, lag_s))
                reasons += hop_reasons(res, lag_s)
                for l in res["legs"]:
                    lot = l["lot"]
                    legs.append(leg(lot["blk"], lot["src"], w, lot["amount"], lot["tx"], lot["order"][1], l["taken"]))
                if len(srcs) != 1:
                    wallets.append("several senders: " + ", ".join(sorted(short(s) for s in srcs)))
                    upstream_note = "this send combined deposits from more than one sender"
                    break
                u = next(iter(srcs))
                wallets.append(u)
                biggest = max(res["legs"], key=lambda l: l["lot"]["amount"])["lot"]
                cur, w = (biggest["blk"], u, w, biggest["amount"], biggest["tx"], biggest["order"][1]), u
            if fail is not None and len(wallets) == 1:
                # the very first relay mixed coins from several senders: nothing to attribute
                ex_stats[ex]["unattributed"] += dep[3]
                unattributed.append({
                    "wallet": sender, "to": ex, "tx": dep[4], "url": TX_URL + dep[4], "block": dep[0], "log_index": dep[5],
                    "amount": dep[3], "reason": fail["reason"], "exchange_label": label_info(ex),
                    "deposit": dep_leg,
                    "candidates": [dict(c, url=(TX_URL + c["tx"]) if c.get("tx") else None) for c in fail["candidates"]],
                })
                continue
            if fail is not None:
                upstream_note = "coins in " + short(w) + " could not be tied to one earlier sender: " + fail["reason"]
            ex_stats[ex]["attributed"] += dep[3]
            origin, via = wallets[-1], list(reversed(wallets[:-1]))
            svc = origin in service_like
            routes.append({
                "from": origin, "via": via, "to": ex, "amount": dep[3], "legs": legs,
                "route_confidence": "medium" if "medium" in confs or fail is not None or upstream_note else "high",
                "route_reasons": reasons + ([upstream_note] if upstream_note else []) + ([SERVICE_REASON] if svc else []),
                "origin_kind": _kind(origin, service_like, labels),
                "exchange_label": label_info(ex), "upstream_note": upstream_note,
            })
    routes.sort(key=lambda r: -r["amount"])
    direct.sort(key=lambda r: -r["amount"])
    unattributed.sort(key=lambda r: -r["amount"])

    exchanges = []
    for a in sorted(exch):
        feeders = []
        for f, v in sorted(recv_from[a].items(), key=lambda x: -x[1])[:5]:
            row = {"address": f, "amount": v, "via_pass_through": f in pt}
            via_route = next((r for r in routes if r["to"] == a and r["via"] and r["via"][-1] == f), None)
            if via_route:
                row["fed_by"] = via_route["from"]
            feeders.append(row)
        st = ex_stats[a]
        exchanges.append({
            "address": a, "label": labels[a]["label"], "confidence": labels[a]["confidence"],
            "balance": bal(a), "received": recv[a], "sent": sent[a], "net": recv[a] - sent[a], "feeders": feeders,
            "deposits_analyzed": st["analyzed"], "attributed_in": st["attributed"], "unattributed_in": st["unattributed"],
        })

    findings = []
    if pools:
        findings.append(f"DEX pools: {fmt(sells)} tokens sold into pools and {fmt(buys)} bought out of them "
                        f"(net {'sold' if sells >= buys else 'bought'}: {fmt(sells - buys)}).")
    for e in exchanges:
        if e["net"] > 0 and supply and e["net"] >= supply * 0.001:
            findings.append(f"The {e['label']} exchange wallet ({e['confidence']} label) gained {fmt(e['net'])} tokens "
                            f"({e['net'] / supply * 100:.2f}% of supply) and holds {fmt(e['balance'] or 0)} now.")
    for h in hubs:
        findings.append(f"Wallet {short(h['address'])} collected {fmt(h['received'])} tokens from {len(h['sources'])} sources "
                        f"and holds {fmt(h['balance'])} now ({h['share_of_supply'] * 100:.1f}% of supply). "
                        f"It passed on {fmt(h['forwarded'])}.")
    for d in drained[:4]:
        findings.append(f"A {d['kind']} ({short(d['address'])}) sent out {fmt(d['sent'])} tokens and now holds {fmt(d['balance'] or 0)}. "
                        f"Main destination: {d['main_destination_name']}.")
    for c in routes[:4]:
        path = " -> ".join([name(c["from"]) if c["from"] in labels or c["from"] in pt or c["from"] in service_like else disp(c["from"])]
                           + [name(v) for v in c["via"]] + [name(c["to"])])
        findings.append(f"Route: {path}: {fmt(c['amount'])} tokens. Route confidence {c['route_confidence']}; "
                        f"exchange label {c['exchange_label']['confidence']}."
                        + (" The starting wallet looks like an exchange or service wallet, so this is weak evidence of one big seller."
                           if c.get("origin_kind") in ("service-like", "exchange wallet") else ""))
    if unattributed:
        findings.append(f"{len(unattributed)} deposit(s) totaling {fmt(sum(u['amount'] for u in unattributed))} tokens reached exchange "
                        "wallets through relay wallets that mixed coins from several senders, so they are not tied to any one source.")
    if service_like:
        findings.append(f"{len(service_like)} busy wallet(s) deal with many different wallets "
                        f"({', '.join(short(a) for a in sorted(service_like, key=lambda a: -tcount[a])[:3])}). "
                        "They may be exchange or service wallets, so their transfers are not treated as one big holder.")
    if pt:
        findings.append(f"{len(pt)} pass-through wallet(s) received coins and sent nearly all of them on. "
                        "That is how a big holder can split a large move into small pieces.")

    big = []
    if latest is not None:
        for blk, f, t, v, h, idx in sorted(tr, key=lambda x: -x[3])[:8]:
            ts = now - max(latest - blk, 0) * spb
            big.append({"hours_ago": round((latest - blk) * spb / 3600, 1), "amount": v, "from": name(f), "to": name(t),
                        "tx": h, "url": TX_URL + h, "block": blk, "timestamp": int(ts), "time_utc": iso(ts), "time_source": "estimated"})

    senders = []
    for a in sorted(sent, key=sent.get, reverse=True):
        if sent[a] <= 0 or a in pools or len(senders) >= 15:
            continue
        outs = [r for r in tr if r[1] == a and r[2] != ZERO]
        last_blk = max(r[0] for r in outs)
        to_ex = sum(v for d, v in sent_to[a].items() if d in exch)
        senders.append({
            "address": a, "name": name(a), "kind": (info.get(a) or {}).get("kind", "not looked up"),
            "received": recv[a], "sent": sent[a], "net": recv[a] - sent[a], "balance": bal(a),
            "send_count": len(outs),
            "last_sent_hours_ago": round((latest - last_blk) * spb / 3600, 2) if latest is not None else None,
            "sent_to_exchanges": to_ex,
            "top_destinations": [{"address": d, "name": name(d), "amount": v}
                                 for d, v in sorted(sent_to[a].items(), key=lambda x: -x[1])[:3]],
        })

    return {
        "window_hours": hours, "transfers": len(tr), "moved": sum(t[3] for t in tr),
        "supply": supply, "pools_found": sorted(pools),
        "dex": {"sold_into_pools": sells, "bought_from_pools": buys},
        "exchanges": exchanges, "hubs": hubs, "pass_through": pass_through, "drained": drained,
        "service_like": [{"address": a, "counterparties": len(cps[a]), "transfers": tcount[a]}
                         for a in sorted(service_like, key=lambda a: -tcount[a])],
        "routes": routes, "direct_deposits": direct[:8], "unattributed": unattributed,
        "wallet_activity": senders, "biggest_transfers": big, "findings": findings, "blind_spots": BLIND_SPOTS,
        "matching_rules": {"fee_tolerance": fee_tol, "max_lag_hours": max_lag_hours,
                           "note": "A send is tied to an earlier deposit only when one sender could have supplied it."},
    }


def score_trace(trace):
    """Points and plain-English reasons. Small on purpose: a deposit is a warning, not proof."""
    supply = trace.get("supply") or 0
    if not supply:
        return 0, []
    pts, reasons = 0, []
    net_in = sum(max(e["net"], 0) for e in trace["exchanges"])
    share = net_in / supply
    if share >= 0.01:
        pts += 15
        reasons.append(f"On BNB Chain, labeled exchange wallets gained {share * 100:.1f}% of the supply in the last {trace['window_hours']}h (usually comes before selling)")
    elif share >= 0.003:
        pts += 8
        reasons.append(f"On BNB Chain, labeled exchange wallets gained {share * 100:.2f}% of the supply in the last {trace['window_hours']}h")
    if trace["hubs"] and any(r.get("origin_kind", "unknown wallet") == "unknown wallet" for r in trace["routes"]):
        pts += 5
        reasons.append("A wallet that collected coins from several sources is passing them through other wallets to exchanges")
    return pts, reasons


# --------------------------------------------------------------- entry point

def fetch_block_times(blocks, workers=8):
    def one(b):
        r = rpc("eth_getBlockByNumber", [hex(b), False])
        try:
            return b, int(r["timestamp"], 16)
        except (TypeError, KeyError, ValueError):
            return b, None
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(ex.map(one, sorted(blocks)))


def attach_times(node, times):
    """Replace estimated times with real block times wherever the node has them."""
    if isinstance(node, dict):
        if "block" in node and "tx" in node and times.get(node["block"]):
            ts = times[node["block"]]
            node["timestamp"], node["time_utc"], node["time_source"] = ts, iso(ts), "block"
        for v in node.values():
            attach_times(v, times)
    elif isinstance(node, list):
        for v in node:
            attach_times(v, times)


def _blocks_in(node, acc):
    if isinstance(node, dict):
        if "block" in node and "tx" in node and isinstance(node["block"], int):
            acc.add(node["block"])
        for v in node.values():
            _blocks_in(v, acc)
    elif isinstance(node, list):
        for v in node:
            _blocks_in(v, acc)
    return acc


def trace(token, hours=14, labels=None, max_seconds=100):
    """Full trace of one BNB Chain token. Never raises; returns {'error': ...} when nodes fail."""
    del FAILURES[:]
    token = token.lower()
    labels = labels if labels is not None else load_labels()
    t_start = time.time()
    data = fetch_transfers(token, hours, max_seconds)
    if data is None:
        return {"error": "Could not reach a BNB Chain node.", "failed_lookups": list(FAILURES)}
    dec = to_int(call(token, SEL["decimals"]))
    dec = 18 if dec is None else dec
    supply = (to_int(call(token, SEL["totalSupply"])) or 0) / 10 ** dec
    tr = parse_logs(data["logs"], dec)
    addrs = pick_addresses(tr, labels)
    block = hex(data["latest"])
    with ThreadPoolExecutor(max_workers=8) as ex:
        infos = list(ex.map(lambda a: addr_info(a, token, dec, block), addrs))
        info = dict(zip(addrs, infos))
        more = route_addresses(tr, labels, addrs)
        info.update(zip(more, ex.map(lambda a: addr_info(a, token, dec, block), more)))
    for a, i in info.items():
        for what in i.get("failed", []):
            _fail(f"{what} for {short(a)}", _last_error["reason"] or "no answer")
    out = analyze(tr, info, labels, supply, hours=hours, latest=data["latest"], spb=data["spb"])
    times = fetch_block_times(_blocks_in(out["routes"] + out["direct_deposits"] + out["unattributed"] + out["biggest_transfers"], set()))
    attach_times(out, times)

    first_blk = data["first"]
    gap_blocks = sum(b - a + 1 for a, b in data["gaps"])
    total_blocks = data["latest"] - first_blk + 1
    t_first = to_int((rpc("eth_getBlockByNumber", [hex(first_blk), False]) or {}).get("timestamp"))
    t_last = to_int((rpc("eth_getBlockByNumber", [hex(data["latest"]), False]) or {}).get("timestamp"))
    out["token"] = token
    out["complete"] = data["complete"]
    out["coverage"] = {
        "requested_hours": hours,
        "first_block": first_blk, "last_block": data["latest"],
        "from_utc": iso(t_first) if t_first else None, "to_utc": iso(t_last) if t_last else None,
        "blocks_loaded_percent": round(100 * (total_blocks - gap_blocks) / total_blocks, 1) if total_blocks else None,
        "gaps": data["gaps"],
        "wallets_looked_up": len(info),
        "wallets_looked_up_list": sorted(info),
        "transfers_seen": len(tr),
        "seconds": round(time.time() - t_start, 1),
    }
    out["failed_lookups"] = list(FAILURES)
    if not data["complete"]:
        out["blind_spots"] = ["Some of the time window could not be loaded from the free nodes."] + out["blind_spots"]
    return out


def print_route(r, indent="   "):
    lab = r["exchange_label"]
    print(f"{indent}{disp(r['from'])} -> " + "".join(f"{disp(v)} -> " for v in r["via"]) +
          f"{short(r['to'])}  {fmt(r['amount'])} tokens")
    print(f"{indent}  route confidence: {r['route_confidence']}   exchange label: {lab['name']} ({lab['confidence']})")
    for l in r["legs"]:
        print(f"{indent}  {l.get('time_utc', '?')}  {fmt(l['amount'])}  {short(l['from'])} -> {short(l['to'])}  {l['url']}")


def print_trace(t):
    if t.get("error"):
        print(t["error"])
        return
    print(f"BNB Chain flow trace  |  last {t['window_hours']}h  |  {t['transfers']:,} transfers, {fmt(t['moved'])} tokens moved")
    for line in t["findings"] or ["Nothing unusual found."]:
        print(f" - {line}")
    for e in t["exchanges"]:
        print(f"   exchange wallet: {e['label']} ({e['confidence']}) received {fmt(e['received'])}, sent {fmt(e['sent'])}, "
              f"balance {fmt(e['balance'] or 0)}  {e['address']}")
    for h in t["hubs"]:
        print(f"   hub wallet: {h['address']} holds {fmt(h['balance'])}")
    if t["routes"]:
        print("Routes (evidence):")
        for r in t["routes"][:6]:
            print_route(r)
    if t["unattributed"]:
        print("Not tied to one source:")
        for u in t["unattributed"][:6]:
            print(f"   {fmt(u['amount'])} from {short(u['wallet'])} to {u['exchange_label']['name']} ({u['exchange_label']['confidence']} label): {u['reason']}")
            print(f"     deposit: {u['url']}")
            for c in u["candidates"][:4]:
                print(f"     could have come from: {disp(c['sender'])}  {c.get('url') or ''}")
    cov = t.get("coverage")
    if cov:
        print(f"Coverage: {cov['from_utc']} to {cov['to_utc']} ({cov['requested_hours']}h asked), "
              f"{cov['blocks_loaded_percent']}% of blocks loaded, {cov['wallets_looked_up']} wallets looked up.")
    for f in t.get("failed_lookups") or []:
        print(f"   lookup failed: {f['what']} ({f['reason']})")
    print("What this cannot see:")
    for b in t["blind_spots"]:
        print(f"   - {b}")
    print("Research only, not financial advice.")


def main():
    ap = argparse.ArgumentParser(description="PumpGuard BNB Chain flow trace")
    ap.add_argument("token", help="token contract address on BNB Chain (0x...)")
    ap.add_argument("--hours", type=float, default=14)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--label", action="append", default=[], metavar="ADDRESS=NAME",
                    help="add an exchange wallet label for this run (marked 'likely')")
    a = ap.parse_args()
    extra = {}
    for item in a.label:
        addr, _, nm = item.partition("=")
        extra[addr.lower()] = {"label": nm or "exchange", "confidence": "likely", "source": "command line"}
    t = trace(a.token, a.hours, labels=load_labels(extra))
    print(json.dumps(t, indent=2)) if a.json else print_trace(t)


if __name__ == "__main__":
    main()
