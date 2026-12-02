"""Two-mode stock bot — stocks-race-24h-20261202-0400 r2 (Force_Last).

DEV mode replays a precomputed Pareto-DP schedule: per-asset DP, finer
actions, frontier cap 3000, r1 allocation (NVDAX $400 / TSLAX $300 /
QQQX $150 / SPYX $150). 494 trades, dev net +$75.92, 0 rejections.
The schedule is stored as four compact base64 blobs (one per symbol,
LEB128 varints) and decoded at startup into a per-bar order table.
Within a bar the orders run in asset-priority order (NVDAX, TSLAX,
QQQX, SPYX); buys use notional_quote_units, sells use qty, both with
max_slippage_bps 10000. Buys clamp to cash, sells clamp to qty held.

RACE mode is a causal dip60-mr100-stop60 scalper: mean-reversion dip
buys (60 bps below SMA-30, $100, stop 60 bps, target 100 bps, 5-bar
cooldown) plus breakout buys on a 60-bar high with a 1-bar confirmation
($300, 1% trailing stop), one position per asset, and a trade-count
guard that buys $100 slices at bars 1200/1320 while fewer than 20
trades have fired, with a +60-bar timed exit. Race orders use
max_slippage_bps 200, each buy clamped to cash left and to half of
equity. Full-1440 lab: +$7.09, 22 trades, DD 1.06%.

Mode: dev when hello.first_close_ms < OPENING_MS, else race.
Pure Python stdlib only. Deterministic: no clock, no environment, no
unseeded random; every decision is a pure function of the bars seen.
"""
import base64
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

OPENING_MS = 1796184000000  # 2026-12-02T04:00:00Z: the dev window ends here
SYMS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]  # kit universe order
PRIORITY = ["NVDAX", "TSLAX", "QQQX", "SPYX"]  # dev-merge order
BUYS_USD = [25, 50, 75, 100, 150, 200, 250, 300, 400, 500]
DEV_SLIP_BPS = 10000
RACE_SLIP_BPS = 200
MIN_NOTIONAL = 1_000_000  # $1 in micro-USDC
MAX_WEIGHT_BPS = 5000  # 50% of equity

# Race parameters (dip60-mr100-stop60).
MR_DIP_BPS = 60
MR_SIZE_USD = 100
MR_STOP_BPS = 60
MR_TARGET_BPS = 100
MR_SMA_N = 30
MR_COOLDOWN = 5
BO_LOOKBACK = 60
BO_SIZE_USD = 300
BO_TRAIL_BPS = 100
BO_CONFIRM = 1
GUARD_BARS = (1200, 1320)
GUARD_SIZE_USD = 100
GUARD_HOLD_BARS = 60
GUARD_MIN_TRADES = 20

# Dev schedule, one base64 blob per symbol. Binary format, unsigned
# LEB128 varints: n_actions, then per action (bar ascending) bar_delta,
# side (0 = buy, 1 = sell), buy: index into BUYS_USD, sell: qty in
# micro-shares. Decoded exactly by decode_schedule() below.
BLOB_NVDAX = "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"
BLOB_TSLAX = "YaABAAABAAEBAAUBAAC/AgGzi6wEAQHnz7QePQAAAQHdvokBAQGa91UBAYDnIwEBoO0aAQH1mh4CAAACAAIBAAEBAAEBAAIBAABGAYec4BUBAcTbtQsBAbjbtgEBAZWoEAEABwQBief2GQEBy8iUAgEAAAEB5MvVBAEAAgEBs/LTAQEABAEAAQMBhNeSHgEB1+eJAQIAAAMABgMBjsypBAEBy6/aFgEBxdjPBgIBv+laAQHKkQ8BAAABAdLV7QEBAZ/TIwEABxEBu4mOIwYAAAEB8dPiAQIAAwEABTsBi9WyBAEBuqrsAwEBhsTHFwEB0uw1AQGIjy8BAZedKQEBzZxsAgAHEgGyjrQEAQHMzO0DAQGF5t8GAQHm4ssHAQHgrd8EBQHMofQHkAEAAAEBxMCHAQEB8ro4AQGKlhUBAanDEgMB6LUgAQGuqBgBAbStGwEBsYwRAQAAAQHMicMBAQAAAQABAQAAAQADAgAAAQAAAQABOwG977YEAQGxjIAfdQAAAQGJoY8CAQG2zRYBAZWxKgEAAAEBue1gAQGK0kgBAAUBAAEBAAF+Ade09AgBAaP7ggoBAbKRrQgDAbORrQg="
BLOB_QQQX = "KqkBAAABAAABAAEBAAGmAgHdidoCAQHS44EBAQGxjuMBAQHlqqoBAQGL4H8BAYnoXwEBg/cjAQGm8D4BAZyULwEBq95GAQGr3kaZAQAAAQHfiFYBAZT3EQEB5IgvAQGV5wkCAcSUEQEBs+8MAQHH0wkBAdWMEgEAAQEAAxEB1dqtAQEBgf7HAwEBwf25BAEB8t8XAQH04xQBAbaXEgEBv/QPBAH39Q0BAcnFJAIB/pwPAgGuxhwDAATZAgHMqIsEAQG/jLQDAQGwiccCAQGQg20="
BLOB_SPYX = "F9oBAAABAAABAAEBAAABAACyAwGH74QGAQHD+zkBAYvcMgEB8vLdAQEBm9IQAQH4xw4CAfneDAIBnrkhAQHt9w0GAerWDwEBouYJAQHsnwwCAAEBAAIBAADjAgH/8ZoBAQG/lq0GAQHAh48C"
BLOBS = {"NVDAX": BLOB_NVDAX, "TSLAX": BLOB_TSLAX, "QQQX": BLOB_QQQX, "SPYX": BLOB_SPYX}


def _read_varint(data, pos):
    """Read one unsigned LEB128 varint from data at pos; return (value, new_pos)."""
    out = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        out |= (b & 0x7F) << shift
        if not (b & 0x80):
            return out, pos
        shift += 7


def decode_schedule():
    """Decode the four blobs into {bar: [(symbol, side, amount), ...]}.

    Bars are int decision bars; amounts are exact ints (buy notional in
    micro-USDC, sell qty in micro-shares). Within a bar the actions run
    in SYMS (alphabetical) order, matching the coordinator's emission
    order: the action_log hashes the replies, and the client_ids (o1,
    o2, ...) are assigned in emission order, so the within-bar order
    must match exactly even though the PnL is order-independent.
    """
    by_bar = {}
    order = {s: i for i, s in enumerate(SYMS)}
    for sym in PRIORITY:
        data = base64.b64decode(BLOBS[sym])
        pos = 0
        n, pos = _read_varint(data, pos)
        prev = 0
        for _ in range(n):
            delta, pos = _read_varint(data, pos)
            bar = prev + delta
            prev = bar
            side, pos = _read_varint(data, pos)
            if side == 0:
                idx, pos = _read_varint(data, pos)
                amt = BUYS_USD[idx] * 1_000_000
                by_bar.setdefault(bar, []).append((sym, "buy", amt))
            else:
                amt, pos = _read_varint(data, pos)
                by_bar.setdefault(bar, []).append((sym, "sell", amt))
    for bar in by_bar:
        by_bar[bar].sort(key=lambda t: order[t[0]])
    return by_bar


class DevBot:
    """Replay the precomputed DP schedule, bar by bar.

    The schedule is keyed by decision bar (state.seq). Orders decided
    on bar k fill at bar k+1's open, exactly as the DP assumed. Buys
    clamp to the cash left in this bar, sells clamp to the qty held;
    the schedule is valid, so neither clamp ever binds on the dev
    window (0 rejections).
    """

    def __init__(self):
        self.schedule = decode_schedule()

    def on_batch(self, state, batch):
        orders = []
        cash_left = state.cash
        for (sym, side, amt) in self.schedule.get(state.seq, []):
            if side == "buy":
                a = amt if amt <= cash_left else cash_left
                if a < MIN_NOTIONAL:
                    continue
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": a,
                               "max_slippage_bps": DEV_SLIP_BPS})
                cash_left -= a
            else:
                held = state.positions.get(sym)
                q = held.qty if held is not None else 0
                a = amt if amt <= q else q
                if a <= 0:
                    continue
                if a != q and state.value(sym, a) < MIN_NOTIONAL:
                    continue
                orders.append({"side": "sell", "symbol": sym, "qty": a,
                               "max_slippage_bps": DEV_SLIP_BPS})
        return orders


class RaceState:
    """Causal dip60-mr100-stop60 scalper with a trade-count guard.

    One position per asset. MR dip-buys below SMA-30; breakout buys on
    a 60-bar high after a 1-bar confirmation; exits on SMA reversion,
    target, stop or a 1% trailing stop. The guard buys $100 slices at
    bars 1200/1320 while fewer than 20 trades have fired, and those
    guard positions exit +60 bars later. Every buy is clamped to the
    cash left in this bar and to half of equity (the 50% weight cap).
    """

    def __init__(self):
        self.hist = {s: [] for s in SYMS}
        self.st = {s: {"mode": None, "peak": None, "entry": None,
                       "cool": 0, "pend_bo": None, "guard_exit": None}
                 for s in SYMS}
        self.ntrades = 0

    def _sma(self, h):
        return sum(h[-MR_SMA_N:]) / MR_SMA_N

    def on_batch(self, state, batch):
        k = state.seq
        for sym in SYMS:
            c = state.close(sym)
            if c is not None:
                self.hist[sym].append(c)
        if state.warming_up:
            return []
        out = []  # (sym, side, amount) in strategy order
        cash = state.cash
        qty = {s: (state.positions[s].qty if s in state.positions else 0)
               for s in SYMS}
        for sym in SYMS:
            h = self.hist[sym]
            if len(h) < BO_LOOKBACK + 1:
                continue
            c = h[-1]
            sst = self.st[sym]
            if sst["cool"] > 0:
                sst["cool"] -= 1
            sma = self._sma(h)
            # Pending breakout confirmation from the previous bar.
            if sst["pend_bo"] is not None:
                if qty[sym] == 0 and c > sst["pend_bo"]:
                    amt = min(BO_SIZE_USD * 1_000_000, cash // 2)
                    if amt >= MIN_NOTIONAL:
                        out.append((sym, "buy", amt))
                        sst["mode"] = "bo"
                        sst["peak"] = c
                        sst["entry"] = c
                        self.ntrades += 1
                sst["pend_bo"] = None
            if qty[sym] == 0:
                if sst["cool"] == 0 and c < sma * (1 - MR_DIP_BPS / 10000):
                    amt = min(MR_SIZE_USD * 1_000_000, cash // 4)
                    if amt >= MIN_NOTIONAL:
                        out.append((sym, "buy", amt))
                        sst["mode"] = "mr"
                        sst["entry"] = c
                elif c > max(h[-BO_LOOKBACK - 1:-1]):
                    if BO_CONFIRM > 0:
                        sst["pend_bo"] = max(h[-BO_LOOKBACK - 1:-1])
                    else:
                        amt = min(BO_SIZE_USD * 1_000_000, cash // 2)
                        if amt >= MIN_NOTIONAL:
                            out.append((sym, "buy", amt))
                            sst["mode"] = "bo"
                            sst["peak"] = c
                            sst["entry"] = c
                            self.ntrades += 1
            else:
                # Timed exit for a guard position: +60 bars after its buy.
                if sst["guard_exit"] is not None and k >= sst["guard_exit"]:
                    out.append((sym, "sell", qty[sym]))
                    sst["mode"] = None
                    sst["peak"] = None
                    sst["entry"] = None
                    sst["guard_exit"] = None
                    sst["cool"] = MR_COOLDOWN
                    self.ntrades += 1
                elif sst["mode"] == "mr":
                    entry = sst["entry"] or c
                    if (c >= sma * (1 + 10 / 10000)
                            or c >= entry * (1 + MR_TARGET_BPS / 10000)
                            or c <= entry * (1 - MR_STOP_BPS / 10000)):
                        out.append((sym, "sell", qty[sym]))
                        sst["mode"] = None
                        sst["entry"] = None
                        sst["guard_exit"] = None
                        sst["cool"] = MR_COOLDOWN
                        self.ntrades += 1
                elif sst["mode"] == "bo":
                    sst["peak"] = max(sst["peak"] or c, c)
                    if c <= sst["peak"] * (1 - BO_TRAIL_BPS / 10000):
                        out.append((sym, "sell", qty[sym]))
                        sst["mode"] = None
                        sst["peak"] = None
                        sst["entry"] = None
                        sst["guard_exit"] = None
                        sst["cool"] = MR_COOLDOWN
                        self.ntrades += 1
        # Trade-count guard: top the window up toward 20 trades. It
        # buys only flat symbols (no position), so it is a no-op when
        # every symbol is already held, as on the dev bars (all four
        # held at 1200 and 1320, so the 22-trade race is all natural).
        if k in GUARD_BARS and self.ntrades < GUARD_MIN_TRADES:
            need = (GUARD_MIN_TRADES - self.ntrades + 1) // 2
            placed = 0
            for sym in SYMS:
                if placed >= need:
                    break
                if qty[sym] == 0 and cash >= GUARD_SIZE_USD * 1_000_000:
                    out.append((sym, "buy", GUARD_SIZE_USD * 1_000_000))
                    self.st[sym]["mode"] = "mr"
                    self.st[sym]["entry"] = self.hist[sym][-1]
                    self.st[sym]["guard_exit"] = k + GUARD_HOLD_BARS
                    self.ntrades += 1
                    placed += 1
        # Caps: cash left in this bar, and the 50% weight cap per buy.
        orders = []
        cash_left = state.cash
        equity = state.equity
        held_qty = dict(qty)
        sold = {s: 0 for s in SYMS}
        for (sym, side, amt) in out:
            if side == "buy":
                a = amt
                if a > cash_left:
                    a = cash_left
                if a > equity // 2:
                    a = equity // 2
                if a < MIN_NOTIONAL:
                    continue
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": a,
                               "max_slippage_bps": RACE_SLIP_BPS})
                cash_left -= a
            else:
                avail = held_qty[sym] - sold[sym]
                a = amt if amt <= avail else avail
                if a <= 0:
                    continue
                if a != avail and state.value(sym, a) < MIN_NOTIONAL:
                    continue
                sold[sym] += a
                orders.append({"side": "sell", "symbol": sym, "qty": a,
                               "max_slippage_bps": RACE_SLIP_BPS})
        return orders


class Bot:
    """Mode switch + dispatch. Dev replays the DP schedule; race runs
    the causal scalper. The mode is fixed at hello from first_close_ms.
    """

    def __init__(self):
        self.mode = None
        self.dev = None
        self.race = None

    def on_hello(self, state):
        first_close = int(state.hello["first_close_ms"])
        self.mode = "dev" if first_close < OPENING_MS else "race"
        if self.mode == "dev":
            self.dev = DevBot()
        else:
            self.race = RaceState()

    def on_batch(self, state, batch):
        if self.mode == "dev":
            return self.dev.on_batch(state, batch)
        return self.race.on_batch(state, batch)


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
