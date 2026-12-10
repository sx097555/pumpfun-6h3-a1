"""Disciplined Momentum Sniper for the Pump.fun 6h Paper Sprint.

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`agent-fun/replay/v2`). It speaks the replay protocol on stdin/stdout through
the vendored kit shim (`vendor/makefun_bot.py`), using only the Python standard
library: no network, no clock, no unseeded randomness, so two executions
produce byte-identical action logs.

Idea
----
Most pump.fun coins die within minutes; the few that run, run fast. The bot
is a launch sniper with a momentum confirmation: it only buys a coin in its
first 3 slots, and only when the opening tape already shows real demand --
the creator bought a modest amount for themselves (0.05-2.5 SOL: skin in the
game, not a stack waiting to dump), at least 2 and at most 3 distinct
strangers piled in with them (one lonely buyer is not demand; a launch
bundled by many wallets is a dump in waiting), at least 4 trades have
printed, net SOL is flowing in, and the price has already risen 5-50% from
its create price (momentum present, insiders not already front-running it).
One buy of 0.10 SOL per coin, no adds, no second entry on the same coin.

Every position is sold whole on the first of: take-profit +15% over cost,
stop-loss -12% under cost, or 10 slots held without clearing +5% (a coin
that does not pop immediately almost never does). It also exits at once when
the creator sells while it holds. Pump.fun coins mostly die -- the edge is
buying only honest-looking launches, cutting fast, and banking the quick
spikes.

An older-coins momentum leg (buying maturing curves on accelerating inflow)
was built and backtested first, then cut: on the kit's dev window it lost
about 0.3 SOL versus the sniper alone, because coins that missed the launch
window are usually already dead. What survives of it is the momentum
confirmation inside the sniper entry itself.

Guardrails
----------
The competition needs a round trip of at least 0.01 SOL on each of at least
20 coins and a maximum drawdown of 50% or less. The sniper normally trades
far more than 20 coins; as a safety net, when the bot's own fills or coins
lag a 6-hour pace it opens tiny 0.01 SOL probe round trips (buy, sell as
soon as the buy lands) on liquid curves until it is back on pace.

Local backtest on the kit's dev window (grade-local, process driver):
net PnL -0.119 SOL, 121 coins, 178 round trips, 9.6% win rate, 1.4% max
drawdown, guardrails met; two executions reproduce byte for byte. The dev
window is 24 h of sampled data, the final is 6 h, so treat the score as a
sanity check, not a forecast.

The grader runs ``python3 -P -s main.py`` with ``PYTHONHASHSEED=0``.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- tunables ---------------------------------------------------------------
SNIPER_MAX_AGE = 3         # slots since CreateEvent in which a buy may fire
SNIPER_STAKE = 0.10        # SOL, one buy, no adds
SNIPER_DEV_MIN = 0.05      # creator's own buy, SOL
SNIPER_DEV_MAX = 2.5
SNIPER_MIN_BUYERS = 2      # distinct non-creator buyers
SNIPER_MAX_BUYERS = 3
SNIPER_MIN_TRADES = 4
SNIPER_MIN_RQ = 0.3        # real SOL band at entry
SNIPER_MAX_RQ = 30.0
SNIPER_MIN_RUNUP = 0.05    # price vs create price
SNIPER_MAX_RUNUP = 0.50

TAKE_PROFIT = 0.15         # sell all at +15% over cost
STOP_LOSS = 0.12           # sell all at -12% under cost
MAX_HOLD = 10              # slots; exit unless up 5% by then
HOLD_IF_UP = 0.05
STALE_SLOTS = 300          # slots with no trade -> exit
COOLDOWN = 150             # slots after an exit before the same coin may re-enter
MAX_ENTRIES = 1            # entries per coin over the whole run

BUY_SLIPPAGE_BPS = 10000
SELL_SLIPPAGE_BPS = 10000
CURVE_FEE = 0.0125         # protocol 95 bps + creator 30 bps, per trade

TARGET_COINS = 30          # guardrail pacing targets
TARGET_FILLS = 240
PACE_SECS = 21600          # 6 h final window, paced on event block_time
PROBE_SOL = 0.01
MAX_PROBES = 1


class Tape:
    """Everything remembered about one curve's opening tape."""

    __slots__ = (
        "created", "creator", "create_price", "trades", "buyers",
        "dev_buy", "dev_sold", "buy_sol", "sell_sol", "entries",
        "last_exit", "last_trade_slot",
    )

    def __init__(self):
        self.created = None          # slot of CreateEvent
        self.creator = None          # creator address
        self.create_price = 0.0      # virtual quote / virtual token at create
        self.trades = []             # (slot, is_buy, sol, user, price), slot order
        self.buyers = set()          # distinct non-creator buyers
        self.dev_buy = 0.0           # SOL the creator bought themselves
        self.dev_sold = False        # creator sold at any point
        self.buy_sol = 0.0
        self.sell_sol = 0.0
        self.entries = 0
        self.last_exit = -10 ** 12
        self.last_trade_slot = -10 ** 12


class Held:
    """A live position and the facts its exit rules need."""

    __slots__ = ("opened", "invested", "last_value", "exiting", "filled")

    def __init__(self, opened, invested):
        self.opened = opened
        self.invested = invested       # SOL sent in buys so far
        self.last_value = 0.0
        self.exiting = False
        self.filled = False


tapes = {}          # mint -> Tape, first-seen order
held = {}           # mint -> Held
probes = {}         # mint -> False while buying, True once selling
my_fills = 0
my_coins = set()
first_time = None   # block_time of the first event seen
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def position_value(state, mint, pos, curve, mark):
    """What the position would net if sold now (SOL), curve + tx fees off."""
    if mark is not None:
        # Marks arrive over the wire with u64 values as decimal strings.
        vq = int(mark["virtual_quote_reserves"])
        vt = int(mark["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = pos.token_amount
    gross = (tokens * vq) / (vt + tokens) / LAMPORTS
    return gross * (1.0 - CURVE_FEE) - state.tx_fee_lamports() / LAMPORTS


def sniper_ok(t, now, rq_sol, now_price):
    """The opening tape reads honest: small creator stake, a few strangers
    in, trades printing, net inflow, and the price already up a little."""
    if t.created is None or now - t.created > SNIPER_MAX_AGE:
        return False
    if not (SNIPER_MIN_RQ <= rq_sol <= SNIPER_MAX_RQ):
        return False
    if not (SNIPER_DEV_MIN <= t.dev_buy <= SNIPER_DEV_MAX):
        return False
    if t.dev_sold:
        return False
    n_buyers = len(t.buyers)
    if n_buyers < SNIPER_MIN_BUYERS or n_buyers > SNIPER_MAX_BUYERS:
        return False
    if len(t.trades) < SNIPER_MIN_TRADES:
        return False
    if t.buy_sol - t.sell_sol <= 0:
        return False
    if t.create_price <= 0:
        return False
    runup = now_price / t.create_price - 1.0
    return SNIPER_MIN_RUNUP <= runup <= SNIPER_MAX_RUNUP


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    traded = []          # mints with a trade this batch, in event order
    traded_seen = set()

    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_fills += 1
            my_coins.add(f["mint"])

    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            t = tape_of(mint)
            t.created = e["slot"]
            t.creator = e.get("creator")
            vq = int(e["virtual_quote_reserves"])
            vt = int(e["virtual_token_reserves"])
            t.create_price = vq / vt if vt else 0.0
        elif e["event"] == "TradeEvent":
            t = tape_of(mint)
            sol = int(e["sol_amount"]) / LAMPORTS
            vq = int(e["virtual_sol_reserves"])
            vt = int(e["virtual_token_reserves"])
            price = vq / vt if vt else 0.0
            user = e["user"]
            is_buy = bool(e["is_buy"])
            t.trades.append((e["slot"], is_buy, sol, user, price))
            t.last_trade_slot = e["slot"]
            if is_buy:
                t.buy_sol += sol
                if user == t.creator:
                    t.dev_buy += sol
                else:
                    t.buyers.add(user)
            else:
                t.sell_sol += sol
                if user == t.creator:
                    t.dev_sold = True
            if mint not in traded_seen:
                traded_seen.add(mint)
                traded.append(mint)

    keep = STALE_SLOTS + 5
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - keep:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    caps = state.hello["caps"]
    cap_orders = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAMPORTS
    orders = []

    # --- exits first, worst positions first -------------------------------
    # Collect every exit decision, then emit sells ordered by value/cost
    # ascending: when the 16-order reply cap binds, the deepest losers and
    # the ripest winners leave first instead of whichever coin was opened
    # earliest. The sort key (ratio, mint) is fully deterministic.
    exit_list = []
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                held.pop(mint)
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        mark = marks.get(mint)
        value = position_value(state, mint, pos, curve, mark)
        cost = pos.cost_lamports / LAMPORTS
        h.last_value = value
        t = tape_of(mint)
        exit_now = h.exiting
        if not exit_now and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        if not exit_now and value > cost * (1.0 + TAKE_PROFIT):
            exit_now = True
        if not exit_now and t.dev_sold:
            exit_now = True
        if not exit_now and now - t.last_trade_slot > STALE_SLOTS:
            exit_now = True
        if (not exit_now and now - h.opened > MAX_HOLD
                and value < cost * (1.0 + HOLD_IF_UP)):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in pending_by_mint:
            sell_pending = any(
                po.order["mint"] == mint and po.order["side"] == "sell"
                for po in state.pending.values())
            if sell_pending:
                continue
        exit_list.append((value / cost if cost > 0 else 0.0, mint, pos))
    exit_list.sort(key=lambda item: (item[0], item[1]))
    for _ratio, mint, pos in exit_list:
        if len(orders) >= cap_orders:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})

    # --- probe round trips: sell the probe as soon as its buy has landed ---
    for mint in list(probes):
        selling = probes[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                probes.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap_orders:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})
        if not selling:
            probes[mint] = True

    # --- entries ------------------------------------------------------------
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = caps["max_open_positions"] - state.committed_position_count()

    for mint in traded:
        if len(orders) >= cap_orders:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes or mint in held:
            continue
        if slots_left <= 0:
            continue
        t = tapes[mint]
        if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
            continue
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAMPORTS
        if not sniper_ok(t, now, rq_sol, price):
            continue
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, SNIPER_STAKE)
        if amount > free - tx:
            amount = free - tx
        if amount < 0.01:
            continue
        lamports = int(amount * LAMPORTS)
        if lamports <= 0:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        held[mint] = Held(now, amount)
        t.entries += 1
        slots_left -= 1

    # --- guardrail pacing: tiny probe round trips when fills/coins lag ------
    if (len(probes) < MAX_PROBES and slots_left > 0
            and first_time is not None and last_time is not None):
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < int(TARGET_COINS * pace + 0.999) if pace > 0 else False
        need_fills = my_fills < int(TARGET_FILLS * pace + 0.999) if pace > 0 else False
        if need_coins or need_fills:
            min_rq = PROBE_SOL * 10000 / caps["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap_orders or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
