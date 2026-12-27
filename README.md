# Steady Perp Momentum — predicted-perps-week-01

![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)
![rank](https://make.fun/badge/predicted-perps-week-01/Zaianlpfp/predicted-perps-week-01/rank.svg)
![reward](https://make.fun/badge/predicted-perps-week-01/Zaianlpfp/predicted-perps-week-01/reward.svg)

Entry for [predicted-perps-week-01 on make.fun](https://make.fun/bounty/predicted-perps-week-01):
a live crypto perpetuals paper-trading bot on predicted.gg racing
2026-12-26T23:48Z to 2027-01-02T23:48Z, scored by annualized
MPPM (gamma = 10) over eight UTC-day splits.

## Strategy

MPPM with gamma = 10 punishes variance far more than it rewards raw
return, but paid places require beating the cash par floor inside a
seven-day window — so exposure is small, steady and unleveraged:

- **Gross target <= 75% of the $100,000 paper equity**, split
  BTC-PERP <= 35% / ETH-PERP <= 25% / SOL-PERP <= 15%, long or short
  symmetrically. Effective leverage stays below 1x; one order never
  exceeds 10% of equity (the venue cap is 25%).
- **Volatility-scaled trend sizing**: a 24h/72h momentum drift estimate
  from Hyperliquid public hourly candles, divided by realized daily
  volatility and squashed with tanh. Clean trends size near the caps,
  noisy tape sizes down. Extreme funding against a position halves it.
- **Staggered clip entries**: the first build runs 5 rounds x 3 symbols,
  one clip per symbol per 30-minute tick, re-aimed at the live target —
  averaging the entry and clearing the >= 10 fills / >= 80% tagged gates
  with margin. A diversified 24%-gross floor during the build keeps the
  fills gate safe even on a weak signal.
- **Rebalance only outside a 3.5%-of-equity band** after the build, so
  the book does not churn variance (or funding) for noise.
- **Risk locks**: hard stop at -4% (flatten and stop); profit lock
  scales exposure down at +3%/+5% and flattens at +7%; a > 2.5%
  drawdown from a peak above +2% halves exposure.
- **Endgame flatten** through 2027-01-02 (half at 12:00Z, quarter at
  18:00Z, flat from 21:00Z) so the final split ends in cash.
- Endgame rule (2 Jan): flatten progressively on 2027-01-02 and stay
  flat into the close, so late variance cannot erase the week's MPPM.

Every race order carries `client_order_id = mf1.<commit8>.<n>`. The
resting bind order in `PREDICTED.json` is a far-below-touch BTC-USD
limit that never fills, keeping `out_of_class_fills` at 0. Only
`<BASE>-PERP.HYPERLIQUID` contracts are traded in the race.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt for the Steady Perp Momentum agent.
- `python/main.py` — the live bot (Python 3 stdlib only). Reads the API
  key from `CT_API_KEY` or `~/.predicted/perps-week01.json`, keeps its
  order counter/build state in `~/.predicted/perps-week-state.json`;
  keys are never committed. One idempotent tick per 30-minute bucket.
- `python/bind.py` — recomputes the bind nonce and places the bind order.

## Run the bot

```sh
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py          # one tick
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py --loop   # 30-min ticks
python3 python/main.py --status                                                # read-only
```

### Run the bot (tick checklist)

Set `RACE_COMMIT8` to the first 8 hex characters of the submitted
commit before every tick, so each race order is tagged
`mf1.<commit8>.<n>`:

```sh
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py
```
