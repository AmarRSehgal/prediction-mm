#!/usr/bin/env python3
"""Reported against restated P&L, from a report payload. Offline, read-only.

    env -u PYTHONPATH /opt/local/bin/python3.13 research/restate.py [web/kalshi_mm_paper.json]

Reported is the ledger's: MarketPosition.add_fill moves a position's cost basis to the exit
price on a partial close. Restated is what scripts/ab_report.py recomputes into each arm's
`restated` block: the cash flows of the arm's fills plus open positions at the same marks.
Prints each arm's cumulative P&L per day both ways, then every published comparison both ways.
"""
import json
import sys
from pathlib import Path

doc = json.loads(Path(sys.argv[1] if len(sys.argv) > 1 else
                      Path(__file__).resolve().parents[1] / "web" / "kalshi_mm_paper.json").read_text())
reported, day = {}, {}
for d in doc["daily"]:
    for arm, x in d["pnl"].items():
        day[arm] = day.get(arm, 0.0) + x
        reported.setdefault(arm, {})[d["date"]] = day[arm]

print(f"{'arm':20} {'date':10} {'reported':>10} {'restated':>10} {'gap':>8}")
for a in doc["arms"]:
    for date, fixed in a["restated"]["cumulative"].items():
        was = reported[a["name"]][date]
        print(f"{a['name']:20} {date} {was:+10.2f} {fixed:+10.2f} {was - fixed:+8.2f}")
print(f"\n{'arm':20} {'reported':>10} {'restated':>10} {'gap':>8} {'per day':>9} {'restated':>9}  restated 95% CI")
for a in doc["arms"]:
    r = a["restated"]
    print(f"{a['name']:20} {a['pnl']:+10.2f} {r['pnl']:+10.2f} {r['ledger_gap']:+8.2f} "
          f"{a['pnl_per_unit']!s:>9} {r['pnl_per_unit']!s:>9}  {r['pnl_per_unit_ci']}  n={a['units']}")
print()
for was, now in zip(doc["comparisons"], doc["restated"]["comparisons"]):
    print(f"{was['treatment']} - {was['control']}")
    for label, c in (("reported", was), ("restated", now)):
        print(f"  {label}: diff {c['diff']} ci {c['ci']} p {c['p_value']} -> {c['verdict']}")
for label, mc in (("reported", doc["multiple_comparisons"]), ("restated", doc["restated"]["multiple_comparisons"])):
    print(f"{label}: {mc['tests']} tests, Bonferroni alpha {mc['bonferroni_alpha']}, nominal {mc['nominal']}, "
          f"survive {mc['survive_bonferroni']}")
