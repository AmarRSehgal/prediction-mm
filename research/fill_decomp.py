#!/usr/bin/env python3
"""Spread and adverse selection by quoting tactic and by quote age at fill, from the v2 base
arms' fills.jsonl. Offline, read-only.

    env -u PYTHONPATH /opt/local/bin/python3.13 research/fill_decomp.py [research/data/ab]

Per contract, as in scripts/ab_report.flow: spread = side x (mid at fill - price), adverse =
the mid's move by the 60s markout (markout - spread; negative is against us). Intervals are
clustered by UTC day, since fills on one day share the same tape.
"""
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from queue_study import rows

ARMS = ("v2_crypto", "v2_niche")
H = "60"
AGES = ((0, 1), (1, 3), (3, 10), (10, 30), (30, 100), (100, math.inf))


def clustered(cells: dict[str, list[float]]) -> str:
    """Contract-weighted mean of per-day [contracts, sum] cells with a day-clustered 95% interval."""
    n, s = sum(c[0] for c in cells.values()), sum(c[1] for c in cells.values())
    m, d = s / n, len(cells)
    var = sum((c[1] - m * c[0]) ** 2 for c in cells.values()) / n ** 2 * d / (d - 1) if d > 1 else math.nan
    half = 1.96 * math.sqrt(var)
    return f"{m:+6.2f}c [{m - half:+6.2f}, {m + half:+6.2f}]"


def main(data: Path) -> None:
    for arm in ARMS:
        acc = defaultdict(lambda: (defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])))
        for f in rows(data / arm / "fills.jsonl"):
            m = f["markouts"].get(H)
            if f["mid_c"] is None or m is None:
                continue
            edge = (1 if f["side"] == "buy" else -1) * (f["mid_c"] - f["price_c"])
            day = datetime.fromtimestamp(f["t"], timezone.utc).date().isoformat()
            age = next(f"{lo:g}-{hi:g}s" for lo, hi in AGES if f["age_s"] < hi)
            for key in (("tactic", f["tactic"]), ("age", age)):
                sp, ad = acc[key]
                sp[day][0] += f["size"]
                sp[day][1] += f["size"] * edge
                ad[day][0] += f["size"]
                ad[day][1] += f["size"] * (m - edge)
        print(f"{arm}: per contract, {H}s adverse, 95% CI clustered by day")
        print(f"  {'group':18} {'contracts':>9} {'days':>4}  {'spread':24} {'adverse':24}")
        order = [("tactic", t) for t in ("improve", "join", "rest")] + [("age", f"{lo:g}-{hi:g}s") for lo, hi in AGES]
        for key in order:
            if key in acc:
                sp, ad = acc[key]
                print(f"  {key[0] + ' ' + key[1]:18} {sum(c[0] for c in sp.values()):>9} {len(sp):>4}  "
                      f"{clustered(sp):24} {clustered(ad):24}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "data" / "ab")
