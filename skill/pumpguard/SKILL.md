---
name: pumpguard
description: Check whether a crypto coin on Binance futures shows signs of a leverage-driven pump-and-dump setup, or scan the market for the most fragile coins. Use when the user asks to check a coin (e.g. "check PEPE", "is RAVE risky?"), asks what looks like a pump and dump, or mentions PumpGuard.
---

# PumpGuard

PumpGuard scores how fragile a Binance USDT perpetual futures market looks, from 0 to 100, and labels which stage of the pump-and-dump pattern it seems to be in. It uses live public Binance data, and for named coins it also checks who holds the coin on the blockchain and whether the biggest wallets have been sending coins to exchanges (CoinGecko, GoPlus, TonAPI and Blockscout, all free). No API key and no installs are needed.

Source and documentation: https://github.com/iqbal-ops123/pumpguard

## Running the scanner

The scanner is `scan.py`, in the same folder as this file. It needs Python 3.8 or newer and nothing else.

Always use `--json` and read the result yourself:

```
python3 <this skill's folder>/scan.py --json PEPE
python3 <this skill's folder>/scan.py --json RAVE MYX BTC
python3 <this skill's folder>/scan.py --json --top 10     # whole market, about 90 seconds
python3 <this skill's folder>/scan.py --json --wallets-only --hours 24 EVAA   # which big wallets are sending? no futures data, no score
```

- Pass coin tickers as the user wrote them (e.g. `PEPE`, `rave`). The scanner finds names like `1000PEPEUSDT` on its own. If a coin is "Not found on Binance futures", say so.
- For a whole-market scan, tell the user it takes about a minute and a half.
- Checking named coins includes the holder check, which can take up to a minute because the free data sources limit how fast we can ask. Add `--no-holders` only if the user wants a quick answer.
- `scan.py` imports `holders.py`, `flows.py`, `bscflows.py` and `history.py` from the same folder, so keep them together. `labels.json` holds known exchange wallets.
- For BNB Chain coins the scanner also traces the last 14 hours of coin transfers, which adds up to a minute. Add `--no-trace` to skip it. Add `--no-history` to skip the past-spike check.
- Binance blocks some countries and some cloud servers. If the scanner says Binance refused the request or could not be reached, tell the user plainly: PumpGuard has to run on a computer whose location Binance allows (for example through Claude Code or the Claude desktop app on their own computer). Never make up numbers.

### Wallets-only mode

`--wallets-only --hours N COIN` answers "which wallets are sending right now?" without futures data. Always tell the person, from the JSON: how many big wallets had their history loaded (`wallets_with_history_loaded`) out of how many were listed, which were skipped and why (`wallets_checked`), how far back the data really goes (`lookback_hours_reached_min` and `coverage`), and every failed lookup (`failed_lookups`). Never say "N wallets followed" unless history was actually loaded for them. Each route shows both transaction links, times, amounts, a route confidence and a separate exchange-label confidence; a well-matched route can still end at a wallet that is only "likely" an exchange. Amounts that more than one sender could explain are reported as unattributed.

### Live price, volatility and "what changed"

- Every coin scan now ends with a live price check (`live` in the JSON: mark price, last price, fetch time, `moved_since_scan_percent`). Always quote the live mark price, not the scan's price, and say when it was fetched. The scan itself takes about two minutes, so its price goes stale.
- `--diff` compares each coin with its last logged scan (file `~/.pumpguard/scans.jsonl` unless `--log FILE` is given) and returns `since_last`: changed numbers, new or dropped flags, new or changed on-chain findings, and minutes since the last scan. Use it whenever the person asks "what changed". The first run has nothing to compare with.
- `scan.py --live COIN` answers "how volatile is it right now?" from real 1-minute, 5-minute and hourly candles: range, biggest swings, how often direction flips. No score. Quote the numbers it returns.

### Backtest and logging

`python3 <this skill's folder>/backtest.py` tests the score against price-only rules over Binance's daily history (outcome: a 30% drop within 14 days). It cannot test open interest, long/short ratios or wallet flows. Add `--log FILE` to a scan to save inputs and wallet activity for later backtests.

### Runner finder

When the user asks for potential runners, coins about to pump, or coins showing the same signs as past pumps, run `python3 <this skill's folder>/runners.py` (add `--gain 1.5` to call a 50%+ move a runner). It takes 6 to 8 minutes; tell the user. It prints JSON with:

- `pre_pump_fingerprint`: what most past runners looked like the day before the move. Explain each in plain words.
- `self_check`: the share of recent runners that scored in the top 10% (`share_in_top_10pct`), compared with 10% for random picks. If it is weak, say so plainly.
- `picks`: the 2 or 3 closest matches today, with the signs that matched (`why`) and, when available, open interest change, market cap and top-trader long/short.
- `already_running`: coins that already moved; call them late, not early.

A match only means today's data looks like past pre-pump days. Most matches will not pump. Never tell the user to buy or short.

## Explaining the result

Write for someone who is not a trader: plain, simple words, no jargon. For each coin give:

1. **The score and stage** in one line.
2. **A short table** of what was checked, the coin's number, and what it means in everyday words:
   - `price`, `change_24h`: price now and its move in 24 hours.
   - `oi_to_market_cap`: "bets on this coin compared with the coin's whole value". Under 20% is normal for big coins; 40% and up is very high.
   - `futures_to_spot`: how much more futures trading there is than normal buying and selling. Over 10x is a warning. `null` means Binance has no regular market for it, so futures alone set the price.
   - `funding_8h`: who pays whom to keep their bet open. Strongly negative means people betting on a fall are crowded (fuel for a squeeze). Strongly positive means people betting on a rise are crowded.
   - `oi_change_24h`: how fast borrowed money is coming in or leaving.
   - `top_trader_long_short` and `all_account_long_short`: above 1 means leaning towards price going up, below 1 towards down. Point out when big accounts and most accounts lean opposite ways.
3. **What the stage means:**
   - **Squeeze setup / Squeeze in progress**: many people are betting on a fall. Betting on a fall now is risky, because a squeeze can push the price up first.
   - **Pumping**: rising fast on borrowed money. Late buyers are at risk.
   - **Possible distribution**: borrowed money is leaving after a pump; a drop may be starting.
   - **Post-dump**: a crash has probably already happened.
   - **Fragile / Watch / Quiet**: from more to less concern.
4. **Who holds the coin** (from the `holders` part of the result, when present):
   - For each blockchain in `holders.chains`, give the number of wallets, what share the top 10 hold, and the biggest holders with their labels. The `is_main_chain` one matters most.
   - Shares are of the coins on that one blockchain, not of the whole coin's supply. Say so.
   - Labels like "Binance (exchange)", bridges and pools usually hold coins for many users, so they are not counted as insiders. An unlabeled "wallet" is unknown: it could be the team, an investor, a fund or an exchange we have not labeled yet. Do not claim it belongs to anyone.
   - Mention any contract risks listed in `risks` (for example a honeypot or an owner who can change balances), and any `notes`.
   - Wallet types on TON: a "high-volume wallet" usually belongs to an exchange or service, and a "multisig wallet" is often a team or treasury. Say "often" or "usually", never "is".
5. **Big wallets sending coins to exchanges** (`exchange_moves`, for TON and Ethereum so far):
   - If the list is empty, say how many big wallets were checked (`wallets_followed`) and that none sent coins to exchanges in the last 7 days.
   - Otherwise give, for each wallet, the share of the coins on that chain it sent to exchanges in the last 24 hours and 7 days, and where (`destinations`).
   - Explain that people usually move coins to an exchange before selling, but not always, and that in some past cases (MYX, RAVE) insiders did it as bait to tempt people into shorting before pushing the price up.
6. If a coin crashed long ago it can look "Quiet" now, because the scanner only looks at the last 24 hours. Say so when relevant.

7. **Where the coins went on BNB Chain** (`holders.chains[].bsc_trace`, BNB Chain coins only):
   - `findings` are already plain English. Read out the main ones: how much went into or out of exchange wallets, any "hub" wallet that collected from many places, and any "route" (a wallet that passed coins on to an exchange).
   - `dex.sold_into_pools` versus `dex.bought_from_pools` shows decentralized trading. If they are about equal, the big selling is happening on exchanges, which this trace cannot see.
   - Only labeled wallets count as exchanges. A label marked "likely" is an inference, so say "likely", never "is". An exchange deposit is a warning sign, not proof of a sale.
   - Always include `blind_spots` in one short line.
8. **Past spikes** (`history`): say how many earlier run-ups of 1.8x or more the coin had, how many fell at least 30% within 14 days, and the median 30-day result. Use the numbers returned, do not round them into a forecast. Say that past behavior is not a forecast.
9. **Watchlist** (optional, runs on its own): `watch.py auto COIN` saves the biggest BNB Chain holders, and `watch.py check` reports one summary if any of them moved coins to exchanges, pools or other wallets since the last check. It exits with code 2 when there is something to report.

## Rules

- This is research, not financial advice. Never tell the user to buy, sell, long or short. End with one short line saying so.
- A high score means the market looks fragile based on public data. Never call a project a scam or say anyone committed fraud.
- Scores use early (v0.1) thresholds that have not yet been tested against past crashes. Mention this when the user seems about to rely on a score.
- Report only the numbers the scanner returned. Do not fill gaps from memory.
- The scanner sees Binance futures data and the current top holders. On TON and Ethereum it also follows the biggest wallets to exchanges. On BNB Chain it traces recent transfers, including coins passed through middle wallets. It cannot see trades inside exchanges or private deals, and it only knows exchanges that are labeled.

## How to write the answer (added Nov 28 2026)

- Open with the verdict block the scan returns: the risk rating, then one connected story. Do not list scattered numbers.
- Tell the story in order: what the leverage looks like, who is on which side, what the wallets did, and whether the same pattern repeated. Say plainly if it looks shady and why.
- A route that starts at a wallet marked `service-like` is weak evidence. Busy wallets that deal with many wallets are often exchange or service wallets. Never call it one big holder selling.
- Never treat an unlabeled wallet as a private holder without saying it could belong to an exchange.
- Always include the "could not verify" list in plain words. Do not claim a label, a news reason or a supply figure is confirmed unless a source was checked.
- Never bring up the person's own positions unless they ask.
- End market answers with "This is research, not financial advice."
