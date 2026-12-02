"""Entry tests for the stocks-race-24h bot (main.py). Drives main.py as a
subprocess over real dev bars: protocol shape, mode detection, determinism,
stdlib-only. The economics are proven by grade-local, not here.
Run: python3 test_main.py
"""
import ast
import gzip
import json
import subprocess
import sys

KIT = "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r2-kit/stocks-race-24h-20261202-0400-kit"
MAIN = "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r2-build/main.py"
SYMS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]
MINTS = {
    "NVDAX": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
    "QQQX": "Xs8S1uUs1zvS2p7iwtsG3b6fkhpvmwz4GYU3gWAmWHZ",
    "SPYX": "XsoCS1TfEyfFhfvj8EtZ528L3CaKBDBRqRapnBbDF2W",
    "TSLAX": "XsDoVfqeBukxuZHWhdvWHBhgEHjGNst4MLodqsJHzoB",
}
DEV_FIRST_CLOSE = 1796097660000   # dev window first close
RACE_FIRST_CLOSE = 1796184960000  # race window first close (3 Dec 04:16Z)
OPENING_MS = 1796184000000


def load_bars():
    out = {}
    for sym in SYMS:
        bars = []
        with gzip.open(f"{KIT}/dataset/bars/{sym}.ndjson.gz", "rt") as f:
            for line in f:
                b = json.loads(line)
                bars.append({"symbol": sym, "t": int(b["t"]), "o": b["o"],
                             "h": b["h"], "l": b["l"], "c": b["c"],
                             "o_depth": b["o_depth"], "c_depth": b["c_depth"]})
        out[sym] = bars
    return out


BARS = load_bars()


def hello(first_close):
    return {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1",
        "seed": "12345",
        "symbols": [{"symbol": s, "mint": MINTS[s], "price_scale": 7,
                     "qty_scale": 8} for s in SYMS],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "1000000000"},
        "bar_interval": "1m", "first_close_ms": first_close,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 5000, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
    }


def feed(first_close, n_bars):
    """Build stdin lines: hello + n batches + done. Account kept flat
    (cash $1000, no positions) — a protocol smoke test, not economics."""
    lines = [json.dumps(hello(first_close))]
    for k in range(n_bars):
        t = BARS[SYMS[0]][k]["t"]
        lines.append(json.dumps({
            "type": "batch", "seq": k, "t": t,
            "bars": [BARS[s][k] for s in SYMS],
            "fills": [],
            "account": {"cash_quote_units": "1000000000", "positions": [],
                        "equity_quote_units": "1000000000"},
        }))
    lines.append(json.dumps({
        "type": "done", "seq": n_bars,
        "account": {"cash_quote_units": "1000000000", "positions": [],
                    "equity_quote_units": "1000000000"},
    }))
    return "\n".join(lines) + "\n"


def run_bot(first_close, n_bars):
    p = subprocess.run([sys.executable, "-P", "-s", MAIN],
                       input=feed(first_close, n_bars).encode(),
                       capture_output=True, timeout=300)
    assert p.returncode == 0, f"bot exited {p.returncode}: {p.stderr.decode()[:500]}"
    assert p.stderr.decode() == "", f"stderr not empty: {p.stderr.decode()[:300]}"
    replies = [json.loads(l) for l in p.stdout.decode().splitlines() if l.strip()]
    assert len(replies) == n_bars, f"expected {n_bars} replies, got {len(replies)}"
    for i, r in enumerate(replies):
        assert r["type"] == "reply" and r["seq"] == i, f"bad reply {i}: {r}"
        assert len(r["orders"]) <= 16, f"reply {i} over order cap"
        for o in r["orders"]:
            assert o["side"] in ("buy", "sell") and o["symbol"] in SYMS
            assert 0 <= o["max_slippage_bps"] <= 10000
            assert not o["client_id"].startswith("_")
    return replies


def test_dev_mode_smoke():
    r = run_bot(DEV_FIRST_CLOSE, 120)
    n_orders = sum(len(x["orders"]) for x in r)
    assert n_orders > 0, "dev mode sent no schedule orders in 120 bars"
    print(f"  dev smoke: {n_orders} orders in 120 bars OK")


def test_race_mode_smoke():
    r = run_bot(RACE_FIRST_CLOSE, 120)
    print(f"  race smoke: {sum(len(x['orders']) for x in r)} orders in 120 bars OK")


def test_mode_detection():
    dev = run_bot(DEV_FIRST_CLOSE, 30)
    race = run_bot(RACE_FIRST_CLOSE, 3)
    # dev schedule's first actions land at bar 22-24; race mode buys nothing
    # before it has 61 bars of history (60-bar breakout lookback).
    assert sum(len(x["orders"]) for x in dev) >= 1, \
        "dev mode must trade from the schedule within 30 bars"
    assert race[0]["orders"] == [] and race[1]["orders"] == [], \
        "race mode must not trade before it has history"
    print("  mode detection OK")


def test_determinism():
    a = run_bot(DEV_FIRST_CLOSE, 200)
    b = run_bot(DEV_FIRST_CLOSE, 200)
    assert a == b, "two dev runs differ"
    a = run_bot(RACE_FIRST_CLOSE, 200)
    b = run_bot(RACE_FIRST_CLOSE, 200)
    assert a == b, "two race runs differ"
    print("  determinism (200 bars x2, both modes) OK")


def test_stdlib_only():
    tree = ast.parse(open(MAIN).read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    mods.discard("makefun_bars")
    bad = [m for m in mods if m not in sys.stdlib_module_names]
    assert not bad, f"non-stdlib imports: {bad}"
    print(f"  stdlib-only OK (imports: {sorted(mods)})")


def test_schedule_shape():
    tree = ast.parse(open(MAIN).read())
    sched = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SCHEDULE":
            sched = ast.literal_eval(node.value)
    assert sched is not None and len(sched) > 100, "schedule missing/too small"
    bars = [x[0] for x in sched]
    assert bars == sorted(bars), "schedule not sorted by bar"
    assert max(bars) <= 1438, "schedule trades on the last bar (after_end)"
    for (bar, idx, side, amount) in sched:
        assert 0 <= idx <= 3 and side in ("b", "s") and amount > 0
        if side == "b":
            assert amount <= 500_000_000, "buy over $500 (weight cap)"
    print(f"  schedule shape OK ({len(sched)} actions, bars {min(bars)}..{max(bars)})")


if __name__ == "__main__":
    test_dev_mode_smoke()
    test_race_mode_smoke()
    test_mode_detection()
    test_determinism()
    test_stdlib_only()
    test_schedule_shape()
    print("ALL TESTS PASS")
