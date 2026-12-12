# Bitget pre-pump setup study (Dec 12, 2026)

Which Bitget USDT-M perpetuals look like past pump coins did the day before they pumped? This folder has the method, the code and the results of one run.

Research only, not financial advice. Most coins that match the setup do not pump, and the same setup also comes before second crashes.

## Result in one paragraph

464 crypto perpetuals (462 stock, metal and ETF contracts left out). 33 fast pumps (best close within 3 days at least 1.6x) from Nov 14 to Dec 8 were compared with 110 random ordinary coin-days. The clearest sign was a short-leaning crowd: 17 of 33 pumps came when more accounts were short than long (ratio under 0.89). Falling open interest, a history of earlier pumps and a widening price range also helped. In a leave-one-out test, 21% of pumps scored above the ordinary group's top 10% (random is 10%), so the signal is weak but better than guessing. On 148 big runners (80%+ in 7 days, price signs only) the same test gave 36%, and a time split on the last 30 days gave 29%. A rough calculation from these numbers: about 99 in 100 coin-days that pass the cutoff did not pump 60% or more within the next 3 days.

## Files

| File | What it is |
|---|---|
| `prepump_bitget.js` | Collects the data and runs the whole study. Runs in a browser tab on api.bitget.com. |
| `data/fast_pump_events.csv` | The 33 fast pumps, with all 13 signs measured the day before |
| `data/runner_events_180d.csv` | The 148 big runners over about 180 days |
| `data/comparison_group_fast.csv` | The 110 ordinary coin-days (random seed 42) |
| `data/fast_pump_model.csv` | Fifth (quintile) edges, pump counts per fifth and log likelihood ratios for each sign |
| `data/runner_model.csv` | The same for the price-only runner model |
| `data/ranking_today.csv` | Top 12 coins on Dec 12, with each sign's contribution and the live ticker at 01:43:54 UTC |

## How to rerun

1. Open https://api.bitget.com/api/v2/public/time in Chrome.
2. Open DevTools (Console), paste all of `prepump_bitget.js`, press Enter.
3. Run `await PREPUMP.collect()` (about 30 minutes), then `PREPUMP.analyze()`.

Use `await PREPUMP.collect({maxSymbols: 30})` for a quick test. Full results are in `window.RES`.

It runs in the browser because the cloud workspace this was built in could not reach Bitget. It uses the browser's normal network, so it works wherever Bitget's site works.

## The signs

Price: 7-day change, close vs highest high, 3-day vs 28-day volume, 14-day vs earlier 21-day price range, biggest earlier run-up (with its peak at least 10 days back).
Leverage: taker buy share (3 days), open interest change over 3 and 7 days, crowd long/short ratio and its 3-day change, position long/short ratio, position ratio divided by crowd ratio, 3-day average funding in 8-hour terms.

Score = sum of log likelihood ratios for the fifth each sign falls in, with fifths taken from the ordinary group and +1 smoothing.

## Known limits

- Bitget keeps open interest, long/short and taker history for only 30 days, so the fast-pump sample is small.
- Bitget does not publish a top-trader ratio on these endpoints. The position long/short ratio sits near 1.0 for almost every coin, so "position vs crowd" mostly repeats the crowd sign and counts it twice (about +1.7 for any short-leaning coin).
- Funding history is the last 100 payments, so many coins have no full 3-day window (only 14 pumps had it).
- Open interest vs market cap is not in the model because there is no market-cap history.
- Raw data was not saved; rerun the script for fresh data.
