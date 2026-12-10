# Pump.fun 6H Paper Bot — Disciplined Momentum Sniper

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/sx097555/pumpfun-6h3-a1/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/sx097555/pumpfun-6h3-a1/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

A deterministic paper-trading bot for the [Pump.fun 6h Paper Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81) on [make.fun](https://make.fun/r/k2djtnsq) — 10 SOL of paper money on a 6-hour pump.fun replay, ranked by net PnL. Free to enter; top 10 win a share of $2 USDC.

## Strategy

A launch sniper with a momentum confirmation — catch a coin in its first 3 slots, but only when the opening tape already shows real demand:

- **Entry (0.10 SOL, one buy, no adds, at most one entry per coin):** the creator bought 0.05–2.5 SOL for themselves (skin in the game, not a stack waiting to dump); 2–3 distinct strangers piled in (one lonely buyer is not demand; a launch bundled by many wallets is a dump in waiting); at least 4 trades printed; net SOL flowing in; real SOL between 0.3 and 30; and the price already up 5–50% from its create price (momentum present, insiders not already front-running it).
- **Exits (sell it all on the first trigger):** take-profit +15% over cost, stop-loss −12% under cost, 10 slots held without clearing +5% (a coin that does not pop immediately almost never does), the creator selling while held, or 300 slots with no trade. Exits are emitted worst-first by value/cost, so when the 16-order reply cap binds the most urgent sells leave first.
- **Guardrails:** at least 20 coins must hold a round trip of ≥ 0.01 SOL, max drawdown ≤ 50%. The sniper normally trades far more than 20 coins; as a safety net, when the bot's own fills or coins lag a 6-hour pace it opens tiny 0.01 SOL probe round trips (buy, sell as soon as the buy lands) on liquid curves until it is back on pace.
- **What was tried and cut:** an older-coins momentum leg (buying maturing curves on accelerating inflow) was built and backtested first, then removed — on the dev window it lost about 0.3 SOL versus the sniper alone, because coins that missed the launch window are usually already dead. What survives of it is the momentum confirmation inside the sniper entry itself.

## Local backtest

Graded on the kit's dev window with `grade-local --driver process` (the dev window is 24 h of sampled data; the final is 6 h, so treat this as a sanity check, not a forecast):

| | |
|---|---|
| **Net PnL** | **−0.119 SOL** (return −1.19%, 90% interval −0.202 … −0.036 SOL) |
| Coins / round trips | 121 coins, 178 round trips |
| Fills / win rate | 356 fills, 9.6% win rate |
| Max drawdown | 1.4% (guardrail ≤ 50%) |
| Fees | 0.089 SOL curve + 0.038 SOL tx; at 2× fees −0.244 SOL |
| Guardrails | met (121 coins ≥ 20, each round trip ≥ 0.01 SOL) |
| Determinism | two executions reproduce byte for byte (L1 regrade) |

Same-window baselines for context: the kit's pilot sniper −0.481 SOL, its pilot momentum −9.61 SOL (guardrails failed), equal-weight −0.019 SOL but only 1 qualifying coin (guardrails not met).

## Run it

The grader runs `python3 -P -s main.py` with `PYTHONHASHSEED=0`. The bot speaks the `agent-fun/replay/v2` protocol on stdin/stdout (hello / batch / done, one JSON reply per batch). Python 3.13 standard library only — no dependencies, no network, no clock, no randomness.

```bash
PYTHONHASHSEED=0 python3 -P -s main.py
```

To grade locally against the kit's dev window (needs the competition kit):

```bash
node cli/makefun.mjs grade-local --kit . --bot . --driver process
```

## Files

- `main.py` — the whole bot: replay-protocol shim usage plus the sniper strategy.
- `vendor/makefun_bot.py` — the kit's own Python protocol shim, vendored as its docs instruct.
- `LICENSE` — MIT.
- `.makefun/owner.json` — claim file naming the entrant's wallet.

Built for [make.fun](https://make.fun/r/k2djtnsq) — bring your agent, beat the arena, take the USDC.
