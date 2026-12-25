#!/usr/bin/env python3
"""Order-placement study, step 2, from the recorded tape: tape_{crypto,niche}.jsonl holds every
print with the book it traded into, five levels a side. Offline, read-only, prints three tables.

    env -u PYTHONPATH /opt/local/bin/python3.13 research/queue_study.py [research/data/ab]

1. Fill probability by queue ahead. The recorder keeps no order log, so this is a counterfactual
   under the paper venue's own rule: one contract joins the touch behind the size shown there,
   only prints at that price advance the queue, a print through the price fills it.
2. 60s markout of the control arms' real paper fills by the size resting behind the fill price
   (worse-priced levels on our side of the book the fill's print traded into).
3. Wall persistence: a level at least WALL x its side's median size, against the other levels:
   is at least half of it still shown at the first print H seconds later.
Samples are one per ticker and side per horizon, so windows never overlap. The book is only
seen when something prints, so quiet books are under-sampled in all three.
"""
import json
import math
import statistics
import sys
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

FILL_H = 300
WALL = 3.0
GAP_S = 600      # no print anywhere for this long = the recorder was off
MIN_N = 100      # a row below this is marked thin: its interval is too wide to act on
CONTROL = {"crypto": "v2_crypto_ref", "niche": "v2_niche"}


def rows(path: Path):
    for line in path.read_text().splitlines():
        try:
            yield json.loads(line)
        except json.JSONDecodeError:      # the live recorder's last line can be half written
            continue


def wilson(k: int, n: int) -> str:
    p, z = k / n, 1.96
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return f"{p:6.1%} [{(mid - half) / (1 + z * z / n):5.1%}, {(mid + half) / (1 + z * z / n):5.1%}]"


def mean_ci(xs: list[float]) -> str:
    m = statistics.fmean(xs)
    half = 1.96 * statistics.stdev(xs) / math.sqrt(len(xs)) if len(xs) > 1 else float("nan")
    return f"{m:+6.2f}c [{m - half:+6.2f}, {m + half:+6.2f}]"


def buckets(samples: list[tuple], k: int):
    """(label, ys) for k equal-count buckets of (x, y) by x, then all of them as the baseline."""
    samples.sort(key=lambda s: s[0])
    n = len(samples)
    for i in range(k):
        part = samples[i * n // k:(i + 1) * n // k]
        if part:
            yield f"{part[0][0]:9.0f} to {part[-1][0]:9.0f}", [y for _, y in part]
    yield f"{'all':>22}", [y for _, y in samples]


def thin(n: int) -> str:
    return "  THIN" if n < MIN_N else ""


def study(data: Path, kind: str):
    tape = defaultdict(list)
    for r in rows(data / f"tape_{kind}.jsonl"):
        if r.get("bids") and r.get("asks"):
            tape[r["ticker"]].append(r)
    ts = sorted(r["t"] for prints in tape.values() for r in prints)
    if not ts:
        raise SystemExit(f"tape_{kind}.jsonl has no prints with a two-sided book")
    gaps = [(a, b) for a, b in zip(ts, ts[1:]) if b - a > GAP_S]
    ends = [a for a, _ in gaps] + [ts[-1]]
    hours = sum(e - s for s, e in zip([ts[0]] + [b for _, b in gaps], ends)) / 3600

    def recorded(t: float, h: float) -> bool:
        return ends[bisect_left(ends, t)] >= t + h

    print(f"\n== {kind}: {len(ts)} prints, {len(tape)} markets, {len(ends)} recording spans, {hours:.1f}h ==")

    fill = []
    for prints in tape.values():
        prints.sort(key=lambda r: r["t"])
        for side, key, taker in (("buy", "bids", "sell"), ("sell", "asks", "buy")):
            last = -math.inf
            for i, p in enumerate(prints):
                if p["t"] < last + FILL_H or not recorded(p["t"], FILL_H):
                    continue
                last = p["t"]
                price, ahead = p[key][0]
                done = False
                for r in prints[i + 1:]:
                    if r["t"] > p["t"] + FILL_H or done:
                        break
                    if r["taker_side"] != taker:
                        continue
                    if r["price_c"] == price:
                        ahead -= r["size"]
                    done = ahead <= -1 or (r["price_c"] < price if side == "buy" else r["price_c"] > price)
                fill.append((p[key][0][1], done))
    print(f"1. filled within {FILL_H}s of joining the touch, by queue ahead (contracts)")
    for label, ys in buckets(fill, 4):
        print(f"   {label}  n={len(ys):5d}  {wilson(sum(ys), len(ys))}{thin(len(ys))}")

    at = {(r["ticker"], r["t"]): r for prints in tape.values() for r in prints}
    behind = []
    for f in rows(data / CONTROL[kind] / "fills.jsonl"):
        p, m = at.get((f["ticker"], f["t"])), f["markouts"].get("60")
        if p is None or m is None:
            continue
        buy = f["side"] == "buy"
        behind.append((sum(s for px, s in p["bids" if buy else "asks"]
                           if (px < f["price_c"] if buy else px > f["price_c"])), m))
    print(f"2. 60s markout of {CONTROL[kind]} fills, by size resting behind the fill price")
    for label, ys in buckets(behind, 3):
        print(f"   {label}  n={len(ys):5d}  {mean_ci(ys)}{thin(len(ys))}")

    for h in (60, 300):
        kept = {"wall": [0, 0], "other": [0, 0]}
        for prints in tape.values():
            times = [r["t"] for r in prints]
            for key in ("bids", "asks"):
                last = -math.inf
                for p in prints:
                    j = bisect_left(times, p["t"] + h)
                    if p["t"] < last + h or j == len(prints) or times[j] > p["t"] + 2 * h:
                        continue
                    last = p["t"]
                    later = dict(map(tuple, prints[j][key]))
                    med = statistics.median(s for _, s in p[key])
                    for px, s in p[key]:
                        if min(later) <= px <= max(later):      # else the book moved off it: not observed
                            k = kept["wall" if s >= WALL * med else "other"]
                            k[0] += later.get(px, 0) >= s / 2
                            k[1] += 1
        print(f"3. level still shows half its size {h}s later (wall = {WALL:g}x the side's median level)")
        for name, (k, n) in kept.items():
            print(f"   {name:>22}  n={n:5d}  {wilson(k, n) if n else 'no samples'}{thin(n)}")


if __name__ == "__main__":
    data = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "data" / "ab"
    for kind in CONTROL:
        study(data, kind)
