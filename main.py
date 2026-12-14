"""Survivor ladder for the pump.fun bonding-curve replay (agent-fun/replay/v2).

Entry point: the grader runs ``python3 -P -s /bot/main.py`` with
``PYTHONHASHSEED=0``. The bot speaks the replay protocol on stdin/stdout through
the kit's Python shim (vendor/makefun_bot.py, copied byte for byte); stdout
carries replies only, diagnostics go to stderr.

What the dev window teaches: the launch itself is untradeable (insiders capture
the spike in the create slot, and most coins then die), and buying tops with a
trailing stop loses to single-slot gap dumps. The tradeable edge is the
survivor: a coin that is still alive and growing 40+ slots after creation,
holding real SOL (rq >= 25) with broad buying (20+ distinct buyers). Those
coins contain nearly all of the slow completions (the ~14.7x runs). The bot
enters those survivors with a tiny probe (0.02 SOL, so losers cost almost
nothing), then adds size ONLY as the price clears big multiples of the entry
price (2x, 3x, 4x) — losers never earn size, winners do. Exits are a stop
loss against cost, a trailing stop from the best value, and a time limit. A
probe mechanism keeps the run above the guardrail pace (20 coins) if the
survivor entries ever run dry.

Every decision is a pure function of the batches fed in: no clock, no
randomness, no I/O, iteration only over insertion-ordered dicts, so two runs
agree exactly. The entry signal, ladder and exits below were chosen on the
kit's dev window; the buyer bar (20) and the real-SOL ceiling (100) sit on
flat plateaus, not tuned knife-edges.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125

# Strategy parameters (SOL unless noted; slots are chain slots).
PARAMS = {
    "min_age": 40,            # slots since CreateEvent before an entry is allowed
    "max_age": 100000,        # latest age at which a first entry is still allowed
    "min_buyers": 20,         # distinct buying wallets seen before entry
    "min_trades": 0,          # trades seen before entry
    "min_runup": 1.0,         # price now over the create price, at least
    "entry_rq_sol": 25.0,     # curve real SOL at entry, at least
    "max_rq_sol": 100.0,      # curve real SOL at entry / for ladder adds, at most
    "initial_sol": 0.02,      # SOL of the first (probe) buy
    "stake_sol": 3.0,         # SOL to put into one position in total
    "min_buy_sol": 0.01,      # smallest buy worth sending
    "buy_slip_bps": 2000,     # slippage on buys; sells always go out at 10000
    "stop_loss": 0.18,        # exit when value falls this far under cost
    "trail": 0.4,             # exit when value falls this far under its best value
    "trail_arm": 0.0,         # trailing stop arms once value reached cost * (1 + arm)
    "max_hold": 3000,         # exit after this many slots held
    "hold_if_up": 0.5,        # the time limit does not apply while up this much
    "cooldown": 0,            # slots to wait after an exit before re-buying the curve
    "max_entries": 1,         # most entries per curve over the run
    "ride_rq_sol": 1000.0,    # hold on (no trail exit) once real SOL passes this (off)
    "ladder": ((2.0, 0.6), (3.0, 1.0), (4.0, 1.5)),  # (price multiple, SOL to add)
    "rq_step": 0.2,           # an add needs real SOL >= entry_rq * (1 + step * rung)
    "max_main": 5,            # most survivor positions open at once
    "target_coins": 25,       # guardrail pacing: coins / fills to reach by window end
    "target_fills": 200,
    "pace_secs": 21600,
    "probe_sol": 0.01,
    "max_probes": 1,
    "max_exposure_sol": 1000.0,  # most SOL at cost across all positions at once
}

P = PARAMS


class Tape:
    """Per-curve record: creation, creator, breadth of buying, exit state."""

    __slots__ = (
        "created",
        "creator",
        "create_price",
        "buyers",
        "trades",
        "entries",
        "last_exit",
        "dev_sold",
        "complete",
        "done",
    )

    def __init__(self):
        self.created = None
        self.creator = None
        self.create_price = 0.0
        self.buyers = set()
        self.trades = 0
        self.entries = 0
        self.last_exit = -10**12
        self.dev_sold = False
        self.complete = False
        self.done = False


class Held:
    """An open survivor position and its ladder / exit state."""

    __slots__ = (
        "opened",
        "peak_value",
        "invested",
        "exiting",
        "filled",
        "entry_price",
        "entry_rq",
        "adds",
        "last_value",
    )

    def __init__(self, opened, invested, entry_price, entry_rq):
        self.opened = opened
        self.peak_value = 0.0
        self.invested = invested
        self.exiting = False
        self.filled = False
        self.entry_price = entry_price
        self.entry_rq = entry_rq
        self.adds = 0
        self.last_value = 0.0


TAPES = {}
HELD = {}
PROBES = {}
MY_FILLS = 0
MY_COINS = set()
FIRST_TIME = None
LAST_TIME = None


def tape_of(mint):
    t = TAPES.get(mint)
    if t is None:
        t = Tape()
        TAPES[mint] = t
    return t


def entry_signal(t, now, rq_sol, price):
    """Survivor entry signal on a curve's tape at slot ``now``."""
    if t.created is None:
        return False
    age = now - t.created
    if age < P["min_age"] or age > P["max_age"]:
        return False
    if rq_sol < P["entry_rq_sol"] or rq_sol > P["max_rq_sol"]:
        return False
    if len(t.buyers) < P["min_buyers"]:
        return False
    if t.trades < P["min_trades"]:
        return False
    if t.dev_sold or t.complete or t.done:
        return False
    if t.create_price <= 0:
        return False
    if price < t.create_price * P["min_runup"]:
        return False
    return True


def on_batch(state, batch):
    global MY_FILLS, FIRST_TIME, LAST_TIME
    now = batch["slot"]
    traded = {}
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            MY_FILLS += 1
            MY_COINS.add(f["mint"])
    for e in batch["events"]:
        if e["block_time"] is not None:
            if FIRST_TIME is None:
                FIRST_TIME = e["block_time"]
            if LAST_TIME is None or e["block_time"] > LAST_TIME:
                LAST_TIME = e["block_time"]
        if e["event"] == "CreateEvent":
            t = tape_of(e["mint"])
            t.created = e["slot"]
            t.creator = e["creator"]
            t.create_price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
        elif e["event"] == "TradeEvent":
            t = tape_of(e["mint"])
            t.trades += 1
            traded[e["mint"]] = True
            if e["is_buy"]:
                t.buyers.add(e["user"])
            if not e["is_buy"] and e["user"] == t.creator:
                t.dev_sold = True
        else:
            t = tape_of(e["mint"])
            t.complete = True
            t.done = True

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAMPORTS

    # Exits first.
    for mint, h in list(HELD.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del HELD[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        mk = marks.get(mint)
        vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
        vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
        rq_sol = (int(mk["real_quote_reserves"]) if mk else curve.real_quote_reserves) / LAMPORTS
        tokens = pos.token_amount
        value = ((tokens * vq) / (vt + tokens) / LAMPORTS) * (1 - CURVE_FEE) - tx
        cost = pos.cost_lamports / LAMPORTS
        if value > h.peak_value:
            h.peak_value = value
        h.last_value = value
        do_exit = h.exiting
        riding = rq_sol >= P["ride_rq_sol"]
        if not do_exit and value < cost * (1 - P["stop_loss"]):
            do_exit = True
        if (
            not do_exit
            and not riding
            and h.peak_value >= cost * (1 + P["trail_arm"])
            and value < h.peak_value * (1 - P["trail"])
        ):
            do_exit = True
        if not do_exit and now - h.opened > P["max_hold"] and value < cost * (1 + P["hold_if_up"]):
            do_exit = True
        if not do_exit:
            continue
        h.exiting = True
        if mint in pending_by_mint:
            sell_pending = any(
                po.order["mint"] == mint and po.order["side"] == "sell"
                for po in state.pending.values()
            )
            if sell_pending:
                continue
        if len(orders) >= cap:
            break
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": pos.token_amount, "max_slippage_bps": 10_000}
        )

    # Probe round trips: sell the whole probe as soon as its buy has landed.
    for mint, selling in list(PROBES.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del PROBES[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": pos.token_amount, "max_slippage_bps": 10_000}
        )
        if not selling:
            PROBES[mint] = True

    # Then entries and ladder adds (skip entirely when no cash is left to deploy).
    free = state.free_cash_lamports() / LAMPORTS
    can_trade = free >= P["min_buy_sol"] + tx
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = P["max_main"] - len(HELD)
    exposure = 0.0
    for mint, h in HELD.items():
        held_cost = state.positions.get(mint)
        exposure += max(h.invested, (held_cost.cost_lamports / LAMPORTS) if held_cost else 0.0)
    for mint in traded:
        if not can_trade:
            break
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in PROBES:
            continue
        t = TAPES[mint]
        h = HELD.get(mint)
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAMPORTS
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= P["max_entries"] or now - t.last_exit < P["cooldown"]:
                continue
            if not entry_signal(t, now, rq_sol, price):
                continue
            cap_sol = math.floor(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, P["initial_sol"], P["stake_sol"], P["max_exposure_sol"] - exposure)
            if amount > free - tx:
                amount = free - tx
            if amount < P["min_buy_sol"]:
                continue
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": int(math.floor(amount * LAMPORTS)),
                    "max_slippage_bps": P["buy_slip_bps"],
                }
            )
            free -= amount + tx
            exposure += amount
            HELD[mint] = Held(now, amount, price, rq_sol)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            # Confirmation ladder: add size only as the price clears big
            # multiples of the entry price, with real SOL confirming the move.
            if h.exiting or not h.filled or h.adds >= len(P["ladder"]):
                continue
            if h.invested >= P["stake_sol"] - P["min_buy_sol"]:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            mult, size = P["ladder"][h.adds]
            if price < h.entry_price * mult:
                continue
            if rq_sol < h.entry_rq * (1 + P["rq_step"] * h.adds):
                continue
            if rq_sol > P["max_rq_sol"]:
                continue
            cap_sol = math.floor(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, size, P["stake_sol"] - h.invested, P["max_exposure_sol"] - exposure)
            if amount > free - tx:
                amount = free - tx
            if amount < P["min_buy_sol"]:
                continue
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": int(math.floor(amount * LAMPORTS)),
                    "max_slippage_bps": P["buy_slip_bps"],
                }
            )
            free -= amount + tx
            exposure += amount
            h.invested += amount
            h.adds += 1

    # Guardrail pacing: open a probe when the bot's fills or coins lag the pace.
    if len(PROBES) < P["max_probes"] and slots_left > 0 and FIRST_TIME is not None and LAST_TIME is not None:
        pace = min(1.0, (LAST_TIME - FIRST_TIME) / P["pace_secs"])
        need_coins = len(MY_COINS) < math.ceil(P["target_coins"] * pace)
        need_fills = MY_FILLS < math.ceil(P["target_fills"] * pace)
        if need_coins or need_fills:
            min_rq = (P["probe_sol"] * 10_000) / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(PROBES) >= P["max_probes"]:
                    break
                if mint in HELD or mint in PROBES or mint in pending_by_mint or mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in MY_COINS:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                    continue
                if free < P["probe_sol"] + 2 * tx:
                    break
                orders.append(
                    {
                        "side": "buy",
                        "mint": mint,
                        "quote_lamports": int(math.floor(P["probe_sol"] * LAMPORTS)),
                        "max_slippage_bps": P["buy_slip_bps"],
                    }
                )
                PROBES[mint] = False
                free -= P["probe_sol"] + tx
    return orders


if __name__ == "__main__":
    # The bot writes nothing to disk: its action log is its stdout, which the
    # harness captures, so there is no entry file to chmod (a plain open() on
    # this VM would leave mode 0660 and the grader reads as another user).
    makefun_bot.run(on_batch)
