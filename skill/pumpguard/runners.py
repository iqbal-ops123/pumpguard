"""PumpGuard runner finder (experimental).

Learns what coins looked like right before they exploded, then looks for
coins that look the same today.

How it works:
  1. Pulls daily candles for every Binance USDT perpetual (about 5 months).
  2. Finds every "runner": a coin whose close rose 80%+ within 7 days.
  3. Measures each runner on the day BEFORE the move started
     (volume surge, slow volume build, buyer aggression, how tight the range was,
     how far below its old high, last-week change, funding).
  4. Compares runners against ordinary days to learn which signs really matter.
  5. Checks itself: trains on older pumps, tests on the last 30 days.
  6. Scores every coin today and lists the closest matches.

Usage:
  python3 skill/pumpguard/runners.py              # full run, prints JSON (6 to 8 minutes)
  python3 skill/pumpguard/runners.py --gain 1.5   # call a 50%+ move a runner instead

Research tool, not financial advice. A match means today's data looks like
past pre-pump days. Most matches will not pump.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time

import urllib.error
import urllib.parse
import urllib.request

FAPI = "https://fapi.binance.com"
DAY = 86_400_000
UA = "pumpguard-runners/0.1 (+https://github.com/iqbal-ops123/pumpguard)"

FEATS = ["vol_surge", "vol_build", "taker_buy", "tightness", "drawdown", "ret7", "funding"]
PLAIN = {
    "vol_surge": "trading volume in the last 3 days vs the month before",
    "vol_build": "volume over the last week vs the 3 weeks before (slow build-up)",
    "taker_buy": "share of volume where buyers were the aggressive side",
    "tightness": "how tight the 2-week price range is vs the month before (low = coiling)",
    "drawdown": "price vs its highest price in the data (low = far below old high)",
    "ret7": "price change over the last 7 days",
    "funding": "average funding over 7 days (negative = shorts paying longs)",
}


def get(path, params=None, pause=0.08):
    url = FAPI + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as r:
                time.sleep(pause)
                return json.load(r)
        except urllib.error.HTTPError as e:
            time.sleep(pause)
            if e.code in (403, 451):
                sys.exit(f"Binance refused the request ({e.code}).")
            if e.code in (418, 429):
                time.sleep(int(e.headers.get("Retry-After", 30)))
                continue
            return None
        except (urllib.error.URLError, TimeoutError, ValueError):
            time.sleep(2 * (attempt + 1))
    return None


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def symbols():
    info = get("/fapi/v1/exchangeInfo")
    return [s["symbol"] for s in info["symbols"]
            if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING"]


def klines(sym, n=160):
    k = get("/fapi/v1/klines", {"symbol": sym, "interval": "1d", "limit": n})
    if not k or len(k) < 2:
        return None
    k = k[:-1]  # drop today's unfinished candle
    return [dict(t=int(c[0]), h=float(c[2]), l=float(c[3]), c=float(c[4]),
                 qv=float(c[7]), tb=float(c[10])) for c in k]


def funding(sym, start):
    rows = get("/fapi/v1/fundingRate", {"symbol": sym, "startTime": start, "limit": 1000}, pause=0.65)
    return [(int(r["fundingTime"]), float(r["fundingRate"])) for r in rows or []]


def feats(K, t, fund=None):
    if t < 44 or K[t]["c"] <= 0:
        return None
    c = K[t]["c"]

    def avg(a, b):
        return sum(x["qv"] for x in K[a:b + 1]) / (b - a + 1)

    base = avg(t - 32, t - 3)
    if base <= 0:
        return None
    f = {"base_vol": base, "date": K[t]["t"]}
    f["vol_surge"] = avg(t - 2, t) / base
    f["vol_build"] = avg(t - 6, t) / max(avg(t - 29, t - 7), 1e-9)
    tq = sum(x["qv"] for x in K[t - 2:t + 1])
    f["taker_buy"] = sum(x["tb"] for x in K[t - 2:t + 1]) / tq if tq > 0 else None
    r14 = max(x["h"] for x in K[t - 13:t + 1]) - min(x["l"] for x in K[t - 13:t + 1])
    r30 = max(x["h"] for x in K[t - 43:t - 13]) - min(x["l"] for x in K[t - 43:t - 13])
    f["tightness"] = r14 / r30 if r30 > 0 else None
    f["drawdown"] = c / max(x["h"] for x in K[:t + 1])
    f["ret7"] = c / K[t - 7]["c"] - 1
    if fund:
        end = K[t]["t"] + DAY
        v = [r for ts, r in fund if end - 7 * DAY <= ts < end]
        f["funding"] = sum(v) / len(v) if v else None
    return f


def find_pumps(K, gain, days=7):
    out, t = [], 44
    while t < len(K) - 1:
        peak = max(x["c"] for x in K[t + 1:t + 1 + days])
        if peak / K[t]["c"] >= gain:
            out.append((t, peak / K[t]["c"] - 1))
            t += 21
        else:
            t += 1
    return out


def quiet_days(K, n=4):
    ok = [t for t in range(44, len(K) - 7)
          if max(x["c"] for x in K[t + 1:t + 8]) / K[t]["c"] < 1.3]
    return random.sample(ok, min(n, len(ok)))


def bin_of(v, edges):
    return sum(v > e for e in edges)


def fit(pos, neg):
    model = {}
    for f in FEATS:
        nv = sorted(x[f] for x in neg if x.get(f) is not None)
        pv = [x[f] for x in pos if x.get(f) is not None]
        if len(nv) < 50 or len(pv) < 8:
            continue
        edges = [nv[int(len(nv) * q)] for q in (0.2, 0.4, 0.6, 0.8)]
        cnt = [0] * 5
        for v in pv:
            cnt[bin_of(v, edges)] += 1
        lr = [math.log(((cnt[i] + 1) / (len(pv) + 5)) / 0.2) for i in range(5)]
        model[f] = {"edges": edges, "lr": lr, "count": cnt, "n": len(pv)}
    return model


def score(x, model):
    parts = {f: m["lr"][bin_of(x[f], m["edges"])] for f, m in model.items() if x.get(f) is not None}
    return sum(parts.values()), parts


def fingerprint(model):
    names = ["lowest fifth", "low", "middle", "high", "highest fifth"]
    out = []
    for f, m in model.items():
        i = max(range(5), key=lambda k: m["count"][k])
        share = m["count"][i] / m["n"]
        if share >= 0.3:
            out.append({"feature": f, "meaning": PLAIN[f], "where": names[i],
                        "share_of_runners": round(share, 2), "random_would_be": 0.2,
                        "strength": round(max(m["lr"]) - min(m["lr"]), 2)})
    return sorted(out, key=lambda r: -r["strength"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gain", type=float, default=1.8, help="runner = close up this multiple within 7 days")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    random.seed(args.seed)

    syms = symbols()
    log(f"{len(syms)} coins. Pulling daily candles...")
    data = {}
    for i, s in enumerate(syms):
        K = klines(s)
        if K and len(K) >= 52:
            data[s] = K
        if i % 100 == 0:
            log(f"  {i}/{len(syms)}")

    pump_rows, quiet_rows = [], []
    for s, K in data.items():
        for t, g in find_pumps(K, args.gain):
            pump_rows.append((s, t, g))
        for t in quiet_days(K):
            quiet_rows.append((s, t))
    log(f"Found {len(pump_rows)} past runners. Pulling funding history...")

    fund_syms = {s for s, _, _ in pump_rows}
    fund_syms |= set(random.sample(sorted({s for s, _ in quiet_rows}), min(90, len(data))))
    fund = {}
    for s in sorted(fund_syms):
        fund[s] = funding(s, data[s][0]["t"])

    pos, neg, examples = [], [], []
    for s, t, g in pump_rows:
        x = feats(data[s], t, fund.get(s))
        if x:
            pos.append(x)
            examples.append({"coin": s, "day_before_run": time.strftime("%Y-%m-%d", time.gmtime(data[s][t]["t"] / 1000)),
                             "gain_within_7d": f"{g:.0%}"})
    for s, t in quiet_rows:
        x = feats(data[s], t, fund.get(s))
        if x:
            neg.append(x)

    # honest check: learn on older data, test on the last 30 days
    last = max(K[-1]["t"] for K in data.values())
    cut = last - 30 * DAY
    m_old = fit([x for x in pos if x["date"] < cut], [x for x in neg if x["date"] < cut])
    test_pos = [score(x, m_old)[0] for x in pos if x["date"] >= cut]
    test_neg = sorted(score(x, m_old)[0] for x in neg if x["date"] >= cut)
    check = None
    if test_pos and len(test_neg) > 20:
        bar = test_neg[int(len(test_neg) * 0.9)]
        check = {"recent_runners_tested": len(test_pos),
                 "share_in_top_10pct": round(sum(v >= bar for v in test_pos) / len(test_pos), 2),
                 "random_guess_would_be": 0.10}

    model = fit(pos, neg)

    # today
    now = []
    for s, K in data.items():
        x = feats(K, len(K) - 1)
        if x and x["base_vol"] >= 2_000_000:
            x["coin"] = s
            now.append(x)
    now.sort(key=lambda x: -score(x, model)[0])
    shortlist = now[:40]
    for x in shortlist:
        f = fund.get(x["coin"]) or funding(x["coin"], data[x["coin"]][0]["t"])
        x["funding"] = feats(data[x["coin"]], len(data[x["coin"]]) - 1, f).get("funding")
    for x in shortlist:
        x["score"], x["parts"] = score(x, model)
    shortlist.sort(key=lambda x: -x["score"])

    running = [x for x in shortlist if x["ret7"] > 0.6]
    picks = [x for x in shortlist if x["ret7"] <= 0.6][:args.top]
    for x in picks:
        oi = get("/futures/data/openInterestHist", {"symbol": x["coin"], "period": "1d", "limit": 8})
        if oi and len(oi) >= 2:
            a, b = float(oi[0]["sumOpenInterestValue"]), float(oi[-1]["sumOpenInterestValue"])
            x["oi_usd"] = round(b)
            x["oi_change_7d"] = round(b / a - 1, 3) if a else None
            sup = float(oi[-1].get("CMCCirculatingSupply") or 0)
            if sup:
                mc = sup * data[x["coin"]][-1]["c"]
                x["mcap_usd"] = round(mc)
                x["oi_to_mcap"] = round(b / mc, 3)
        ls = get("/futures/data/topLongShortPositionRatio", {"symbol": x["coin"], "period": "1d", "limit": 1})
        if ls:
            x["top_trader_long_short"] = float(ls[-1]["longShortRatio"])

    def clean(x):
        keep = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in x.items() if k not in ("date",)}
        keep["why"] = sorted(({"sign": PLAIN[f], "pull": round(v, 2)} for f, v in x["parts"].items() if v > 0.3),
                             key=lambda r: -r["pull"])
        keep.pop("parts", None)
        return keep

    print(json.dumps({
        "coins_checked": len(data),
        "runner_rule": f"close up {args.gain - 1:.0%}+ within 7 days",
        "past_runners_found": len(pos),
        "examples": sorted(examples, key=lambda e: e["day_before_run"])[-12:],
        "pre_pump_fingerprint": fingerprint(model),
        "self_check": check,
        "picks": [clean(x) for x in picks],
        "already_running": [{"coin": x["coin"], "ret7": round(x["ret7"], 2)} for x in running[:5]],
    }, indent=1))


if __name__ == "__main__":
    main()
