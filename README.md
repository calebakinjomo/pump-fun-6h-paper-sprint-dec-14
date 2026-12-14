# Pump.fun 6H Paper Sprint (Dec 14) — Survivor Ladder

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/calebakinjomo/pump-fun-6h-paper-sprint-dec-14/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/calebakinjomo/pump-fun-6h-paper-sprint-dec-14/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic paper-trading bot for the [Pump.fun 6H Paper Sprint (Dec 14)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) on make.fun. It trades 10 SOL of paper money on a 6-hour pump.fun bonding-curve replay (`pumpfun-replay/v2`, ranked by net PnL).

## Strategy: the survivor ladder

The launch itself is untradeable — insiders capture the spike in the create slot, and most coins then die — and buying tops with a trailing stop loses to single-slot gap dumps. The tradeable edge is the **survivor**: a coin still alive and growing 40+ slots after creation, holding real SOL (rq ≥ 25) with broad buying (20+ distinct buyers). Those coins contain nearly all of the slow completions (the ~14.7x runs).

- **Enter** a survivor with a tiny 0.02 SOL probe, so losers cost almost nothing.
- **Add size only as the price clears big multiples** of the entry price (2x → 0.6 SOL, 3x → 1.0 SOL, 4x → 1.5 SOL, with real SOL confirming each rung). Losers never earn size; winners do.
- **Exit** on an 18% stop loss vs cost, a 40% trailing stop from peak value, or a 3000-slot time limit (waived while up 50%+).
- **Guardrail probes**: tiny 0.01 SOL round trips keep the run above the 20-coin / 200-fill pace if survivor entries ever run dry.

Every decision is a pure function of the batches fed in: no clock, no randomness, no I/O, iteration only over insertion-ordered dicts, so two runs agree exactly.

## Dev-window result (kit replay, exact engine)

Measured with the kit's own replay engine on the published dev dataset (seeded
for this competition). The Python bot was replayed over the engine's exact
batch stream: all 63,369 replies match the reference implementation
byte for byte, and two Python runs produce byte-identical action logs, so the
score below is the Python bot's score through the engine.

| Metric | Value |
|---|---|
| Net PnL | **+1.733204 SOL** |
| Fills / coins / trips | 299 / 95 / 145 (12 wins) |
| Max drawdown | 0.0933 (guardrail ≤ 0.50) |
| Without failed txs | +1.733577 SOL |
| At 2x fees | +1.382776 SOL |
| Ex best trip / ex best two | +0.918002 / +0.229179 SOL |
| Action logs, two runs | byte-identical (sha256 `90d9b0bb28beec33a9debcbc45e620ea82a16cfdb407a008a7462f566fdff236`) |

Guardrails met: 95 distinct coins (≥ 20), every round trip ≥ 0.01 SOL, drawdown 0.0933 ≤ 0.50, net PnL > 0.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks `agent-fun/replay/v2` on stdin/stdout through the kit's Python shim (`vendor/makefun_bot.py`, copied byte for byte from the kit). It writes nothing to disk: its action log is its stdout, which the harness captures.

## Layout

- `main.py` — the bot (entrypoint).
- `vendor/makefun_bot.py` — the kit's Python protocol shim (vendored, not authored here).
- `.makefun/freshness.json` — drand anchor dating the repository (root commit).
- `.makefun/owner.json` — claim file naming the entry wallet.
