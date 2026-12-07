"""One connected story, a plain risk rating, and a list of what could not be checked.

Built only from numbers the scan already has. It never says a coin is a scam and never gives
buy or sell advice. The rating describes how violent and fragile the market looks, not what the
price will do.
"""


def _pct(x):
    return f"{x * 100:.0f}%"


def _trace(row):
    for c in (row.get("holders") or {}).get("chains") or []:
        t = c.get("bsc_trace")
        if t and not t.get("error"):
            return t
    return None


def build(row):
    pts, story, why = 0, [], []

    oim = row.get("oi_to_market_cap")
    if oim is not None:
        if oim >= 0.5:
            pts += 3
            story.append(f"Bets on this coin are worth {_pct(oim)} of the whole coin's value. Top-100 coins are usually under 20%. "
                         "That much borrowed money makes sharp moves in both directions likely.")
        elif oim >= 0.2:
            pts += 2
            story.append(f"Bets on this coin are worth {_pct(oim)} of its value, which is high.")
    ch = row.get("change_24h")
    if ch is not None and abs(ch) >= 0.3:
        pts += 2
        story.append(f"The price moved {ch * 100:+.0f}% in 24 hours, so this is a violent market right now.")
    if not row.get("futures_to_spot"):
        pts += 1
        story.append("There is no spot market on Binance to compare with, so the futures market alone can set the price.")
    top, allr = row.get("top_trader_long_short"), row.get("all_account_long_short")
    if top and allr and ((top > 1.3 and allr < 0.9) or (top < 0.8 and allr > 1.1)):
        pts += 1
        side = "long" if top > 1 else "short"
        story.append(f"Big accounts lean {side} while most accounts lean the other way. "
                     "The crowd is on the opposite side from the biggest players.")
    fr = row.get("funding_8h")
    if fr is not None and abs(fr) >= 0.0003:
        pts += 1
        story.append(f"Funding is {fr * 100:+.3f}% per 8 hours, which means one side is paying a lot to stay in.")

    tr = _trace(row)
    unverified = [
        "Whether any exchange label is right. Labels are inferred or from public lists, and a wallet I call unlabeled may belong to an exchange.",
        "Why the price moved. The scan reads market and wallet data, not news.",
    ]
    unverified.append("Token unlocks. The scan does not read vesting contracts, which can sit on a different chain (EVAA's are on TON). Unlock dates come from third-party sites and can be delayed.")
    if row.get("market_cap_usd"):
        unverified.append("Market cap uses one source's circulating supply. Other sources can differ a lot, which changes every ratio built on it.")
    if tr:
        svc = tr.get("service_like") or []
        routes = tr.get("routes") or []
        real = [r for r in routes if r.get("origin_kind", "unknown wallet") == "unknown wallet"]
        if svc:
            story.append(f"{len(svc)} wallet(s) deal with many different wallets, so they look like exchange or service wallets. "
                         "Their transfers are not read as one big holder selling.")
        if real:
            top_r = max(real, key=lambda r: r["amount"])
            story.append(f"Coins from one starting wallet reached exchange wallets through relay wallets "
                         f"(largest route {top_r['amount']:,.0f} tokens, route confidence {top_r['route_confidence']}). "
                         "That pattern can mean one holder splitting a sale, but it can also be ordinary deposits. It is a warning, not proof.")
            pts += 1
        elif routes:
            story.append("The routes into exchange wallets start at exchange or busy service wallets, so I found no clear sign of one big holder selling.")
        net = sum(max(e["net"], 0) for e in tr.get("exchanges") or [])
        sup = tr.get("supply") or 0
        if sup and net / sup >= 0.01:
            story.append(f"Labeled exchange wallets gained {net / sup * 100:.1f}% of the supply in {tr.get('window_hours')}h. "
                         "That often comes before selling, but not always.")
        if tr.get("unattributed"):
            unverified.append("Some exchange deposits came through relay wallets that mixed coins from several senders, so I cannot say who sent them.")
    else:
        unverified.append("Wallet flows were not checked in this scan.")

    rating = "Very high" if pts >= 6 else "High" if pts >= 4 else "Medium" if pts >= 2 else "Low"
    if not story:
        story.append("Nothing in the numbers stands out.")
    return {"risk": rating, "points": pts, "story": story, "could_not_verify": unverified,
            "note": "The rating describes how fragile and violent the market looks. It does not predict the price."}


def lines(v):
    out = [f"   VERDICT: {v['risk']} risk"]
    out += [f"   - {s}" for s in v["story"]]
    out.append("   Could not verify:")
    out += [f"   - {s}" for s in v["could_not_verify"]]
    out.append(f"   ({v['note']})")
    return out
