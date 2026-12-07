"""
PumpGuard spike history: how did this coin's earlier run-ups end?

Reads the coin's daily Binance futures candles and finds every run-up where the
price at least 1.8x'd from a recent low to a peak. For each one it records how
fast and how far the price fell afterwards. Then it says where the current move
stands against that history.

A coin that fell hard after every earlier spike is not guaranteed to do it again.
This is context, not a forecast.

Standard library only. Usage:
  python3 history.py EVAAUSDT [--json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

UA = "pumpguard-history/0.1 (+https://github.com/iqbal-ops123/pumpguard)"
BASE = "https://fapi.binance.com"
MIN_RUN = 1.8      # a run-up is at least this multiple from a recent low to the peak
LOOKBACK = 14      # days before the peak to look for the low
AFTER = 14         # days after the peak that count for "how fast and how far did it fall"
DROP = 0.30        # the "fell 30%" mark


def fetch_daily(symbol, limit=1000):
    url = f"{BASE}/fapi/v1/klines?symbol={symbol}&interval=1d&limit={limit}"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                rows = json.loads(r.read().decode())
            return [{"t": x[0] / 1000, "high": float(x[2]), "low": float(x[3]), "close": float(x[4])} for x in rows]
        except urllib.error.HTTPError as e:
            if e.code in (418, 429):
                time.sleep(3 * (attempt + 1))
                continue
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            time.sleep(2)
    return None


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def find_spikes(c):
    """All run-ups of at least MIN_RUN and what came after. c = daily candles, oldest first."""
    n, found, last = len(c), [], -99
    H, L, C = [x["high"] for x in c], [x["low"] for x in c], [x["close"] for x in c]
    for i in range(n):
        if H[i] != max(H[max(0, i - 5): i + 6]) or i - last < 6:
            continue
        base = min(L[max(0, i - LOOKBACK): i + 1])
        if base <= 0 or H[i] / base < MIN_RUN:
            continue
        last = i
        nxt = L[i + 1: i + 1 + AFTER]
        days_to_drop = next((j - i for j in range(i + 1, n) if L[j] <= H[i] * (1 - DROP)), None)
        found.append({
            "date": day(c[i]["t"]), "index": i, "from": base, "peak": H[i], "multiple": H[i] / base,
            "worst_14d": (min(nxt) / H[i] - 1) if nxt else None,
            "days_to_minus_30": days_to_drop,
            "close_30d_vs_peak": (C[i + 30] / H[i] - 1) if i + 30 < n else None,
            "complete_14d": i + AFTER < n,
        })
    return found


def analyze(c):
    """Summary of the coin's spike history plus where the current move stands."""
    n = len(c)
    out = {"days": n, "spikes": [], "summary": None, "current": None, "notes": []}
    if n < 40:
        out["notes"].append("Less than 40 days of trading history, so there is not enough to look back on.")
        return out
    spikes = find_spikes(c)
    now = c[-1]["close"]
    cur = spikes[-1] if spikes and spikes[-1]["index"] >= n - 1 - AFTER else None
    past = [s for s in spikes if s is not cur]
    out["spikes"] = [{k: v for k, v in s.items() if k != "index"} for s in spikes]
    done = [s for s in past if s["complete_14d"]]
    d30 = [s["close_30d_vs_peak"] for s in past if s["close_30d_vs_peak"] is not None]
    if done:
        fell = [s for s in done if s["worst_14d"] is not None and s["worst_14d"] <= -DROP]
        fast = [s for s in fell if s["days_to_minus_30"] is not None and s["days_to_minus_30"] <= 2]
        out["summary"] = {
            "earlier_spikes": len(done), "fell_30pct_within_14d": len(fell), "fell_30pct_within_2d": len(fast),
            "median_close_30d_vs_peak": statistics.median(d30) if d30 else None,
            "mean_close_30d_vs_peak": statistics.mean(d30) if d30 else None,
            "closes_30d_checked": len(d30),
            "worst_close_30d_vs_peak": min(d30) if d30 else None,
            "mildest_close_30d_vs_peak": max(d30) if d30 else None,
        }
    if cur:
        low_since = min(x["low"] for x in c[cur["index"] + 1:]) if cur["index"] < n - 1 else cur["peak"]
        out["current"] = {
            "peak_date": cur["date"], "from": cur["from"], "peak": cur["peak"], "multiple": cur["multiple"],
            "price_now": now, "from_peak_now": now / cur["peak"] - 1, "worst_since_peak": low_since / cur["peak"] - 1,
            "days_since_peak": n - 1 - cur["index"],
        }
        if out["summary"] and out["summary"]["median_close_30d_vs_peak"] is not None:
            med = out["summary"]["median_close_30d_vs_peak"]
            out["current"]["median_target_price"] = cur["peak"] * (1 + med)
            deeper = sum(1 for v in d30 if v < now / cur["peak"] - 1)
            out["current"]["earlier_spikes_ending_deeper_than_now"] = deeper
    return out


def lines(h):
    """Plain-English summary lines."""
    if not h or h.get("notes") and not h.get("summary") and not h.get("current"):
        return list((h or {}).get("notes", []))
    out = []
    s, cur = h.get("summary"), h.get("current")
    if s:
        out.append(f"Earlier run-ups of {MIN_RUN}x or more: {s['earlier_spikes']}. "
                   f"{s['fell_30pct_within_14d']} of them fell at least {int(DROP * 100)}% from the peak within {AFTER} days "
                   f"({s['fell_30pct_within_2d']} did it within 2 days).")
        if s["median_close_30d_vs_peak"] is not None:
            out.append(f"30 days after the peak, the price closed a median of {s['median_close_30d_vs_peak'] * 100:.0f}% from the peak "
                       f"(worst {s['worst_close_30d_vs_peak'] * 100:.0f}%, mildest {s['mildest_close_30d_vs_peak'] * 100:.0f}%, "
                       f"{s['closes_30d_checked']} cases).")
    if cur:
        out.append(f"Current run-up: {cur['multiple']:.1f}x from {cur['from']:.4g} to a peak of {cur['peak']:.4g} on {cur['peak_date']}. "
                   f"Now {cur['price_now']:.4g}, which is {cur['from_peak_now'] * 100:.0f}% from the peak "
                   f"(worst so far {cur['worst_since_peak'] * 100:.0f}%).")
        if "median_target_price" in cur:
            out.append(f"At the median 30-day outcome the price would be about {cur['median_target_price']:.4g}. "
                       f"{cur['earlier_spikes_ending_deeper_than_now']} of {s['closes_30d_checked']} earlier spikes ended deeper than the current level.")
    out.append("Past behavior is not a forecast. Some spikes held up, and bounces happen after fast drops.")
    return out


def check(symbol):
    c = fetch_daily(symbol)
    if c is None:
        return {"notes": ["Could not load daily prices from Binance."]}
    return analyze(c)


def main():
    ap = argparse.ArgumentParser(description="PumpGuard spike history")
    ap.add_argument("symbol", help="Binance futures symbol, e.g. EVAAUSDT")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    h = check(a.symbol.upper())
    if a.json:
        print(json.dumps(h, indent=2))
    else:
        for line in lines(h):
            print(line)
        print("Research only, not financial advice.")


if __name__ == "__main__":
    main()
