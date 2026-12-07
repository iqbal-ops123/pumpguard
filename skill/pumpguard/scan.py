"""
PumpGuard live scanner (version 0.1).

Looks at Binance USDT perpetual futures right now and scores how "fragile"
each market looks: how easy it would be for a few big players to squeeze
the price up and then dump it.

Usage:
  python scan.py                 # top 10 most fragile coins right now
  python scan.py --top 20        # top 20
  python scan.py RAVE MYX        # check specific coins
  python scan.py --json RAVE     # machine-readable output
  python scan.py --no-holders X  # skip the (slower) holder check

When you name coins, PumpGuard also checks who holds them on the blockchain and
whether the biggest wallets have been sending coins to exchanges.

No installs needed: uses only Python's standard library (Python 3.8+).

Research tool, not financial advice. A high score means the market looks
fragile based on public data. It is not proof that anyone did anything wrong.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import holders  # noqa: E402  (holder check lives next to this file)
import flows  # noqa: E402  (wallet movement check)
import history  # noqa: E402  (how earlier spikes ended)
import verdict  # noqa: E402  (plain risk rating and story)

FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
TIMEOUT = 15
PAUSE = 0.25
CANDIDATES = 60  # how many coins get a deep check in market-wide mode

USER_AGENT = "pumpguard-scanner/0.1 (+https://github.com/iqbal-ops123/pumpguard)"


def get(base, path, params=None):
    """GET a public Binance endpoint using only the Python standard library."""
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (451, 403):
                sys.exit(
                    f"Binance refused the request ({e.code}). Binance blocks some countries and "
                    "cloud servers. Run PumpGuard on a computer in a location Binance allows."
                )
            if e.code in (418, 429):
                time.sleep(int(e.headers.get("Retry-After", 30)))
                continue
            return None
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(2 * (attempt + 1))
    return None


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def pct(x, digits=1):
    return "n/a" if x is None else f"{x * 100:.{digits}f}%"


def load_market():
    info = get(FAPI, "/fapi/v1/exchangeInfo") or {}
    perps = {
        s["symbol"]: s
        for s in info.get("symbols", [])
        if s.get("contractType") == "PERPETUAL"
        and s.get("quoteAsset") == "USDT"
        and s.get("status") == "TRADING"
    }
    premium = {p["symbol"]: p for p in (get(FAPI, "/fapi/v1/premiumIndex") or [])}
    fut = {t["symbol"]: t for t in (get(FAPI, "/fapi/v1/ticker/24hr") or [])}
    spot = {t["symbol"]: t for t in (get(SPOT, "/api/v3/ticker/24hr") or [])}
    finfo = {x["symbol"]: x for x in (get(FAPI, "/fapi/v1/fundingInfo") or [])}
    return perps, premium, fut, spot, finfo


def basic_row(sym, perps, premium, fut, spot, finfo):
    p, ft, st = premium.get(sym, {}), fut.get(sym, {}), spot.get(sym, {})
    interval = f(finfo.get(sym, {}).get("fundingIntervalHours")) or 8.0
    funding = f(p.get("lastFundingRate"))
    fut_vol = f(ft.get("quoteVolume"))
    spot_vol = f(st.get("quoteVolume"))
    return {
        "symbol": sym,
        "base": perps[sym].get("baseAsset", sym),
        "price": f(p.get("markPrice")) or f(ft.get("lastPrice")),
        "change_24h": (f(ft.get("priceChangePercent")) or 0) / 100,
        "futures_volume_24h": fut_vol,
        "spot_volume_24h": spot_vol,
        "futures_to_spot": (fut_vol / spot_vol) if fut_vol and spot_vol else None,
        "funding_rate": funding,
        "funding_interval_hours": interval,
        # Funding scaled to an 8-hour period so coins can be compared fairly.
        "funding_8h": funding * (8 / interval) if funding is not None else None,
    }


def deep_check(row):
    """Adds open interest, market cap and long/short data (several API calls)."""
    sym = row["symbol"]
    oi_hist = get(FAPI, "/futures/data/openInterestHist", {"symbol": sym, "period": "1h", "limit": 25}) or []
    time.sleep(PAUSE)
    top = get(FAPI, "/futures/data/topLongShortPositionRatio", {"symbol": sym, "period": "1h", "limit": 1}) or []
    time.sleep(PAUSE)
    glob = get(FAPI, "/futures/data/globalLongShortAccountRatio", {"symbol": sym, "period": "1h", "limit": 1}) or []
    time.sleep(PAUSE)

    if oi_hist:
        now, first = oi_hist[-1], oi_hist[0]
        oi_usd = f(now.get("sumOpenInterestValue"))
        supply = f(now.get("CMCCirculatingSupply"))
        oi_now, oi_then = f(now.get("sumOpenInterest")), f(first.get("sumOpenInterest"))
        row["open_interest_usd"] = oi_usd
        row["market_cap_usd"] = row["price"] * supply if row["price"] and supply else None
        row["oi_to_market_cap"] = oi_usd / row["market_cap_usd"] if oi_usd and row["market_cap_usd"] else None
        row["oi_change_24h"] = (oi_now / oi_then - 1) if oi_now and oi_then else None
    row["top_trader_long_short"] = f(top[-1].get("longShortRatio")) if top else None
    row["all_account_long_short"] = f(glob[-1].get("longShortRatio")) if glob else None
    return row


def score(row):
    """Simple, transparent rules. Thresholds are starting guesses, to be tuned by backtests."""
    pts, reasons = 0, []

    oim = row.get("oi_to_market_cap")
    if oim is not None:
        if oim >= 0.6:
            pts += 25; reasons.append(f"Open interest is {pct(oim, 0)} of market cap (extreme; top-100 coins are usually under 20%)")
        elif oim >= 0.4:
            pts += 18; reasons.append(f"Open interest is {pct(oim, 0)} of market cap (very high)")
        elif oim >= 0.2:
            pts += 10; reasons.append(f"Open interest is {pct(oim, 0)} of market cap (high)")

    fs = row.get("futures_to_spot")
    if fs is None and row.get("futures_volume_24h"):
        pts += 4; reasons.append("No spot market on Binance to compare with, so futures may be driving the price")
    elif fs is not None:
        if fs >= 25:
            pts += 20; reasons.append(f"Futures volume is {fs:.0f}x spot volume (extreme)")
        elif fs >= 10:
            pts += 14; reasons.append(f"Futures volume is {fs:.0f}x spot volume (high)")

    fr = row.get("funding_8h")
    if fr is not None:
        if fr <= -0.001:
            pts += 15; reasons.append(f"Funding {pct(fr, 3)} per 8h: shorts are crowded, which is fuel for a squeeze")
        elif fr <= -0.0003:
            pts += 8; reasons.append(f"Funding {pct(fr, 3)} per 8h: shorts are paying longs")
        elif fr >= 0.001:
            pts += 10; reasons.append(f"Funding {pct(fr, 3)} per 8h: longs are crowded")
    if row.get("funding_interval_hours", 8) <= 1:
        pts += 4; reasons.append(f"Funding is charged every {row['funding_interval_hours']:.0f}h (exchanges do this when a market is under stress)")

    ch = row.get("change_24h") or 0
    if ch >= 1.0:
        pts += 15; reasons.append(f"Price up {pct(ch, 0)} in 24h")
    elif ch >= 0.5:
        pts += 10; reasons.append(f"Price up {pct(ch, 0)} in 24h")
    elif ch >= 0.25:
        pts += 5; reasons.append(f"Price up {pct(ch, 0)} in 24h")
    elif ch <= -0.4:
        pts += 5; reasons.append(f"Price down {pct(-ch, 0)} in 24h")

    oic = row.get("oi_change_24h")
    if oic is not None:
        if oic >= 1.0:
            pts += 10; reasons.append(f"Open interest up {pct(oic, 0)} in 24h (leverage piling in)")
        elif oic >= 0.5:
            pts += 6; reasons.append(f"Open interest up {pct(oic, 0)} in 24h")

    top, allr = row.get("top_trader_long_short"), row.get("all_account_long_short")
    if top and allr:
        if top < 1 and allr > 1.5:
            pts += 8; reasons.append(f"Big accounts lean short ({top:.2f}) while most accounts lean long ({allr:.2f})")
        elif top > 1.5 and allr < 1:
            pts += 8; reasons.append(f"Big accounts lean long ({top:.2f}) while most accounts lean short ({allr:.2f})")

    row["score"] = min(pts, 100)
    row["reasons"] = reasons
    row["stage"] = stage(row)
    return row


def stage(row):
    ch = row.get("change_24h") or 0
    fr = row.get("funding_8h") or 0
    oic = row.get("oi_change_24h")
    if ch <= -0.4:
        return "Post-dump"
    if ch >= 0.25 and fr < 0:
        return "Squeeze in progress (shorting now is risky)"
    if ch >= 0.25 and oic is not None and oic < -0.1:
        return "Possible distribution (leverage leaving after a pump)"
    if ch >= 0.25:
        return "Pumping"
    if row["score"] >= 40 and fr < 0:
        return "Squeeze setup (crowded shorts, fragile market)"
    if row["score"] >= 40:
        return "Fragile"
    if row["score"] >= 25:
        return "Watch"
    return "Quiet"


def resolve(names, perps):
    out = []
    for n in names:
        n = n.upper()
        for cand in (n, n + "USDT", "1000" + n + "USDT"):
            if cand in perps:
                out.append(cand)
                break
        else:
            print(f"Not found on Binance futures: {n}", file=sys.stderr)
    return out


def add_holders(row, trace=True):
    """Adds the blockchain holder check to a scored row."""
    symbol, price = row["base"], row.get("price")
    # Binance lists some cheap coins per 1,000 units, e.g. 1000PEPE. Use the real ticker and unit price.
    digits = len(symbol) - len(symbol.lstrip("0123456789"))
    if digits >= 4 and symbol[:digits].strip("0") == "1":
        symbol, price = symbol[digits:], (price / int(symbol[:digits]) if price else None)
    rep = flows.enrich(holders.check(symbol, price), bsc_trace=trace)
    pts, reasons = holders.score_holders(rep)
    fpts, freasons = flows.score_flows(rep)
    pts, reasons = pts + fpts, reasons + freasons
    row["holders"] = rep
    row["score"] = min(row["score"] + pts, 100)
    row["reasons"] += reasons
    row["stage"] = stage(row)
    return row


def add_history(row):
    """Adds how this coin's earlier run-ups ended (context only, no score points)."""
    row["history"] = history.check(row["symbol"])
    return row


def split_ticker(name):
    """'1000PEPEUSDT' or 'pepe' -> ('PEPE', unit multiplier 1000 or 1)."""
    n = name.upper()
    if n.endswith("USDT"):
        n = n[:-4]
    digits = len(n) - len(n.lstrip("0123456789"))
    if digits >= 4 and n[:digits].strip("0") == "1":
        return n[digits:], int(n[:digits])
    return n, 1


def light_price(name):
    """One small Binance call for the mark price. Returns None if Binance cannot be reached."""
    sym = name.upper() if name.upper().endswith("USDT") else name.upper() + "USDT"
    try:
        for cand in (sym, "1000" + sym):
            d = get(FAPI, "/fapi/v1/premiumIndex", {"symbol": cand})
            if d and d.get("markPrice"):
                return float(d["markPrice"]), cand
    except SystemExit:
        return None, None
    return None, None


def wallets_only(name, hours, trace=True):
    """Who is sending coins right now? No futures data, no score. Reports exactly what was checked."""
    t0 = time.time()
    del holders.FAILURES[:]
    base, unit = split_ticker(name)
    price, fsym = light_price(name)
    if price and fsym and unit == 1 and fsym.startswith("1000"):
        base, unit = split_ticker(fsym)
    unit_price = price / unit if price else None
    rep = flows.enrich(holders.check(base, unit_price), bsc_trace=trace, hours=hours, bsc_seconds=70)
    failures = list(holders.FAILURES)
    chains = []
    sending = []
    for c in rep.get("chains", []):
        tr = c.get("bsc_trace") or {}
        for fl in tr.get("failed_lookups") or []:
            failures.append(fl)
        entry = {
            "chain": c["chain"], "is_main_chain": c.get("is_main_chain"),
            "holders_listed": len(c.get("top_holders") or []),
            "lookback_hours_requested": c.get("lookback_hours_requested", hours),
        }
        if "wallet_checks" in c:
            entry.update({
                "wallets_with_history_loaded": c["wallets_followed"], "wallets_skipped": c["wallets_skipped"],
                "wallets_failed": c["wallets_failed"], "lookback_hours_reached_min": c["lookback_hours_reached_min"],
                "wallets_checked": c["wallet_checks"], "exchange_moves": c.get("exchange_moves", []),
                "coverage": flows.coverage_lines(c),
            })
            for m in c.get("exchange_moves", []):
                sending.append({"chain": c["chain"], "wallet": m["wallet"], "sent_to_exchanges": m["to_exchanges_7d"],
                                "share_of_coins": m["to_exchanges_7d_share"], "to": m["destinations"]})
        if tr:
            if tr.get("error"):
                entry["trace_error"] = tr["error"]
            else:
                entry["coverage"] = tr.get("coverage")
                entry["wallet_activity"] = tr.get("wallet_activity")
                entry["routes"] = tr.get("routes")
                entry["unattributed"] = tr.get("unattributed")
                entry["findings"] = tr.get("findings")
                for w in tr.get("wallet_activity") or []:
                    sending.append({"chain": c["chain"], "wallet": w.get("wallet") or w.get("address"),
                                    "last_sent_hours_ago": w.get("last_sent_hours_ago"),
                                    "sent_to_exchanges": w.get("sent_to_exchanges"), "to": w.get("top_destinations")})
        chains.append(entry)
    return {
        "mode": "wallets-only", "coin": base, "requested_hours": hours,
        "price_used": unit_price, "price_note": None if unit_price else "Binance price not used (could not reach Binance or coin not listed); coin matched by ticker only.",
        "chains": chains, "who_is_sending": sending, "failed_lookups": failures,
        "notes": rep.get("notes", []), "seconds": round(time.time() - t0, 1),
        "disclaimer": "Research only, not financial advice. No futures data or score in this mode.",
    }


def print_wallets_only(r):
    print(f"PumpGuard wallets-only | {r['coin']} | last {r['requested_hours']}h | research only, not financial advice\n")
    for c in r["chains"]:
        print(f"{c['chain']}{' (main chain)' if c.get('is_main_chain') else ''}")
        for line in c.get("coverage") or []:
            if isinstance(line, str):
                print(f"  {line}")
        if isinstance(c.get("coverage"), dict):
            cv = c["coverage"]
            print(f"  Transfers loaded: {cv.get('transfers_seen')}, {cv.get('from_utc')} to {cv.get('to_utc')}, "
                  f"{cv.get('wallets_looked_up')} wallets looked up")
        for w in c.get("wallets_checked") or []:
            print(f"  {str(w['address'])[:12]}... {w['status']}")
        for line in c.get("findings") or []:
            print(f"  - {line}")
        if c.get("trace_error"):
            print(f"  Trace: {c['trace_error']}")
    print("\nSending now:" if r["who_is_sending"] else "\nNo wallet was seen sending coins to exchanges in the window.")
    for s in r["who_is_sending"]:
        print(f"  {s['chain']}: {str(s['wallet'])[:14]}... {s}")
    if r["failed_lookups"]:
        print(f"\nFailed lookups ({len(r['failed_lookups'])}):")
        for fl in r["failed_lookups"]:
            print(f"  - {fl}")
    for n in r["notes"]:
        print(f"Note: {n}")


LOG_FIELDS = ("symbol", "live", "base", "price", "change_24h", "futures_volume_24h", "futures_to_spot", "funding_8h",
              "funding_interval_hours", "oi_to_market_cap", "oi_change_24h", "top_trader_long_short",
              "all_account_long_short", "score", "stage", "reasons")


def log_rows(path, rows):
    """Append one JSON line per coin: the inputs known at scan time, the score, and wallet activity.
    Collect these over weeks and the wallet-flow part of the score can be backtested later."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(os.path.expanduser(path), "a") as fh:
        for r in rows:
            rec = {"scanned_at": now, **{k: r.get(k) for k in LOG_FIELDS}}
            chains = []
            for c in (r.get("holders") or {}).get("chains", []):
                tr = c.get("bsc_trace") or {}
                chains.append({
                    "chain": c["chain"], "top10_percent": c.get("top10_percent"),
                    "wallets_with_history": c.get("wallets_followed"),
                    "exchange_moves": c.get("exchange_moves"),
                    "bsc_findings": tr.get("findings"), "bsc_routes": len(tr.get("routes") or []),
                    "bsc_unattributed": len(tr.get("unattributed") or []),
                    "bsc_window_hours": tr.get("window_hours"),
                })
            if chains:
                rec["chains"] = chains
            fh.write(json.dumps(rec, default=str) + "\n")


DEFAULT_LOG = "~/.pumpguard/scans.jsonl"


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def live_price(symbol):
    """Fresh prices straight from Binance, so a report never leans on a price from minutes ago."""
    try:
        p = get(FAPI, "/fapi/v1/premiumIndex", {"symbol": symbol}) or {}
        t = get(FAPI, "/fapi/v1/ticker/price", {"symbol": symbol}) or {}
    except SystemExit:
        return None
    last, mark = f(t.get("price")), f(p.get("markPrice"))
    if last is None and mark is None:
        return None
    return {"fetched_at": _now_iso(), "last_price": last, "mark_price": mark, "index_price": f(p.get("indexPrice")),
            "funding_rate": f(p.get("lastFundingRate"))}


def add_live(row):
    """Attach the live price and how far it has moved since the scan read its price."""
    lv = live_price(row["symbol"])
    if lv:
        ref = lv["mark_price"] or lv["last_price"]
        lv["scan_price"] = row.get("price")
        lv["moved_since_scan_percent"] = (ref / row["price"] - 1) * 100 if row.get("price") and ref else None
    row["live"] = lv
    return row


# ---------------- since the last scan ----------------

DIFF_FIELDS = ("price", "change_24h", "funding_8h", "oi_to_market_cap", "oi_change_24h",
               "top_trader_long_short", "all_account_long_short", "score", "stage")


def last_logged(path, symbol):
    """The most recent logged scan of this coin, or None."""
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return None
    last = None
    with open(path) as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("symbol") == symbol and rec.get("scanned_at"):
                last = rec
    return last


def _findings(chains):
    out = []
    for c in chains or []:
        out += c.get("bsc_findings") or []
    return out


def diff_scan(prev, row, now=None):
    """What changed since the previous logged scan. prev is a log record, row is the new scored row."""
    if not prev:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        then = datetime.fromisoformat(prev["scanned_at"])
        minutes = round((now - then).total_seconds() / 60, 1)
    except (KeyError, ValueError):
        minutes = None
    changes = []
    for k in DIFF_FIELDS:
        a, b = prev.get(k), row.get(k)
        if a is None and b is None:
            continue
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            if a == b:
                continue
            rel = (b / a - 1) * 100 if a else None
            changes.append({"field": k, "before": a, "after": b, "change_percent": rel})
        elif a != b:
            changes.append({"field": k, "before": a, "after": b})
    new_chains = [{"bsc_findings": (c.get("bsc_trace") or {}).get("findings") or []}
                  for c in (row.get("holders") or {}).get("chains", [])]
    old_f, new_f = _findings(prev.get("chains")), _findings(new_chains)
    return {
        "previous_scan_at": prev.get("scanned_at"), "minutes_ago": minutes, "changes": changes,
        "new_or_changed_findings": [x for x in new_f if x not in old_f],
        "no_longer_listed": [x for x in old_f if x not in new_f],
        "new_reasons": [x for x in row.get("reasons", []) if x not in (prev.get("reasons") or [])],
        "dropped_reasons": [x for x in (prev.get("reasons") or []) if x not in row.get("reasons", [])],
    }


def print_diff(d):
    ago = f"{d['minutes_ago']:.0f} min ago" if d.get("minutes_ago") is not None else "earlier"
    print(f"   Since the last scan ({ago}):")
    if not (d["changes"] or d["new_or_changed_findings"] or d["new_reasons"] or d["dropped_reasons"]):
        print("     Nothing changed.")
    for c in d["changes"]:
        if c.get("change_percent") is not None:
            print(f"     {c['field']}: {c['before']:.6g} -> {c['after']:.6g} ({c['change_percent']:+.1f}%)")
        else:
            print(f"     {c['field']}: {c['before']} -> {c['after']}")
    for x in d["new_reasons"]:
        print(f"     New flag: {x}")
    for x in d["dropped_reasons"]:
        print(f"     Flag gone: {x}")
    for x in d["new_or_changed_findings"]:
        print(f"     New or changed on-chain finding: {x}")


# ---------------- volatility ----------------

def candle_stats(k):
    """k = Binance klines [[open_time, open, high, low, close, ...], ...], oldest first."""
    if len(k) < 3:
        return None
    c = [float(x[4]) for x in k]
    hi = [float(x[2]) for x in k]
    lo = [float(x[3]) for x in k]
    ranges = [(h / l - 1) * 100 for h, l in zip(hi, lo) if l > 0]
    rets = [math.log(c[i] / c[i - 1]) for i in range(1, len(c)) if c[i - 1] > 0 and c[i] > 0]
    flips = sum(1 for i in range(1, len(rets)) if rets[i] * rets[i - 1] < 0)
    mean = sum(rets) / len(rets)
    sd = (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5
    iso = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return {
        "from": iso(k[0][0]), "to": iso(k[-1][0]), "candles": len(k),
        "high": max(hi), "low": min(lo), "range_percent": (max(hi) / min(lo) - 1) * 100,
        "first_close": c[0], "last_close": c[-1], "net_change_percent": (c[-1] / c[0] - 1) * 100,
        "avg_candle_range_percent": sum(ranges) / len(ranges), "max_candle_range_percent": max(ranges),
        "up_candles": sum(r > 0 for r in rets), "moves": len(rets),
        "direction_flips": flips, "flip_share": flips / max(len(rets) - 1, 1),
        "stdev_per_candle_percent": sd * 100,
    }


def biggest_moves(k, top=5):
    out = []
    for x in k:
        o, cl = float(x[1]), float(x[4])
        if o > 0:
            out.append({"time": datetime.fromtimestamp(x[0] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                        "open": o, "close": cl, "move_percent": (cl / o - 1) * 100})
    return sorted(out, key=lambda m: -abs(m["move_percent"]))[:top]


def volatility(name):
    """How jumpy is this coin right now? Real candles from Binance, last few hours."""
    sym = name.upper()
    sym = sym if sym.endswith("USDT") else sym + "USDT"
    try:
        def kl(interval, limit):
            return get(FAPI, "/fapi/v1/klines", {"symbol": sym, "interval": interval, "limit": limit}) or []
        m1, m5, h1 = kl("1m", 240), kl("5m", 288), kl("1h", 12)
    except SystemExit as e:
        return {"error": str(e)}
    if not m1:
        return {"error": f"No candles for {sym} (not listed on Binance futures?)"}
    return {
        "symbol": sym, "fetched_at": _now_iso(), "live": live_price(sym),
        "last_60_minutes": candle_stats(m1[-60:]), "last_4_hours_1m": candle_stats(m1),
        "last_12_hours_5m": candle_stats(m5[-144:]), "last_24_hours_5m": candle_stats(m5),
        "biggest_5m_moves_last_4h": biggest_moves(m5[-48:]),
        "hourly": [{"time": datetime.fromtimestamp(x[0] / 1000, timezone.utc).strftime("%H:%M UTC"),
                    "low": float(x[3]), "high": float(x[2]), "close": float(x[4])} for x in h1],
        "note": "Research only, not financial advice.",
    }


def print_volatility(v):
    if v.get("error"):
        print(v["error"])
        return
    lv = v.get("live") or {}
    print(f"PumpGuard volatility | {v['symbol']} | {v['fetched_at']} | live mark {lv.get('mark_price')} last {lv.get('last_price')}\n")
    for key, label in (("last_60_minutes", "Last 60 min (1m candles)"), ("last_4_hours_1m", "Last 4 h (1m)"),
                       ("last_12_hours_5m", "Last 12 h (5m)"), ("last_24_hours_5m", "Last 24 h (5m)")):
        s = v.get(key)
        if s:
            print(f"{label}: range {s['range_percent']:.1f}% ({s['low']:.6g} to {s['high']:.6g}), net {s['net_change_percent']:+.1f}%, "
                  f"avg candle {s['avg_candle_range_percent']:.2f}%, biggest candle {s['max_candle_range_percent']:.1f}%, "
                  f"direction flips {s['flip_share'] * 100:.0f}% of moves")
    print("\nBiggest 5-minute moves, last 4 h:")
    for m in v["biggest_5m_moves_last_4h"]:
        print(f"  {m['time']}: {m['move_percent']:+.1f}% ({m['open']:.6g} -> {m['close']:.6g})")
    print("\nResearch only, not financial advice.")


def print_history(h):
    for line in history.lines(h):
        print(f"   History: {line}")


def print_holders(rep):
    for c in rep.get("chains", []):
        main = " (main chain)" if c.get("is_main_chain") else ""
        print(f"   Holders on {c['chain']}{main}: {c.get('holder_count') or '?'} wallets, "
              f"top 10 hold {c['top10_percent'] * 100:.0f}% of the coins on this chain")
        for h in c["top_holders"][:5]:
            label = h["label"] or ("contract" if h["is_contract"] else "wallet")
            pct = f"{h['percent'] * 100:.1f}%" if h["percent"] is not None else "?"
            print(f"     {pct:>6}  {label}  {str(h['address'])[:12]}...")
        tr = c.get("bsc_trace")
        if tr:
            if tr.get("error"):
                print(f"     Flow trace: {tr['error']}")
            else:
                print(f"     Flow trace, last {tr['window_hours']}h ({tr['transfers']:,} transfers):")
                for line in tr["findings"] or ["Nothing unusual found."]:
                    print(f"       - {line}")
        for line in flows.coverage_lines(c):
            print(f"     {line}")
        if "exchange_moves" in c:
            if not c["exchange_moves"]:
                print(f"     None of the wallets with loaded history sent coins to exchanges in the window.")
            for m in c["exchange_moves"]:
                print(f"     Wallet {str(m['wallet'])[:12]}... sent {(m['to_exchanges_24h_share'] or 0) * 100:.2f}% (24h) and "
                      f"{(m['to_exchanges_7d_share'] or 0) * 100:.2f}% (7 days) of the coins here to: {', '.join(m['destinations'])}")
    for n in rep.get("notes", []):
        print(f"   Note: {n}")


def print_report(rows):
    print("PumpGuard v0.1  |  Binance USDT perpetuals  |  research only, not financial advice\n")
    for i, r in enumerate(rows, 1):
        print(f"{i}. {r['base']}  score {r['score']}/100  [{r['stage']}]")
        print(
            f"   price {r['price']:.6g}  24h {pct(r['change_24h'])}  funding/8h {pct(r.get('funding_8h'), 3)}"
            f"  OI/mcap {pct(r.get('oi_to_market_cap'))}"
            f"  fut/spot {('%.1fx' % r['futures_to_spot']) if r.get('futures_to_spot') else 'no spot'}"
        )
        lv = r.get("live")
        if lv:
            drift = lv.get("moved_since_scan_percent")
            print(f"   LIVE at {lv['fetched_at']}: mark {lv['mark_price']}, last {lv['last_price']}"
                  + (f" ({drift:+.1f}% since the scan read its price)" if drift is not None else ""))
        if r.get("since_last"):
            print_diff(r["since_last"])
        if r.get("verdict"):
            print("\n".join(verdict.lines(r["verdict"])))
        for reason in r["reasons"] or ["Nothing unusual found"]:
            print(f"   - {reason}")
        if r.get("holders"):
            print_holders(r["holders"])
        if r.get("history"):
            print_history(r["history"])
        print()


def main():
    ap = argparse.ArgumentParser(description="PumpGuard live fragility scanner")
    ap.add_argument("coins", nargs="*", help="coins to check, e.g. RAVE MYX (default: scan the market)")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-holders", action="store_true", help="skip the blockchain holder check")
    ap.add_argument("--no-trace", action="store_true", help="skip the BNB Chain transfer trace (faster)")
    ap.add_argument("--no-history", action="store_true", help="skip the spike history")
    ap.add_argument("--wallets-only", action="store_true", help="only report which big wallets are sending coins (no futures data, no score)")
    ap.add_argument("--log", metavar="FILE", help="append each scanned coin (inputs, score, wallet activity) to FILE as JSON lines, for later backtests")
    ap.add_argument("--diff", action="store_true", help="compare with the last logged scan of each coin (uses ~/.pumpguard/scans.jsonl unless --log is given)")
    ap.add_argument("--live", action="store_true", help="volatility check on the last few hours of candles (no scoring)")
    ap.add_argument("--no-log", action="store_true", help="do not save this scan to the history file used by --diff and the backtest")
    ap.add_argument("--no-live-price", action="store_true", help="skip the final live price check")
    ap.add_argument("--hours", type=float, default=None, help="how far back to look (wallets-only default 24)")
    a = ap.parse_args()

    if a.live:
        if not a.coins:
            sys.exit("--live needs a coin, e.g. scan.py --live EVAA")
        outs = [volatility(n) for n in a.coins]
        if a.json:
            print(json.dumps(outs[0] if len(outs) == 1 else outs, indent=2))
        else:
            for v in outs:
                print_volatility(v)
        return

    if a.wallets_only:
        if not a.coins:
            sys.exit("--wallets-only needs a coin, e.g. scan.py --json --wallets-only --hours 24 EVAA")
        out = [wallets_only(n, a.hours or 24.0, trace=not a.no_trace) for n in a.coins]
        if a.log:
            with open(os.path.expanduser(a.log), "a") as fh:
                for r in out:
                    fh.write(json.dumps({"scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **r}, default=str) + "\n")
        if a.json:
            print(json.dumps(out[0] if len(out) == 1 else out, indent=2, default=str))
        else:
            for r in out:
                print_wallets_only(r)
        return

    perps, premium, fut, spot, finfo = load_market()
    if not perps:
        sys.exit("Could not reach Binance. Check the internet connection, or the network may block Binance.")

    if a.coins:
        symbols = resolve(a.coins, perps)
    else:
        # Cheap first pass on every coin, then a deep check on the most suspicious ones.
        quick = [score(basic_row(s, perps, premium, fut, spot, finfo)) for s in perps]
        quick.sort(key=lambda r: r["score"], reverse=True)
        symbols = [r["symbol"] for r in quick[:CANDIDATES]]

    rows = [score(deep_check(basic_row(s, perps, premium, fut, spot, finfo))) for s in symbols]
    if a.coins and not a.no_holders:
        rows = [add_holders(r, trace=not a.no_trace) for r in rows]
    if a.coins and not a.no_history:
        rows = [add_history(r) for r in rows]
    rows.sort(key=lambda r: r["score"], reverse=True)
    if not a.coins:
        rows = rows[: a.top]
    for r in rows:
        r["verdict"] = verdict.build(r)

    log_path = a.log or (DEFAULT_LOG if (a.diff or (a.coins and not a.no_log)) else None)
    if a.coins and not a.no_live_price:
        rows = [add_live(r) for r in rows]
    if a.diff and a.coins:
        for r in rows:
            r["since_last"] = diff_scan(last_logged(log_path, r["symbol"]), r)
    if log_path:
        log_rows(log_path, rows)
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        print_report(rows)


if __name__ == "__main__":
    main()
