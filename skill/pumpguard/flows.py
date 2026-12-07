"""
PumpGuard wallet movements: are the big holders sending coins to exchanges?

Takes the holder report from holders.py and, for the biggest unlabeled wallets:
  1. Works out what kind of wallet each one is (exchange-like, multisig, normal).
  2. Looks at its transfers of this coin over the last 7 days (or --hours).
  3. Flags coins sent to exchanges, since people usually move coins to an
     exchange before selling.

Every wallet gets a line in chain["wallet_checks"] saying exactly what was done with it
(history fetched, skipped and why, failed), and how far back the data really goes.
"Wallets followed" counts only wallets whose transfer history was actually loaded.

Supported (free, no keys): TON via TonAPI, Ethereum via Blockscout, BNB Chain via bscflows.py.
Uses only the Python standard library.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import holders

UA = "pumpguard-flows/0.2 (+https://github.com/iqbal-ops123/pumpguard)"
TIMEOUT = 25
MAX_WALLETS = 5          # how many top unlabeled wallets to load transfer history for
MIN_SHARE = 0.01         # only follow wallets holding at least 1% of the coins on that chain
TON_EVENT_LIMIT = 100    # TonAPI returns at most this many events per request
DAY, WEEK = 86400, 7 * 86400
EXCHANGE_WORDS = ("exchange", "hot wallet", "deposit", "binance", "okx", "bybit", "bitget", "gate",
                  "kucoin", "mexc", "htx", "huobi", "coinbase", "kraken", "robinhood", "crypto.com",
                  "upbit", "bithumb", "bitfinex", "bitstamp", "gemini", "wallet in telegram")

_last_call = {"ton": 0.0}


def _get(url: str, host: str = ""):
    if host == "ton":  # TonAPI free tier: about one request per second
        wait = 1.1 - (time.time() - _last_call["ton"])
        if wait > 0:
            time.sleep(wait)
        _last_call["ton"] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    reason = "no answer"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            reason = f"HTTP {e.code}"
            if e.code == 429:
                reason = "rate limited (HTTP 429)"
                time.sleep(3 * (attempt + 1))
                continue
            holders.note_failure(url, reason)
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            reason = type(e).__name__
            time.sleep(2 * (attempt + 1))
    holders.note_failure(url, reason)
    return None


def _looks_like_exchange(text: str) -> bool:
    text = (text or "").lower()
    return any(w in text for w in EXCHANGE_WORDS)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else None


# ---------------- TON ----------------

_ton_kind_cache: dict = {}


def ton_wallet_kind(address: str):
    """Returns (label, is_exchange_like, ok). ok is False when the lookup failed."""
    if address in _ton_kind_cache:
        return _ton_kind_cache[address]
    d = _get(f"https://tonapi.io/v2/accounts/{address}", "ton")
    if d is None:
        return ("", False, False)
    name = d.get("name") or ""
    interfaces = " ".join(d.get("interfaces") or [])
    if name and _looks_like_exchange(name):
        out = (f"{name} (exchange)", True, True)
    elif "highload" in interfaces:
        out = ("high-volume wallet, usually an exchange or service", True, True)
    elif "multisig" in interfaces:
        out = ("multisig wallet, often a team or treasury", False, True)
    elif name:
        out = (name, False, True)
    else:
        out = ("", False, True)
    _ton_kind_cache[address] = out
    return out


def ton_movements(holder: dict, jetton: str, supply: float, now: float, window: float = WEEK):
    """Returns (senders, sent, coverage). coverage says whether the history loaded and how far back it goes."""
    addr = holder["address"]
    data = _get(f"https://tonapi.io/v2/accounts/{addr}/jettons/{jetton}/history?limit={TON_EVENT_LIMIT}", "ton")
    cov = {"ok": data is not None, "events": 0, "oldest_ts": None, "newest_ts": None, "truncated": False}
    if data is None:
        return set(), [], cov
    events = data.get("events") or []
    stamps = [ev.get("timestamp") or 0 for ev in events]
    cov.update(events=len(events), oldest_ts=min(stamps) if stamps else None,
               newest_ts=max(stamps) if stamps else None, truncated=len(events) >= TON_EVENT_LIMIT)
    decimals = 9
    senders, sent = set(), []
    for ev in events:
        ts = ev.get("timestamp") or 0
        if now - ts > window:
            continue
        for act in ev.get("actions") or []:
            j = act.get("JettonTransfer")
            if not j:
                continue
            dec = int(((j.get("jetton") or {}).get("decimals")) or decimals)
            amount = int(j.get("amount") or 0) / 10**dec
            s = (j.get("sender") or {}).get("address")
            r = j.get("recipient") or {}
            if r.get("address") == addr:
                senders.add(s)
            elif s == addr:
                sent.append({"to": r.get("address"), "to_name": r.get("name") or "", "amount": amount, "ts": ts})
    return senders, sent, cov


# ---------------- Ethereum ----------------

def _bs_tags(a: dict) -> str:
    tags = ((a.get("metadata") or {}).get("tags")) or []
    return ", ".join(t.get("name", "") for t in tags if t.get("name")) or (a.get("name") or "")


def eth_labels(contract: str) -> dict:
    """Blockscout's public labels for the top holders of a token."""
    d = _get(f"https://eth.blockscout.com/api/v2/tokens/{contract}/holders") or {}
    out = {}
    for it in d.get("items") or []:
        a = it.get("address") or {}
        tags = _bs_tags(a)
        if a.get("hash") and tags:
            out[a["hash"].lower()] = tags
    return out


def eth_movements(holder: dict, contract: str, now: float, window: float = WEEK):
    addr = holder["address"].lower()
    d = _get(
        f"https://eth.blockscout.com/api/v2/addresses/{holder['address']}/token-transfers"
        f"?type=ERC-20&token={contract}"
    )
    cov = {"ok": d is not None, "events": 0, "oldest_ts": None, "newest_ts": None, "truncated": False}
    if d is None:
        return set(), [], cov
    senders, sent, stamps = set(), [], []
    cov["truncated"] = bool(d.get("next_page_params"))   # only the first page is read
    for it in d.get("items") or []:
        try:
            ts = datetime.fromisoformat(it["timestamp"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        stamps.append(ts)
        if now - ts > window:
            continue
        total = it.get("total") or {}
        try:
            amount = int(total.get("value")) / 10 ** int(total.get("decimals"))
        except (TypeError, ValueError):
            continue
        f, t = it.get("from") or {}, it.get("to") or {}
        if (t.get("hash") or "").lower() == addr:
            senders.add(f.get("hash"))
        elif (f.get("hash") or "").lower() == addr:
            sent.append({"to": t.get("hash"), "to_name": _bs_tags(t), "amount": amount, "ts": ts})
    cov.update(events=len(stamps), oldest_ts=min(stamps) if stamps else None, newest_ts=max(stamps) if stamps else None)
    return senders, sent, cov


# ---------------- main ----------------

def _lookback_hours(cov, now, window):
    """How far back the loaded history really reaches, in hours (capped at the window asked for)."""
    if cov.get("truncated") and cov.get("oldest_ts"):
        return round(min((now - cov["oldest_ts"]) / 3600, window / 3600), 1)
    return round(window / 3600, 1)


def enrich(report: dict, bsc_trace: bool = True, hours: float | None = None, bsc_seconds: int = 70) -> dict:
    """Adds wallet types and exchange-bound movements to a holders.check() report.

    For BNB Chain it also runs the full transfer trace (bscflows.py) unless bsc_trace is False.
    hours: how far back to look (default: 14h on BNB Chain, 7 days on TON and Ethereum).
    Each chain gets "wallet_checks" (one line per top holder: what was done and why) and the counts
    "wallets_followed" (history actually loaded), "wallets_skipped", "wallets_failed".
    """
    now = time.time()
    window = hours * 3600 if hours else WEEK
    report.setdefault("notes", [])
    for chain in report.get("chains") or []:
        name = chain["chain"]
        if name == "BNB Chain" and bsc_trace:
            try:
                import bscflows
                chain["bsc_trace"] = bscflows.trace(chain["address"], hours=hours or 14, max_seconds=bsc_seconds)
            except Exception as e:  # never let the extra check break the scan
                report["notes"].append(f"The BNB Chain flow trace failed: {type(e).__name__}")
            continue
        if name not in ("TON", "Ethereum"):
            continue
        supply = chain.get("total_supply") or 0
        if name == "Ethereum":
            labels = eth_labels(chain["address"])
            for h in chain["top_holders"]:
                tag = labels.get((h["address"] or "").lower())
                if tag and not h["label"]:
                    h["label"] = tag

        moves, checks = [], []
        fetched = 0
        for h in chain["top_holders"]:
            row = {"address": h["address"], "share": h["percent"], "label": h["label"], "status": "", "history": None}
            checks.append(row)
            if holders._not_insider(h["label"]):
                row["status"] = "skipped: already labeled as an exchange, bridge, pool, burn or lock"
                continue
            if (h["percent"] or 0) < MIN_SHARE:
                row["status"] = f"skipped: holds under {MIN_SHARE * 100:.0f}% of the coins on this chain"
                continue
            if fetched >= MAX_WALLETS:
                row["status"] = f"not looked at: limit of {MAX_WALLETS} wallets per chain reached"
                continue
            if name == "TON":
                kind, exchange_like, ok = ton_wallet_kind(h["address"])
                if not ok:
                    row["status"] = "failed: could not look up what kind of wallet this is"
                    continue
                if kind:
                    h["label"] = kind
                    row["label"] = kind
                if exchange_like:
                    row["status"] = "classified as exchange-like: transfer history NOT loaded"
                    continue
                senders, sent, cov = ton_movements(h, chain["address"], supply, now, window)
            else:
                senders, sent, cov = eth_movements(h, chain["address"], now, window)
            if not cov["ok"]:
                row["status"] = "failed: could not load transfer history"
                continue
            fetched += 1
            row["history"] = {
                "events_loaded": cov["events"], "oldest": _iso(cov["oldest_ts"]), "newest": _iso(cov["newest_ts"]),
                "lookback_hours_reached": _lookback_hours(cov, now, window),
                "may_be_cut_short": cov["truncated"],
            }
            # A wallet that receives from many different wallets behaves like an exchange or service.
            if len(senders) >= 15 and not h["label"]:
                h["label"] = "receives from many wallets, likely an exchange or service"
                row["label"] = h["label"]
                row["status"] = "history loaded: receives from many wallets, so treated as an exchange or service"
                continue
            row["status"] = "history loaded"
            to_exchange_24h = to_exchange_7d = 0.0
            biggest = {}
            for s in sent:
                if name == "TON":
                    label = s["to_name"] if _looks_like_exchange(s["to_name"]) else ""
                    if not label and s["amount"] >= supply * 0.001:
                        kind, ex, ok = ton_wallet_kind(s["to"])
                        label = kind if ex else ""
                else:
                    label = s["to_name"] if _looks_like_exchange(s["to_name"]) else ""
                if not label:
                    continue
                to_exchange_7d += s["amount"]
                if now - s["ts"] <= DAY:
                    to_exchange_24h += s["amount"]
                biggest[label] = biggest.get(label, 0) + s["amount"]
            row["sent_to_exchanges"] = to_exchange_7d
            if to_exchange_7d > 0:
                moves.append({
                    "wallet": h["address"],
                    "wallet_share": h["percent"],
                    "wallet_label": h["label"],
                    "to_exchanges_24h": to_exchange_24h,
                    "to_exchanges_7d": to_exchange_7d,
                    "to_exchanges_24h_share": to_exchange_24h / supply if supply else None,
                    "to_exchanges_7d_share": to_exchange_7d / supply if supply else None,
                    "destinations": sorted(biggest, key=biggest.get, reverse=True)[:3],
                })
        chain["exchange_moves"] = moves
        chain["wallet_checks"] = checks
        chain["wallets_followed"] = fetched
        chain["wallets_listed"] = len(checks)
        chain["wallets_skipped"] = sum(1 for c in checks if c["status"].startswith(("skipped", "classified", "not looked")))
        chain["wallets_failed"] = sum(1 for c in checks if c["status"].startswith("failed"))
        reached = [c["history"]["lookback_hours_reached"] for c in checks if c["history"]]
        chain["lookback_hours_requested"] = round(window / 3600, 1)
        chain["lookback_hours_reached_min"] = min(reached) if reached else None
        holders.summarize(chain)  # recount concentration now that more wallets are labeled
    return report


def coverage_lines(chain: dict) -> list:
    """Plain-English coverage for one chain, so 'wallets followed' is never overstated."""
    out = []
    if "wallet_checks" not in chain:
        return out
    out.append(f"Transfer history was loaded for {chain['wallets_followed']} of the top {chain['wallets_listed']} holders on "
               f"{chain['chain']} ({chain['wallets_skipped']} skipped, {chain['wallets_failed']} failed).")
    if chain.get("lookback_hours_reached_min") is not None and chain["lookback_hours_reached_min"] < chain["lookback_hours_requested"]:
        out.append(f"The history only goes back {chain['lookback_hours_reached_min']}h for at least one wallet "
                   f"({chain['lookback_hours_requested']}h asked), because the free API returns a limited number of events.")
    return out


def score_flows(report: dict):
    pts, reasons = 0, []
    for chain in report.get("chains") or []:
        tr = chain.get("bsc_trace")
        if tr and not tr.get("error"):
            import bscflows
            p, r = bscflows.score_trace(tr)
            pts, reasons = pts + p, reasons + r
        day = sum(m["to_exchanges_24h_share"] or 0 for m in chain.get("exchange_moves") or [])
        week = sum(m["to_exchanges_7d_share"] or 0 for m in chain.get("exchange_moves") or [])
        if day >= 0.01:
            pts += 15
            reasons.append(f"On {chain['chain']}, big wallets sent {day * 100:.1f}% of the coins there to exchanges in the last 24h (often before selling, sometimes bait)")
        elif week >= 0.02:
            pts += 8
            reasons.append(f"On {chain['chain']}, big wallets sent {week * 100:.1f}% of the coins there to exchanges in the last 7 days")
    return pts, reasons
