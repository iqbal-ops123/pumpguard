"""
PumpGuard backtest: does the score beat a plain price rule?

Question asked: on any day, does a high score pick out coins that then fall 30% or more
(from that day's close to the lowest low) within the next 14 days?

Rules that keep the test honest:
  * Point in time. The score for day i uses only data up to the close of day i
    (that day's candle, funding paid up to then, volumes). Nothing after.
  * The score is NOT tuned. It runs exactly as scan.score() is written today.
  * It is compared with simple rules that use price only (24h move, 7-day move,
    and the score with only its price points switched on).
  * Parts of the score are switched off one group at a time to see what each adds.

What it cannot test (printed in the report too):
  * Open interest and long/short ratios: Binance only keeps about 30 days of them.
  * Wallet flows: no history exists. Use `scan.py --log FILE` to collect it from now on.
  * Delisted coins are missing (survivorship), so results are likely flattering to any rule.
  * Daily windows overlap, so the rows are not independent. The bootstrap resamples
    whole coins to account for that.

Standard library only. Usage:
  python3 backtest.py                  # all Binance USDT perpetuals, cached under ~/.pumpguard/cache
  python3 backtest.py --max-coins 50   # quick run
  python3 backtest.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
UA = "pumpguard-backtest/0.1 (+https://github.com/iqbal-ops123/pumpguard)"
CACHE = os.path.expanduser("~/.pumpguard/cache")
DAY = 86400

HORIZON = 14        # days after the scan to look for the drop
DROP = 0.30         # the outcome: low <= (1 - DROP) x close at scan time
COOLDOWN = 14       # days before the same coin counts as a new "episode"
THRESHOLDS = (25, 40)   # the score cut-offs scan.py calls "Watch" and "Fragile"
CAVEATS = [
    "Open interest and long/short ratios are not tested: Binance keeps only about 30 days of them.",
    "Wallet flows are not tested: no historical data exists. Run scan.py with --log to collect it from now on.",
    "Coins that were delisted are missing, so results are likely too kind to every rule (survivorship).",
    "Daily windows overlap, so rows are not independent; confidence ranges come from resampling whole coins.",
    "The thresholds in the score were written before this test, but the author had seen some of these coins. Mild hindsight cannot be ruled out.",
]


# ---------------- data ----------------

def _get(base, path, params=None):
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (451, 403):
                sys.exit(f"Binance refused the request ({e.code}). Run this on a computer Binance allows.")
            if e.code in (418, 429):
                time.sleep(int(e.headers.get("Retry-After", 20)))
                continue
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            time.sleep(2 * (attempt + 1))
    return None


def _cached(name, maker, max_age=DAY):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        with open(path) as fh:
            return json.load(fh)
    data = maker()
    if data is not None:
        with open(path, "w") as fh:
            json.dump(data, fh)
    return data


def fetch_klines(base, path, symbol):
    rows = _get(base, path, {"symbol": symbol, "interval": "1d", "limit": 1000})
    if not rows:
        return None
    # t (ms), high, low, close, quote volume
    return [[int(x[0]), float(x[2]), float(x[3]), float(x[4]), float(x[7])] for x in rows]


def fetch_funding(symbol, since_ms=0):
    """Funding history from `since_ms` forward. Without a start time Binance returns only the latest 1,000
    events (about 330 days), which left most backtest rows without funding."""
    out, start = [], int(since_ms)
    for _ in range(20):
        rows = _get(FAPI, "/fapi/v1/fundingRate", {"symbol": symbol, "limit": 1000, "startTime": start})
        if not rows:
            break
        out += [[int(r["fundingTime"]), float(r["fundingRate"])] for r in rows]
        if len(rows) < 1000:
            break
        start = int(rows[-1]["fundingTime"]) + 1
        time.sleep(0.1)
    return out or None


def load_symbols():
    info = _get(FAPI, "/fapi/v1/exchangeInfo") or {}
    return sorted(s["symbol"] for s in info.get("symbols", [])
                  if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT"
                  and s.get("status") == "TRADING")


def load_coin(symbol, pause=0.12):
    fk = _cached(f"fk_{symbol}.json", lambda: fetch_klines(FAPI, "/fapi/v1/klines", symbol))
    time.sleep(pause)
    sk = _cached(f"sk_{symbol}.json", lambda: fetch_klines(SPOT, "/api/v3/klines", symbol))
    time.sleep(pause)
    since = fk[0][0] if fk else 0
    fr = _cached(f"fr2_{symbol}.json", lambda: fetch_funding(symbol, since))
    time.sleep(pause)
    return fk, sk, fr


# ---------------- features, point in time ----------------

def build_rows(symbol, fk, sk, fr, horizon=HORIZON, drop=DROP):
    """One row per scan day. Features use data up to that day's close; the outcome uses the next `horizon` days.

    fk, sk: [[open_time_ms, high, low, close, quote_volume], ...] oldest first.
    fr: [[funding_time_ms, rate], ...] oldest first (may be None).
    Rows from the last `horizon` days have no outcome and are left out.
    """
    if not fk or len(fk) < 10 + horizon:
        return []
    spot = {r[0]: r for r in (sk or [])}
    fr = fr or []
    # interval of each funding event = gap to the previous one, snapped to 1/2/4/8 hours
    events = []
    for k, (t, rate) in enumerate(fr):
        if k == 0:
            gap = 8.0
        else:
            gap = (t - fr[k - 1][0]) / 3600000
        gap = min((1.0, 2.0, 4.0, 8.0), key=lambda g: abs(g - gap))
        events.append((t, rate, gap))
    by_day = {}
    for t, rate, gap in events:
        d0 = (t // (DAY * 1000)) * DAY * 1000
        by_day.setdefault(d0, []).append((rate, gap))

    rows = []
    for i in range(7, len(fk) - horizon):
        t0, _, _, close, qv = fk[i]
        prev, week = fk[i - 1][3], fk[i - 7][3]
        if not (close > 0 and prev > 0 and week > 0):
            continue
        sp = spot.get(t0)
        fut_to_spot = (qv / sp[4]) if sp and sp[4] > 0 and qv > 0 else None
        evs = by_day.get(t0)
        funding_8h = interval = None
        if evs:
            funding_8h = statistics.mean(rate * (8.0 / gap) for rate, gap in evs)
            interval = min(gap for _, gap in evs)
        future_low = min(r[2] for r in fk[i + 1:i + 1 + horizon])
        rows.append({
            "symbol": symbol, "t": t0 / 1000, "base": symbol.replace("USDT", ""),
            "price": close, "change_24h": close / prev - 1, "change_7d": close / week - 1,
            "futures_volume_24h": qv, "futures_to_spot": fut_to_spot,
            "funding_8h": funding_8h, "funding_interval_hours": interval or 8.0,
            "has_spot": sp is not None, "has_funding": funding_8h is not None,
            "future_low_drop": 1 - future_low / close,
            "outcome": int(future_low <= close * (1 - drop)),
        })
    return rows


# ---------------- models ----------------

def _score(row, keep):
    """scan.score() with only some groups of fields left on. keep is a set of group names."""
    import scan
    r = {"symbol": row["symbol"], "base": row["base"], "price": row["price"]}
    if "price" in keep:
        r["change_24h"] = row["change_24h"]
    if "funding" in keep:
        r["funding_8h"] = row["funding_8h"]
        r["funding_interval_hours"] = row["funding_interval_hours"]
    if "volume" in keep:
        r["futures_volume_24h"] = row["futures_volume_24h"]
        r["futures_to_spot"] = row["futures_to_spot"]
    return scan.score(r)["score"]


MODELS = {
    "full score (price + funding + volume)": lambda r: _score(r, {"price", "funding", "volume"}),
    "price points only": lambda r: _score(r, {"price"}),
    "funding points only": lambda r: _score(r, {"funding"}),
    "volume points only": lambda r: _score(r, {"volume"}),
    "price + funding": lambda r: _score(r, {"price", "funding"}),
    "price + volume": lambda r: _score(r, {"price", "volume"}),
    "full minus funding": lambda r: _score(r, {"price", "volume"}),
    "full minus volume": lambda r: _score(r, {"price", "funding"}),
    "baseline: 24h price move": lambda r: r["change_24h"],
    "baseline: 7-day price move": lambda r: r["change_7d"],
}
PRIMARY = "full score (price + funding + volume)"
PRICE_RULE = "price points only"


# ---------------- metrics ----------------

def auc(scores, labels):
    """Chance a random dropped coin has a higher score than a random one that did not (ties count half)."""
    n = len(scores)
    pos = sum(labels)
    neg = n - pos
    if pos == 0 or neg == 0:
        return None
    order = sorted(range(n), key=lambda k: scores[k])
    rank_sum, i = 0.0, 0
    while i < n:
        j = i
        while j + 1 < n and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            if labels[order[k]]:
                rank_sum += avg
        i = j + 1
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def at_threshold(scores, labels, thr):
    flagged = [k for k, s in enumerate(scores) if s >= thr]
    tp = sum(labels[k] for k in flagged)
    pos = sum(labels)
    return {"threshold": thr, "flagged_days": len(flagged),
            "precision": tp / len(flagged) if flagged else None,
            "recall": tp / pos if pos else None}


def top_decile(scores, labels):
    n = len(scores)
    k = max(1, n // 10)
    order = sorted(range(n), key=lambda i: scores[i], reverse=True)
    cutoff = scores[order[k - 1]]
    picked = [i for i in range(n) if scores[i] >= cutoff]   # ties at the cut-off stay in
    base = sum(labels) / n
    prec = sum(labels[i] for i in picked) / len(picked)
    return {"picked": len(picked), "precision": prec, "lift": prec / base if base else None, "cutoff": cutoff}


def episodes(rows, scores, labels, thr):
    """Collapse runs of flagged days per coin into episodes (new one only after COOLDOWN quiet days)."""
    last, n, hits = {}, 0, 0
    for k in sorted(range(len(rows)), key=lambda k: (rows[k]["symbol"], rows[k]["t"])):
        if scores[k] < thr:
            continue
        sym, t = rows[k]["symbol"], rows[k]["t"]
        if sym in last and t - last[sym] < COOLDOWN * DAY:
            last[sym] = t
            continue
        last[sym] = t
        n += 1
        hits += labels[k]
    return {"threshold": thr, "episodes": n, "hit_rate": hits / n if n else None}


def evaluate(rows, name):
    fn = MODELS[name]
    scores = [fn(r) for r in rows]
    labels = [r["outcome"] for r in rows]
    out = {"model": name, "rows": len(rows), "base_rate": sum(labels) / len(labels) if labels else None,
           "auc": auc(scores, labels), "top_decile": top_decile(scores, labels) if labels else None}
    if name.startswith(("full", "price points", "funding", "volume", "price +")):
        out["thresholds"] = [at_threshold(scores, labels, t) for t in THRESHOLDS]
        out["episodes"] = [episodes(rows, scores, labels, t) for t in THRESHOLDS]
    return out, scores, labels


def bootstrap_diff(rows, a_scores, b_scores, labels, n_boot=200, seed=7):
    """Resample whole coins. Returns the AUC difference (a minus b): estimate, 95% range, share of draws above 0."""
    by = {}
    for k, r in enumerate(rows):
        by.setdefault(r["symbol"], []).append(k)
    syms = sorted(by)
    rng = random.Random(seed)
    diffs = []
    for _ in range(n_boot):
        idx = []
        for s in (rng.choice(syms) for _ in syms):
            idx += by[s]
        la = [labels[k] for k in idx]
        x, y = auc([a_scores[k] for k in idx], la), auc([b_scores[k] for k in idx], la)
        if x is not None and y is not None:
            diffs.append(x - y)
    if not diffs:
        return None
    diffs.sort()
    point = auc(a_scores, labels) - auc(b_scores, labels)
    return {"difference": point, "low95": diffs[int(0.025 * len(diffs))], "high95": diffs[int(0.975 * len(diffs)) - 1],
            "share_positive": sum(d > 0 for d in diffs) / len(diffs), "draws": len(diffs)}


def run(rows, n_boot=200):
    if not rows:
        return {"error": "no rows"}
    results, cache = [], {}
    for name in MODELS:
        res, sc, lb = evaluate(rows, name)
        results.append(res)
        cache[name] = sc
    labels = [r["outcome"] for r in rows]
    full = cache[PRIMARY]
    comparisons = {}
    for other in (PRICE_RULE, "baseline: 24h price move", "baseline: 7-day price move"):
        comparisons[f"full score minus {other}"] = bootstrap_diff(rows, full, cache[other], labels, n_boot)
    # stability: first half vs second half of the dates
    ts = sorted(r["t"] for r in rows)
    mid = ts[len(ts) // 2]
    halves = {}
    for label, pick in (("first half", lambda r: r["t"] < mid), ("second half", lambda r: r["t"] >= mid)):
        idx = [k for k, r in enumerate(rows) if pick(r)]
        la = [labels[k] for k in idx]
        halves[label] = {
            "rows": len(idx), "base_rate": sum(la) / len(la) if la else None,
            "full_auc": auc([full[k] for k in idx], la),
            "price_rule_auc": auc([cache[PRICE_RULE][k] for k in idx], la),
            "move_24h_auc": auc([cache["baseline: 24h price move"][k] for k in idx], la),
        }
    t0 = min(r["t"] for r in rows)
    t1 = max(r["t"] for r in rows)
    return {
        "outcome": f"price falls at least {DROP * 100:.0f}% (lowest low vs close) within {HORIZON} days of the scan",
        "rows": len(rows), "coins": len({r["symbol"] for r in rows}),
        "from": datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%d"),
        "to": datetime.fromtimestamp(t1, timezone.utc).strftime("%Y-%m-%d"),
        "rows_without_spot": sum(not r["has_spot"] for r in rows),
        "rows_without_funding": sum(not r["has_funding"] for r in rows),
        "models": results, "comparisons": comparisons, "halves": halves, "caveats": CAVEATS,
    }


# ---------------- output ----------------

def _p(x, d=1):
    return "n/a" if x is None else f"{x * 100:.{d}f}%"


def print_report(rep):
    if rep.get("error"):
        print(rep["error"])
        return
    print(f"PumpGuard backtest | {rep['coins']} coins | {rep['from']} to {rep['to']} | {rep['rows']:,} scan days")
    print(f"Outcome: {rep['outcome']}")
    base = rep["models"][0]["base_rate"]
    print(f"Base rate (any random coin-day): {_p(base)}\n")
    print(f"{'model':40} {'AUC':>6} {'top-10% precision':>18} {'lift':>6} {'days picked':>12}")
    for m in rep["models"]:
        td = m["top_decile"]
        print(f"{m['model']:40} {m['auc']:.3f} {_p(td['precision']):>18} {td['lift']:.2f}x {td['picked']:>12,}" if m["auc"] is not None else m["model"])
    print("\n(AUC 0.5 = no better than a coin flip, 1.0 = perfect. 'Days picked' is above 10% when many days tie at the cut-off score.)")
    for m in rep["models"]:
        if m["model"] == PRIMARY:
            for t, e in zip(m["thresholds"], m["episodes"]):
                print(f"\nFull score at {t['threshold']}+: {t['flagged_days']:,} flagged days, precision {_p(t['precision'])}, "
                      f"recall {_p(t['recall'])}; {e['episodes']} separate episodes, {_p(e['hit_rate'])} of them dropped")
    print("\nDoes the full score beat the price-only rules? (AUC difference, 95% range from resampling coins)")
    for k, v in rep["comparisons"].items():
        if v:
            print(f"  {k}: {v['difference']:+.3f}  [{v['low95']:+.3f}, {v['high95']:+.3f}]  better in {_p(v['share_positive'], 0)} of draws")
    print("\nStability (first half vs second half of the dates)")
    for k, h in rep["halves"].items():
        print(f"  {k}: {h['rows']:,} rows, base rate {_p(h['base_rate'])}, full AUC {h['full_auc']:.3f}, "
              f"price-points AUC {h['price_rule_auc']:.3f}, 24h-move AUC {h['move_24h_auc']:.3f}")
    print(f"\nRows with no spot market: {rep['rows_without_spot']:,}. Rows with no funding history: {rep['rows_without_funding']:,}.")
    print("\nWhat this cannot show:")
    for c in rep["caveats"]:
        print(f"  - {c}")
    print("\nResearch only, not financial advice.")


def main():
    ap = argparse.ArgumentParser(description="Backtest the PumpGuard score against a price-only rule")
    ap.add_argument("--max-coins", type=int, default=0, help="only use the first N coins (quick run)")
    ap.add_argument("--boot", type=int, default=200, help="bootstrap draws")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    symbols = load_symbols()
    if not symbols:
        sys.exit("Could not load the Binance futures list.")
    if a.max_coins:
        symbols = symbols[:a.max_coins]
    rows, skipped = [], 0
    for n, s in enumerate(symbols, 1):
        fk, sk, fr = load_coin(s)
        got = build_rows(s, fk, sk, fr)
        if not got:
            skipped += 1
        rows += got
        if n % 25 == 0:
            print(f"  loaded {n}/{len(symbols)} coins", file=sys.stderr)
    rep = run(rows, a.boot)
    rep["coins_skipped_too_little_history"] = skipped
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print_report(rep)


if __name__ == "__main__":
    main()
