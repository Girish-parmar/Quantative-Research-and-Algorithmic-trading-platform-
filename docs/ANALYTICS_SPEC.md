# Analytics specification

This file defines each measure on your list. Every signal starts as **research only**. It can reach a strategy only after it passes the validation gates.

Values marked *(my choice)* are starting guesses. Store them as parameters. Testing another value counts as another trial.

## Rules for every measure

- Return `value`, `signal` (-1 to 1), `as_of`, `available_at`, `source`, `sample_size` and `quality`.
- If an input is missing or old, return no signal and the reason. Never use zero for missing.
- Show the raw numbers behind every signal.

## Three facts about US data

1. **Open interest arrives once a day.** The US options clearing house can report it [only after the day's positions are paired](https://www.optionseducation.org/referencelibrary/faq/general-information). A value for Monday is usable from Tuesday morning. An intraday US build-up signal from open interest is not possible.
2. **US single-stock futures are new.** CME [set 27 July 2026 as the launch date](https://www.cmegroup.com/media-room/press-releases/2026/6/30/cme_group_to_launchsinglestockfuturesonjuly27.html), so there is little history to test. Use index and commodity futures first, and options for single stocks. Add single-stock futures when there is a year of data *(my choice)* and your broker offers them.
3. **The US has no F&O ban list like NSE's.** The US version uses trading halts, short-sale restrictions, corporate events and your broker's own restrictions. The Indian ban list belongs to task T111.

## 1. Build-up

`price_change` is the close-to-close return. `oi_change` is the percentage change in open interest for the same day.

| Price | Open interest | Reading | Signal |
|---|---|---|---|
| Up | Up | Long build-up | +1 |
| Down | Up | Short build-up | -1 |
| Up | Down | Short covering | +0.5 |
| Down | Down | Long unwinding | -0.5 |

A move counts only if the price change is at least 0.3 times its 20-day daily volatility and open interest changes by at least 3% *(my choice)*. Otherwise the reading is "no clear build-up".

**For options, read calls and puts separately.** Rising open interest does not show who started the trade. Never label it "institutions buying".

## 2. True build-up

This is the build-up reading plus four checks:

1. **All expiries together.** Add open interest across expiries, so a roll from one month to the next is not counted as new.
2. **Volume.** Volume is at least its 20-day median *(my choice)*.
3. **Risk-weighted.** For options, use the sum of `abs(delta) x open interest x multiplier`. Hold delta at the previous day's value, so a price move alone does not look like new positions.
4. **Clean day.** No split, contract adjustment, missing expiry or bad quote. Remove expired contracts from both days.

`score = checks passed / 4`. The signal is the basic signal times the score, and only when at least three checks pass, including number 4.

**Test cases:** a pure roll gives "no clear build-up"; a delta change with no open interest change gives zero; a split day gives no signal; Monday's value cannot be used on Monday.

## 3. Put-call ratio

- `PCR_oi = put open interest / call open interest`
- `PCR_volume = put volume / call volume`
- **Modified PCR** *(my definition, please confirm)*: the same ratio using `abs(delta) x open interest x multiplier`, only for strikes within one expected move, and expiries of 7 to 60 days.
- `expected move = price x implied volatility x sqrt(days / 365)`

Compare each ratio with its own 252-day percentile. High can mean fear or hedging, so its direction is not assumed. Test "follow" and "fade" as two separate trials. Return no value if call open interest is under 1,000 contracts *(my choice)*.

## 4. Volatility: IV, HV and FRV

| Name | Meaning | Method |
|---|---|---|
| IV | What options imply for the next 30 days | Interpolate total variance between the two nearest expiries at the money. US stock options are American style, so use an American pricing method |
| HV | What happened | 20-day Yang-Zhang, times the square root of 252 |
| FRV | Forecast of what comes next *(my reading of your term)* | HAR model on past realised variance. Compare it with GARCH and with "same as last month" |

- `risk premium = IV^2 - FRV^2`, with both annualised for the same horizon.
- **IV drop or rise:** the 5-day change in IV, divided by its 60-day standard deviation. Below -1 is a drop and above +1 is a rise *(my choice)*.
- **Event check:** IV normally falls after earnings. Mark that drop "event passed" and do not use it as a normal signal.

| IV against FRV | IV direction | Reading to test |
|---|---|---|
| High | Falling | Options are expensive and cooling |
| High | Rising | Expensive but getting riskier; no signal |
| Low | Rising | Options are cheap and waking up |
| Low | Falling | Quiet; no signal |

"High" is a risk premium above its 70th percentile and "low" is below its 30th *(my choice)*. A short-volatility idea must use defined-risk spreads unless your limits allow otherwise.

## 5. Percentile with range

- `percentile = share of the past 252 values below today's value`
- `rank = (today - lowest) / (highest - lowest)` over the same period

Show both, with the lowest, median and highest values. Today is not part of its own history. Require at least 126 past values. If highest equals lowest, return no value.

## 6. Liquidity and slippage

- `spread = (ask - bid) / middle price`
- `size share = order quantity / average daily volume`
- `expected slippage = half spread + k x daily volatility x sqrt(size share)`

Start with `k = 1` *(my choice)*, then fit it to your own fills. Require at least 100 fills before using a fitted value. Refuse crossed quotes, zero bids on contracts you must sell, and anything over the limits in `risk_limits.toml`.

## 7. Events and restrictions

Each event has a type, instrument, event time, `available_at` and source. Types: earnings, ex-dividend, split, expiry, central bank, inflation, jobs, halt, short-sale restriction and broker restriction. Each strategy chooses to ignore an event, block entries, or exit before it. Unknown earnings dates count as "unknown", not "none".

## 8. Seasonality

Show average and median return, win rate, number of observations and a confidence range, by month, weekday, day around month end and expiry week.

- Need at least 10 years for month patterns and 100 observations for others *(my choice)*.
- Many patterns are tested at once, so correct for it with the Benjamini-Hochberg method at 10%.
- Show the result for each half of the history. Give no signal if the two halves disagree.

## 9. Rotation: "RPG for buy at low"

I read this as the Relative Rotation Graph. **Please confirm.** The original formula is private, so this is an open version and its numbers will differ from commercial charts.

1. `strength = asset price / benchmark price`
2. `ratio = 100 + z-score of (strength / its 50-day average)` over 252 days
3. `momentum = 100 + z-score of the 10-day change in ratio` over 252 days

| Ratio | Momentum | Zone |
|---|---|---|
| Over 100 | Over 100 | Leading |
| Over 100 | 100 or less | Weakening |
| 100 or less | 100 or less | Lagging |
| 100 or less | Over 100 | Improving |

**Buy-at-low candidate:** the asset moves from lagging to improving and stays there for 3 closes. The liquidity check must pass, and earnings must not be due within 5 days *(my choice)*. A cheap asset can keep falling, so test this against simply holding the benchmark.

## 10. Trigger: highest side unwinding

1. For one expiry, find the strike with the most call open interest above the price, and the strike with the most put open interest below it.
2. Fix both strikes using yesterday's data.
3. **Trigger** when open interest at a fixed strike falls by at least 10% in a day, and the price is within one expected daily move of it *(my choice)*.

| Side | Reading to test | Signal |
|---|---|---|
| Call side unwinds, price rising | A possible ceiling is weakening | +1 |
| Put side unwinds, price falling | A possible floor is weakening | -1 |
| Both sides unwind | Usually expiry or lower interest | 0 |

Ignore the last two days before expiry. If the same amount appears in the next expiry, call it a roll, not unwinding. In the US this is a next-morning signal.

## Combining signals

Start with equal weights. Fitted weights must be learned inside each training fold. Measures built from the same open interest overlap, so show how closely they move together and do not count them as independent proof.
