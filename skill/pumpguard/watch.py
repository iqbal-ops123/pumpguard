"""
PumpGuard watchlist: get told when a big holder moves.

You pick a BNB Chain token and the wallets to watch (or let PumpGuard pick the
biggest unlabeled holders). Each time you run `check`, it looks at what those
wallets sent since the last check and prints ONE summary:

  - how many tokens they sent, and what share of their holdings that was
  - where they went (a labeled exchange wallet, a DEX pool, or an unknown wallet)

It exits with code 2 when something needs attention, so a scheduler can notify
you once. State is saved in ~/.pumpguard/watch.json.

Sending coins to an exchange is not a sale. It is what usually comes before one.

Standard library only. Usage:
  python3 watch.py auto EVAA                       # watch the biggest unlabeled BNB Chain holders
  python3 watch.py add 0xTOKEN --name EVAA --wallet 0xWALLET:4% wallet
  python3 watch.py list
  python3 watch.py check [--json] [--min-pct 1] [--min-drop 5]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bscflows as bf  # noqa: E402

DEFAULT_FILE = Path.home() / ".pumpguard" / "watch.json"
MAX_GAP_BLOCKS = 400000   # about 2 days; older gaps are skipped with a note


def load(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"version": 1, "tokens": {}}


def save(path, state):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2))


def token_meta(token):
    dec = bf.to_int(bf.call(token, bf.SEL["decimals"]))
    dec = 18 if dec is None else dec
    supply = (bf.to_int(bf.call(token, bf.SEL["totalSupply"])) or 0) / 10 ** dec
    return dec, supply


def balance(token, wallet, dec):
    v = bf.to_int(bf.call(token, bf.SEL["balanceOf"] + bf.pad(wallet)[2:]))
    return v / 10 ** dec if v is not None else None


def add_wallets(state, token, name, wallets):
    """wallets: list of (address, label). Records current balances as the baseline."""
    token = token.lower()
    latest = bf.to_int(bf.rpc("eth_blockNumber", []))
    if latest is None:
        sys.exit("Could not reach a BNB Chain node.")
    t = state["tokens"].setdefault(token, {"name": name or token[:8], "decimals": None, "supply": None,
                                           "last_block": latest, "wallets": {}})
    if t["decimals"] is None:
        t["decimals"], t["supply"] = token_meta(token)
    if name:
        t["name"] = name
    for addr, label in wallets:
        addr = addr.lower()
        t["wallets"][addr] = {"label": label or "", "balance": balance(token, addr, t["decimals"])}
    return t


def cmd_add(a):
    state = load(a.file)
    wallets = []
    for w in a.wallet:
        addr, _, label = w.partition(":")
        wallets.append((addr.strip(), label.strip()))
    t = add_wallets(state, a.token, a.name, wallets)
    save(a.file, state)
    print(f"Watching {len(t['wallets'])} wallet(s) for {t['name']}.")


def cmd_auto(a):
    import holders
    rep = holders.check(a.symbol)
    chain = next((c for c in rep.get("chains", []) if c["chain"] == "BNB Chain"), None)
    if not chain:
        sys.exit("No BNB Chain holders found for this coin. " + " ".join(rep.get("notes", [])))
    picks = [h for h in chain["top_holders"] if h["address"] and not holders._not_insider(h["label"])][: a.top]
    if not picks:
        sys.exit("No unlabeled holders to watch.")
    state = load(a.file)
    wallets = [(h["address"], f"top holder {h['percent'] * 100:.1f}%" if h["percent"] else "top holder") for h in picks]
    t = add_wallets(state, chain["address"], a.symbol.upper(), wallets)
    save(a.file, state)
    print(f"Watching {len(picks)} holders of {t['name']} on BNB Chain:")
    for addr, label in wallets:
        print(f"  {addr}  {label}")


def cmd_list(a):
    state = load(a.file)
    if not state["tokens"]:
        print("Nothing is being watched yet.")
    for token, t in state["tokens"].items():
        print(f"{t['name']}  {token}")
        for w, v in t["wallets"].items():
            print(f"   {w}  {v['label']}  holds {bf.fmt(v['balance'] or 0)}")


def classify(dest, labels, token, dec, cache):
    if dest in labels:
        return f"{labels[dest]['label']} exchange wallet ({labels[dest]['confidence']} label)", "exchange"
    if dest not in cache:
        cache[dest] = bf.addr_info(dest, token, dec)
    k = cache[dest]["kind"]
    return {"pool": "a DEX pool", "contract": "a contract", "wallet": "an unlabeled wallet"}[k], k


def check_token(token, t, labels, min_pct, min_drop):
    """Returns (alerts, notes). Updates t in place."""
    alerts, notes = [], []
    latest = bf.to_int(bf.rpc("eth_blockNumber", []))
    if latest is None:
        return alerts, ["Could not reach a BNB Chain node."]
    dec = t["decimals"]
    first = t["last_block"] + 1
    if latest - first > MAX_GAP_BLOCKS:
        first = latest - MAX_GAP_BLOCKS
        notes.append(f"{t['name']}: the last check was long ago, so only the last ~2 days were looked at.")
    wallets = list(t["wallets"])
    spb = bf.seconds_per_block(latest)
    logs, complete = bf.get_logs({"address": token, "topics": [bf.TRANSFER, [bf.pad(w) for w in wallets]]}, first, latest, 60)
    if not complete:
        notes.append(f"{t['name']}: some blocks could not be loaded, so a move may be missing.")
    sent = {w: [] for w in wallets}
    for l in logs:
        if len(l.get("topics", [])) < 3:
            continue
        w = "0x" + l["topics"][1][-40:]
        if w in sent:
            sent[w].append(("0x" + l["topics"][2][-40:], int(l["data"], 16) / 10 ** dec, int(l["blockNumber"], 16)))
    cache = {}
    for w in wallets:
        old = t["wallets"][w]["balance"]
        new = balance(token, w, dec)
        total = sum(v for _d, v, _b in sent[w])
        drop = (old - new) / old * 100 if old and new is not None else 0
        pct_sent = total / old * 100 if old else 0
        if total and (pct_sent >= min_pct or drop >= min_drop):
            where = {}
            for d, v, blk in sent[w]:
                desc, kind = classify(d, labels, token, dec, cache)
                where.setdefault(desc, [0.0, kind])[0] += v
            lead = max(where.items(), key=lambda x: x[1][0])
            alerts.append({
                "token": t["name"], "wallet": w, "label": t["wallets"][w]["label"],
                "sent": total, "share_of_holdings_pct": pct_sent, "balance_before": old, "balance_now": new,
                "to_exchange": any(k == "exchange" for _v, k in where.values()),
                "destinations": [{"where": d, "amount": v} for d, (v, _k) in sorted(where.items(), key=lambda x: -x[1][0])],
                "latest_move_hours_ago": round((latest - max(b for _d, _v, b in sent[w])) * spb / 3600, 1),
                "main_destination": lead[0],
            })
        t["wallets"][w]["balance"] = new if new is not None else old
    t["last_block"] = latest
    return alerts, notes


def cmd_check(a):
    state = load(a.file)
    if not state["tokens"]:
        sys.exit("Nothing is being watched yet. Run `watch.py auto COIN` or `watch.py add ...` first.")
    labels = bf.load_labels()
    alerts, notes = [], []
    for token, t in state["tokens"].items():
        al, nt = check_token(token, t, labels, a.min_pct, a.min_drop)
        alerts += al
        notes += nt
    save(a.file, state)
    if a.json:
        print(json.dumps({"alerts": alerts, "notes": notes}, indent=2))
    else:
        if not alerts:
            print("No watched wallet moved enough to report since the last check.")
        for x in alerts:
            who = f"{x['label']} {bf.short(x['wallet'])}".strip()
            print(f"ALERT {x['token']}: {who} sent {bf.fmt(x['sent'])} tokens ({x['share_of_holdings_pct']:.1f}% of its holdings), "
                  f"mostly to {x['main_destination']}. Balance {bf.fmt(x['balance_before'] or 0)} -> {bf.fmt(x['balance_now'] or 0)}. "
                  f"Latest move about {x['latest_move_hours_ago']}h ago." + (" Sent to an exchange." if x["to_exchange"] else ""))
        for n in notes:
            print(f"Note: {n}")
        if alerts:
            print("A move to an exchange is not a sale, but it often comes before one. Research only, not financial advice.")
    sys.exit(2 if alerts else 0)


def main():
    ap = argparse.ArgumentParser(description="PumpGuard watchlist")
    ap.add_argument("--file", default=str(DEFAULT_FILE))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("token")
    p.add_argument("--name", default="")
    p.add_argument("--wallet", action="append", default=[], required=True, help="ADDRESS or ADDRESS:label")
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser("auto")
    p.add_argument("symbol")
    p.add_argument("--top", type=int, default=8)
    p.set_defaults(fn=cmd_auto)
    p = sub.add_parser("list")
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("check")
    p.add_argument("--json", action="store_true")
    p.add_argument("--min-pct", type=float, default=1.0, help="alert when a wallet sent at least this %% of its holdings")
    p.add_argument("--min-drop", type=float, default=5.0, help="or when its balance fell by at least this %%")
    p.set_defaults(fn=cmd_check)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
