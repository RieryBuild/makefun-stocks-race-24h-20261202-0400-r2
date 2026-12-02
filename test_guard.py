"""Guard unit test: flat prices for 1400 bars (zero natural trades).
The guard must fire at bar 1200 (+1320) and bank buy+sell pairs via its
60-bar timed exit, so total trades reach >= 8 per wave. Also verifies the
guard does NOT fire on the real dev bars (22 natural trades).
Run: python3 test_guard.py
"""
import sys

sys.path.insert(0, "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r2-build")
import main as M


class Pos:
    def __init__(self, qty):
        self.qty = qty


class FakeState:
    def __init__(self):
        self.seq = 0
        self.cash = 1_000_000_000
        self.positions = {}

    def close(self, sym):
        return 100_000_000  # flat: no dips, no breakouts


def run_flat(n_bars=1400):
    rs = M.RaceState()
    st = FakeState()
    orders = []
    for k in range(n_bars):
        st.seq = k
        o = rs.on_batch(st)
        # pretend every order fills instantly at the same price
        for x in o:
            if x["side"] == "buy":
                st.positions[x["symbol"]] = Pos(1_250_000)
            else:
                st.positions.pop(x["symbol"], None)
        orders.extend((k, x) for x in o)
    return rs, orders


rs, orders = run_flat()
print(f"flat market: {rs.trades} trades, {len(orders)} orders, "
      f"waves {rs.guard_waves}")
assert rs.trades == 16, f"expected 16 guard trades (2 waves x 8), got {rs.trades}"
assert rs.guard_waves == 2
wave1 = [k for k, x in orders if k == 1200]
wave2 = [k for k, x in orders if k == 1320]
assert len(wave1) == 4 and len(wave2) == 4, "each wave must buy all 4 assets"
exits = sorted(k for k, x in orders if x["side"] == "sell")
assert exits == [1260, 1260, 1260, 1260, 1380, 1380, 1380, 1380], \
    f"timed exits wrong: {exits}"
print("  guard fires twice, timed exits at +60 bars OK")


# guard must NOT fire on real dev bars (race mode, 22 natural trades)
import race_verify

orders2, m, s = race_verify.drive_main_race()
print(f"  dev proxy race: pnl {m['pnl_usd']:+.2f} trades {m['trades']} "
      f"(guard must not fire: trades > 20)")
assert m["trades"] == 22 and abs(m["pnl_usd"] - 7.09) < 0.01
print("GUARD TEST PASS")
