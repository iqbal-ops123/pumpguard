# PumpGuard

**Spot pump-and-dump setups before you become the exit liquidity.**

A free, open-source Claude skill and scanner. Ask Claude "check EVAA" and get a score from 0 to 100, the stage of the pump-and-dump pattern the coin seems to be in, who holds it, and whether big wallets are sending coins to exchanges, all in plain English.

![PumpGuard checking EVAA](docs/demo-evaa.svg)

*A real check from 16 Nov 2026. Research only, not financial advice.*

**Quick start** (Python 3.8+, no installs, no API keys):

```
git clone https://github.com/iqbal-ops123/pumpguard.git
python3 pumpguard/skill/pumpguard/scan.py EVAA
```

**What it checks**

- **Borrowed money:** how big the bets on a coin are compared with the coin itself, futures vs. normal trading, and who is crowded (buyers or short-sellers)
- **Who holds it:** the biggest wallets on each blockchain, with exchanges, bridges and pools labeled
- **Big wallets moving to exchanges:** coins sent to exchanges in the last 24 hours and 7 days (TON and Ethereum so far)
- **Contract traps:** honeypots, owners who can change balances, high sell taxes

## Use it as a Claude skill

You need Python 3.8 or newer. Nothing else to install, and no API key.

- **Mac:** Python is usually already installed. Check by typing `python3 --version` in Terminal.
- **Windows:** install Python from [python.org](https://www.python.org/downloads/) and tick "Add python.exe to PATH" during setup. On Windows, type `python` or `py` wherever this page says `python3`.
- **Linux:** Python 3 is usually already installed.

**Claude Code**

```
git clone https://github.com/iqbal-ops123/pumpguard.git
mkdir -p ~/.claude/skills
cp -r pumpguard/skill/pumpguard ~/.claude/skills/
```

Then open Claude Code and type: `check BTC`

**Claude app (claude.ai or desktop)**

1. Download this repo (green "Code" button, then "Download ZIP") and unzip it.
2. Find the folder `skill/pumpguard` and zip that folder on its own.
3. Upload the zip as a new skill in Claude's skills settings.
4. Ask Claude: `check BTC`

Note: Binance blocks some countries and some cloud servers. The skill needs to run somewhere Binance allows. If Claude says Binance refused the request, use Claude Code on your own computer instead.

## Use it without Claude

```
python3 skill/pumpguard/scan.py            # 10 most fragile coins right now
python3 skill/pumpguard/scan.py PEPE RAVE  # check specific coins
python3 skill/pumpguard/scan.py --json BTC # raw numbers
python3 skill/pumpguard/bscflows.py 0xTOKEN --hours 14   # trace BNB Chain transfers
python3 skill/pumpguard/history.py EVAAUSDT              # earlier spikes and what followed
python3 skill/pumpguard/watch.py auto EVAA               # watch the top holders
python3 skill/pumpguard/watch.py check                   # report if any of them moved
python3 skill/pumpguard/runners.py                      # coins that look like past runners (6-8 min)
python3 -m unittest discover tests                       # run the tests
```

On Windows, use `py` instead of `python3`, for example `py skill\pumpguard\scan.py PEPE`.

## What the stages mean

| Stage | Meaning |
|---|---|
| Squeeze setup | Many people are betting on a fall in a fragile market. A squeeze can push the price up first. |
| Squeeze in progress | The price is being pushed up while people bet on a fall. Shorting now is risky. |
| Pumping | Rising fast on borrowed money. Late buyers are at risk. |
| Possible distribution | Borrowed money is leaving after a pump. A drop may be starting. |
| Post-dump | A crash has probably already happened. |
| Fragile / Watch / Quiet | From more to less concern. |

## Why

Many coins on exchanges like Binance and Bitget pump hard for no clear reason, then crash 80 to 99%. Most of these moves follow the same pattern: a small real float held by a few wallets, a perpetual futures market, crowded shorts, a forced short squeeze, and then insiders selling into the squeeze. Retail traders end up as the exit liquidity, whether they bought the top or shorted too early.

PumpGuard does not predict prices. It scores how fragile a market looks and explains every flag so you can check the evidence yourself.

## What it looks at

- **Live Binance futures data:** open interest compared with market cap, futures volume compared with spot volume, funding rates, how fast open interest is changing, the 24-hour price move, and whether big accounts and most accounts are betting opposite ways.
- **Blockchain holders** (CoinGecko, GoPlus, TonAPI, Blockscout): top wallets on each chain, wallet types, and contract risks.
- **Wallet movements:** whether the biggest unknown wallets sent coins to labeled exchange wallets recently.

## Status and limits

Version 0.1. The score thresholds are starting points that have not yet been tested against past crashes. Futures data covers the last 24 hours. Holder shares are of the coins on one blockchain, not the whole supply. Wallet movement tracking covers TON and Ethereum so far, only recognizes labeled exchange wallets, and cannot yet follow coins through middle wallets. Coming next: a library of past cases (OM, MYX, COAI, JELLYJELLY, RAVE and others) to test and tune the scores.

## Disclaimer

This is a research and education tool. It is not financial advice. A high score means a market looks fragile based on public data. It is not a claim that any project or person did anything wrong. Always do your own research.

## License

MIT


## BNB Chain trace, spike history and watchlist

- `bscflows.py` reads the last hours of coin transfers on BNB Chain, finds wallets that collect coins from many places, follows coins passed through middle wallets, and shows how much reached labeled exchange wallets. It cannot see trades inside exchanges or private deals.
- `history.py` finds the coin's earlier run-ups of 1.8x or more and shows what happened in the next 14 and 30 days. Past behavior is not a forecast.
- `watch.py` saves the biggest holders and prints one summary when any of them moves coins to an exchange, a pool or another wallet.
- Exchange wallet labels live in `skill/pumpguard/labels.json`. Labels marked "likely" are inferences, not confirmed.

## Runner finder

- `runners.py` learns from past pumps instead of fixed rules. It finds every Binance USDT perpetual that closed 80% or more higher within 7 days over about the last 5 months, measures what each coin looked like the day before the move (volume jump, slow volume build-up, buyer aggression, how tight the price range was, distance below its old high, last-week change, funding), and compares those days with ordinary days to learn which signs actually matter.
- It checks itself: it learns from older pumps only, then reports what share of the last 30 days' pumps it would have ranked in its top 10% (random picking would get 10%).
- It then scores every coin today, skips coins already up 60%+ in a week, and lists the 2 or 3 closest matches with open interest change, market cap and the top-trader long/short ratio.
- First run (December 6, 2026): 521 coins, 113 past runners. Most runners had just dropped hard and sat far below their old high, so the pattern it found is a sharp rebound from a beaten-down level, not a slow build-up. In the self-check, 28% of 18 recent runners were in its top 10%. That is better than random but a small test, and most matches will not pump.
- It uses daily price data and funding only. Binance keeps open interest history for 30 days, so build-up in borrowed money is not part of the learning yet.

## Research

- [Bitget pre-pump setup study, Dec 12 2026](research/bitget-prepump-2026-12-12/): the same learn-from-past-pumps idea as `runners.py`, run on Bitget USDT-M perpetuals with 30 days of open interest, long/short and taker history. A short-leaning crowd was the clearest sign before fast pumps; the self-test caught 21% of pumps against 10% for random picking. Includes the code, event lists, model tables and that day's ranking.
