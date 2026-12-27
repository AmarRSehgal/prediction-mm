#!/usr/bin/env python3
"""Score the Kalshi paper A/B: v1 (frozen at tag paper-ab-baseline) against v2.

    baseline   v1 exactly as it lost ~$130 in April, run from a git worktree
    v2_niche   v2 engine on v1's own universe
    v2_crypto  v2 engine on hourly BTC/ETH strikes, Binance-anchored fair value

The arms trade different markets, so the paired unit is the DAY: every run
appends each arm's total PnL (realized + mark-to-mid, net of fees) to
daily.jsonl, and day-over-day differences are compared on the same days.
Alongside that, per resolved contract and by exit path -- the table that showed
v1's losses were all in its forced exits -- and 5m / 60m markouts computed the
same way for every arm from Kalshi's 1-minute candles.

    env -u PYTHONPATH /opt/local/bin/python3.13 scripts/ab_report.py
    env -u PYTHONPATH /opt/local/bin/python3.13 scripts/ab_report.py --output web/kalshi_mm_paper.json
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pmm.config import Config
from pmm.kalshi.client import KalshiClient
from pmm.trader.position import Fill, MarketPosition, Portfolio
from pmm.v2.engine import CRYPTO, NICHE

DOWNTIME = Path.home() / "personal" / "automation" / "downtime.json"
REPORT_LOG = Path(__file__).resolve().parents[1] / "logs" / "report.log"
PHASE = 3
PHASE_STARTED = "2026-11-04"
# The machine move broke baseline (old key path) and both crypto arms (binance.com 451s US
# IPs) until 2026-11-12, while niche traded. Those days scored dead arms as $0 and paired
# niche against nothing, so per-day statistics and comparisons start here instead.
SCORED_FROM = "2026-11-12"
PHASE_RULE = ("every v2 arm quotes normally, goes reduce-only once its position could not be unwound in time "
              "(5x the time to trade it at 10% of the market's 24h volume), and rests what is left at the "
              "touch to close in the last 2 hours (niche) / 15 minutes (hourly crypto)")
PHASES = [{"phase": 1, "started": "2026-09-25", "ended": "2026-10-29",
           "change": "no aggro close; v2 rested its reducing side only where the edge curve allowed and held "
                     "the rest to resolution",
           "archive": "prediction-mm/archive/phase1/",
           "result": "No verdict: 10 of the 14 clean days needed. Running totals v1 -$25.28, v2_niche -$12.24, "
                     "v2_crypto -$44.32; v2 would have broken even at a 28bp (niche) / 41bp (crypto) maker rebate."},
          {"phase": 2, "started": "2026-10-30", "ended": "2026-11-02",
           "change": "aggro close at all times: any v2 position rested at the touch to close",
           "archive": "prediction-mm/archive/phase2/",
           "result": "Stopped after 3 scored days on its own kill criterion (negative realized PnL per resolved "
                     "contract). v1 -$1.98/day (unchanged), v2_niche -$7.72/day, v2_crypto -$41.87/day; break-even "
                     "maker rebate 87bp (niche) / 172bp (crypto)."}]
MIN_DAYS = 14
MIN_CONTRACTS = 200
BOOT = 2000
DECOMP_H = "60"   # the markout horizon that splits adverse selection from carry
ARMS = {
    "baseline": ("control", "v1 unchanged: Avellaneda-Stoikov quotes around the touch mid on niche "
                            "markets, crossing the spread to flatten before game windows and closes."),
    "v2_niche": ("treatment", "v2 engine on the same universe: edge curve around a depth-weighted mid, "
                              "never crosses, reduce-only instead of flatten, holds to resolution."),
    "v2_crypto": ("treatment", "v2 engine on hourly BTC/ETH strike ladders, fair value from Binance "
                               "anchored to the Kalshi book, exposure netted across strikes."),
}
LADDER_MS = (0, 125, 250, 375, 500)
for _k in ("crypto", "niche"):
    for _ms in LADDER_MS:
        ARMS[f"v2_{_k}_{_ms}ms"] = ("treatment", f"v2_{_k} at {_ms}ms order latency on a faster re-quote step "
                                                 "(latency ladder).")
# Book-skew arms, added 2026-12-24. Each changes one thing in an existing v2 arm and runs
# in that arm's process on the same feed, so each is compared with it, not with v1.
SKEW_CONTROL = {"v2_niche_micro": "v2_niche", "v2_crypto_bookskew": "v2_crypto_ref",
                "v2_crypto_spotskew": "v2_crypto_ref", "v2_crypto_skew": "v2_crypto_ref"}
ARMS["v2_crypto_ref"] = ("treatment", "v2_crypto again, untilted, started flat on 2026-12-24 beside the skew "
                                      "arms: v2_crypto itself hit its loss limit and is reduce-only, so this "
                                      "is the control the crypto skew arms are compared with.")
ARMS["v2_niche_micro"] = ("treatment", "v2_niche with fair value moved by the Kalshi book's microprice minus "
                                       "its mid (top three levels a side).")
ARMS["v2_crypto_bookskew"] = ("treatment", "v2_crypto with the same Kalshi-book tilt.")
ARMS["v2_crypto_spotskew"] = ("treatment", "v2_crypto priced at the spot the Binance book is leaning toward "
                                           "(imbalance of its top 20 levels).")
ARMS["v2_crypto_skew"] = ("treatment", "v2_crypto with both the Kalshi-book and the Binance-book tilt.")
ARMS = {k: (r, d + f" Phase {PHASE}: {PHASE_RULE.removeprefix('every v2 arm ')}.") if k.startswith("v2_") else (r, d)
        for k, (r, d) in ARMS.items()}
KILL = [f"A treatment whose realized expectancy per resolved contract is negative after {MIN_CONTRACTS} "
        "contracts is stopped.",
        "Any aggregate exposure breach, or a position held into a resolution rule nobody read, stops "
        "that arm until fixed.",
        "Written before the first v2 paper fill (2026-09-25), carried unchanged into phase 2 (2026-10-30); "
        "not moved after seeing results."]
CAVEATS = [
    "The four book-skew arms joined on 2026-12-24 and are compared with the v2 arm each one modifies, "
    "over the days both ran. The spot tilt's coefficient was set once from a recording and is held.",
    "Paper fills. v2's venue is stricter than v1's: v2 queues behind the size at its own price and "
    "waits 0.5s for acks and cancels; v1 queues behind the top of book and fills instantly. "
    "That bias works against v2.",
    "v1 marks open inventory at the last mid it saw; v2 holds to resolution and settles at 0 or 100.",
    f"Phase {PHASE} started every arm from flat on {PHASE_STARTED} (v1 unchanged): {PHASE_RULE}. Phases 1 and "
    "2 are archived in the repo (archive/phase1/, archive/phase2/) and are not mixed into these numbers.",
    "Days lost to the laptop sleeping are lost for every arm at once, and are excluded from the "
    "per-day statistics rather than scored as zero (automation/downtime.json).",
    f"Per-day statistics and comparisons count from {SCORED_FROM}, the first day all five arms ran: "
    f"from {PHASE_STARTED} the baseline and crypto arms were down after the machine move while niche "
    "traded. Running P&L totals still include niche's earlier days.",
]


def exit_kind(order_id: str) -> str:
    if order_id == "SETTLE":
        return "settled"
    if order_id.startswith("paper-flatten") or order_id in ("FORCE_CLOSE", "AGG_CLOSE"):
        return "crossed"
    return "passive"


def boot_ci(xs, seed=7):
    if len(xs) < 2:
        return None
    rng = random.Random(seed)
    n = len(xs)
    m = sorted(sum(xs[rng.randrange(n)] for _ in range(n)) / n for _ in range(BOOT))
    return [round(m[int(0.025 * BOOT)], 4), round(m[int(0.975 * BOOT)], 4)]


def power(diff: list[float]) -> dict:
    """What the paired sample can and cannot show, by normal approximation on the per-day
    differences: the two-sided p-value, the smallest true difference this many days would
    detect (5% two-sided, 80% power), and how many more sessions the observed one needs."""
    n = len(diff)
    sd = statistics.stdev(diff) if n >= 2 else 0.0
    if not sd:
        return {"p_value": None, "mde": None, "sessions_to_detect": None}
    mean = sum(diff) / n
    return {"p_value": round(math.erfc(abs(mean) / (sd / math.sqrt(n)) / math.sqrt(2)), 4),
            "mde": round(2.8 * sd / math.sqrt(n), 3),                 # 2.8 = z(0.975) + z(0.80)
            "sessions_to_detect": max(0, math.ceil((2.8 * sd / mean) ** 2 - n)) if mean else None}


def candles(client, ticker: str, t0: int, t1: int) -> dict[int, float]:
    """minute end ts -> mid cents, from Kalshi's 1-minute candles."""
    series = ticker.split("-", 1)[0]
    out: dict[int, float] = {}
    start = t0
    while start < t1:
        end = min(t1, start + 4000 * 60)
        try:
            r = client.get(f"/series/{series}/markets/{ticker}/candlesticks",
                           params={"start_ts": start, "end_ts": end, "period_interval": 1})
        except Exception:
            break
        for c in r.get("candlesticks") or []:
            b = float((c.get("yes_bid") or {}).get("close_dollars") or 0)
            a = float((c.get("yes_ask") or {}).get("close_dollars") or 0)
            if 0 < b < a < 1:
                out[int(c["end_period_ts"])] = (a + b) * 50
        start = end
    return out


def mid_at(series: dict[int, float], t: float) -> float | None:
    k = (int(t) // 60 + 1) * 60
    for probe in (k, k + 60, k - 60):
        if probe in series:
            return series[probe]
    return None


def report_cutoffs(log: Path) -> tuple[list[str], list[str]]:
    """(UTC time, session day) of the last scheduled report of each day, from run_report.sh's
    log. The arms are stopped before it runs, so a fill belongs to the first day whose report
    came after it. A report runs at least 6h into its machine-local day or just after that
    day's midnight, so nine hours back from UTC is the session day in any US time zone."""
    by_day = {}
    for line in log.read_text().splitlines() if log.exists() else []:
        if line.endswith("report start ==="):
            t = datetime.fromisoformat(line[4:23])
            by_day[(t - timedelta(hours=9)).date().isoformat()] = line[4:23]
    days = sorted(by_day)
    return [by_day[d] for d in days], days


def score_arm(name: str, pf_path: Path, client, with_markouts: bool, cutoffs=((), ())) -> dict:
    # Not load_portfolio: it turns a missing or unreadable file into an empty book, scored as $0.
    pf = Portfolio.from_json(json.loads(pf_path.read_text()))
    gap = defaultdict(float)     # session day -> reported minus cash-flow pnl added that day
    by_exit = defaultdict(lambda: [0, 0.0])
    closed_contracts = 0
    per_market: list[float] = []
    fills = contracts = 0
    fees = mtm = maker_notional = 0.0
    mk = defaultdict(list)
    for t, pos in pf.positions.items():
        replay = MarketPosition(ticker=t, subsector=pos.subsector)
        cash = g0 = 0.0
        for f in pos.fills:
            prev, before = replay.yes_contracts, replay.realized_pnl
            replay.add_fill(f)
            # realized + q x (mark - cost) minus cash + q x mark: the mark cancels, so the gap
            # as of any day needs no history of marks.
            cash -= ((f.price_dollars if f.side == "yes" else 1 - f.price_dollars)
                     * (replay.yes_contracts - prev) + f.fee_dollars)
            g = replay.realized_pnl - replay.yes_contracts * replay.avg_cost_dollars - cash
            i = bisect_left(cutoffs[0], f.ts[:19])
            gap[cutoffs[1][i] if i < len(cutoffs[1]) else None] += g - g0
            g0 = g
            if f.order_id != "SETTLE":
                fills += 1
                contracts += f.count
                if not f.is_taker:
                    maker_notional += f.count * f.price_dollars
            fees += f.fee_dollars
            reducing = prev != 0 and (prev > 0) != (replay.yes_contracts - prev > 0)
            if reducing:
                closed = min(abs(prev), f.count)
                k = exit_kind(f.order_id)
                by_exit[k][0] += closed
                by_exit[k][1] += replay.realized_pnl - before      # net of this fill's fee
                closed_contracts += closed
        m = pos.realized_pnl + pos.unrealized_pnl(pos.last_mid_dollars)
        mtm += pos.unrealized_pnl(pos.last_mid_dollars)
        per_market.append(m)
        if with_markouts and pos.fills:
            ts = [datetime.fromisoformat(f.ts.replace("Z", "+00:00")).timestamp() for f in pos.fills
                  if f.order_id != "SETTLE"]
            if ts:
                series = candles(client, t, int(min(ts)) - 120, int(min(max(ts) + 3700, time.time())))
                for f, tf in zip((f for f in pos.fills if f.order_id != "SETTLE"), ts):
                    s = 1 if f.action == "buy" else -1
                    for h in (300, 3600):
                        mid = mid_at(series, tf + h)
                        if mid is not None and tf + h < time.time():
                            mk[str(h)].append(s * (mid - f.price_dollars * 100))
    total = sum(per_market)
    realized = pf.realized_pnl_total()
    passive = by_exit.get("passive", [0])[0]
    exits = {k: {"contracts": v[0], "pnl": round(v[1], 2),
                 "per_contract_c": round(100 * v[1] / v[0], 2) if v[0] else None} for k, v in by_exit.items()}
    return {
        "name": name, "role": ARMS[name][0], "description": ARMS[name][1],
        "fills": fills, "size": contracts, "markets": len(pf.positions),
        "pnl": round(total, 2), "realized": round(realized, 2), "mtm": round(mtm, 2), "fees": round(fees, 2),
        "pnl_per_size_c": round(100 * total / contracts, 3) if contracts else None,
        # Analysis only, nothing trades on it: the maker rebate, in bps of the notional this
        # arm filled passively, that would bring it to zero. Negative = already profitable.
        "maker_notional": round(maker_notional, 2),
        "breakeven_rebate_bps": round(-1e4 * total / maker_notional, 1) if maker_notional else None,
        "resolved_contracts": closed_contracts,
        "realized_per_resolved_c": round(100 * sum(v[1] for v in by_exit.values()) / closed_contracts, 3)
        if closed_contracts else None,
        "passive_exit_share": round(passive / closed_contracts, 3) if closed_contracts else None,
        "exits": exits,
        "per_market_pnl_ci": boot_ci(per_market),
        "markouts_c": {h: round(sum(v) / len(v), 3) for h, v in mk.items() if v} or None,
        # pnl from the fills' cash flows plus the same marks. `pnl` above is the ledger's,
        # which MarketPosition.add_fill overstates on partial closes (README, Future work 0).
        "restated": {"pnl": round(total - sum(gap.values()), 2), "ledger_gap": round(sum(gap.values()), 2),
                     "gap_by_day": dict(gap)},
    }


def live_markouts(path: Path) -> dict | None:
    """Mean markout in cents at each horizon the engine recorded, from its own books."""
    if not path.exists():
        return None
    acc = defaultdict(list)
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        for h, v in (row.get("markouts") or {}).items():
            if v is not None:
                acc[h].append(v)
    return {h: round(sum(v) / len(v), 3) for h, v in sorted(acc.items(), key=lambda kv: int(kv[0]))} or None


def skew_markouts(data: Path, horizon: str = "60") -> list[dict]:
    """Every v2 fill's 60s markout, split by whether the book leaned WITH the fill (bought
    while it leaned up) or AGAINST it. Fills carry skew from 2026-12-24."""
    acc = defaultdict(list)
    for path in data.glob("v2_*/fills.jsonl"):
        for line in path.read_text().splitlines():
            try:
                f = json.loads(line)
            except json.JSONDecodeError:
                continue
            m = (f.get("markouts") or {}).get(horizon)
            s = 1 if f.get("side") == "buy" else -1
            for feat, x in (f.get("skew") or {}).items():
                if m is not None and x:
                    acc[(feat, "with" if s * x > 0 else "against")].append(m)
    return [{"feature": feat, "horizon_s": int(horizon),
             **{side: {"fills": len(acc[(feat, side)]),
                       "markout_c": round(sum(acc[(feat, side)]) / len(acc[(feat, side)]), 3)
                       if acc[(feat, side)] else None} for side in ("with", "against")}}
            for feat in ("book_imb3", "spot_imb20")]


def flow(path: Path, final: dict[str, float], limit: int, pnl: float) -> dict:
    """An arm's fills.jsonl as its `decomposition` (dollars), `inventory` and `fill_stats`.
    Per fill, side x (final price - fill price) splits into spread (the mid it traded at minus
    its price), adverse (that mid's move by DECOMP_H) and carry (from there to the final price:
    settlement or the last mark, in `final`). unattributed is the rest of the arm's reported
    pnl, so the four sum to it: fees, unsplit (fills with no mid or no markout at DECOMP_H) and
    ledger_gap, the reported pnl minus the cash flows of these same fills. The gap is not zero:
    MarketPosition.add_fill resets the cost basis to the exit price on a partial close.
    Inventory is |position| per market, time-weighted from its first fill to its close or the
    arm's last fill."""
    spread = carry = unsplit = fees = 0.0
    by_h = defaultdict(lambda: [0, 0, 0.0])        # horizon -> fills, contracts, dollars
    lost = size = 0
    ages = []
    paths = defaultdict(list)
    for line in path.read_text().splitlines():
        try:
            f = json.loads(line)
        except json.JSONDecodeError:
            continue
        s, q, mid, marks = (1 if f["side"] == "buy" else -1), f["size"], f["mid_c"], f["markouts"]
        size += q
        fees += f["fee"]
        ages.append(f["age_s"])
        paths[f["ticker"]].append((f["t"], f["position"], f["t"] + f["hours_to_close"] * 3600))
        total = q * s * (final[f["ticker"]] - f["price_c"]) / 100
        if mid is None or marks.get(DECOMP_H) is None:
            lost += 1
            unsplit += total
            continue
        edge = s * (mid - f["price_c"])
        spread += q * edge / 100
        carry += total - q * marks[DECOMP_H] / 100
        for h, m in marks.items():
            if m is not None:          # markout = side x (mid at h - price), so m - edge is the mid's move
                a = by_h[h]
                a[0] += 1
                a[1] += q
                a[2] += q * (m - edge) / 100
    last = max((r[0] for rows in paths.values() for r in rows), default=0.0)
    area = life = flat = full = peak = 0.0
    for rows in paths.values():
        rows.sort()
        end = min(rows[-1][2], last)
        for (t, pos, _), nxt in zip(rows, [r[0] for r in rows[1:]] + [end]):
            dt = max(min(nxt, end) - t, 0.0)
            area += abs(pos) * dt
            flat += dt * (pos == 0)
            full += dt * (abs(pos) >= limit)
            peak = max(peak, abs(pos))
        life += max(end - rows[0][0], 0.0)
    adverse = {h: {"fills": n, "dollars": round(d, 2), "per_contract_c": round(100 * d / c, 3)}
               for h, (n, c, d) in sorted(by_h.items(), key=lambda kv: int(kv[0]))}
    parts = {"spread": round(spread, 2), "adverse": adverse.get(DECOMP_H, {"dollars": 0.0})["dollars"],
             "carry": round(carry, 2)}
    return {"decomposition": {"horizon_s": int(DECOMP_H), **parts,
                              "unattributed": round(pnl - sum(parts.values()), 2),
                              "fees": round(0.0 - fees, 2), "unsplit": round(unsplit, 2), "unsplit_fills": lost,
                              "ledger_gap": round(pnl - sum(parts.values()) - unsplit + fees, 2),
                              "adverse_by_horizon": adverse},
            # limit: the per-market position cap (EdgeParams.q_max)
            "inventory": {"mean_abs": round(area / life, 3), "max_abs": peak, "limit": limit,
                          "time_at_limit": round(full / life, 3), "time_flat": round(flat / life, 3),
                          "turnover_per_h": round(3600 * size / area, 3), "markets": len(paths)} if area else None,
            "fill_stats": {"median_age_s": round(statistics.median(ages), 1)} if ages else None}


def ladder_of(name: str) -> dict | None:
    if not name.endswith("ms"):
        return None
    strat, ms = name.rsplit("_", 1)
    return {"strategy": strat, "latency_ms": int(ms[:-2])}


def latency_curve(arms: list[dict]) -> list[dict]:
    by = {a["name"]: a for a in arms}
    out = []
    for strat in ("v2_crypto", "v2_niche"):
        rungs = []
        for ms in LADDER_MS:
            a = by[f"{strat}_{ms}ms"]
            ex = a["exits"]
            rungs.append({"latency_ms": ms, "arm": a["name"], "fills": a["fills"], "pnl": a["pnl"],
                          "breakeven_rebate_bps": a.get("breakeven_rebate_bps"),
                          "realized_per_resolved_c": a["realized_per_resolved_c"],
                          "passive_per_contract_c": (ex.get("passive") or {}).get("per_contract_c"),
                          "settled_per_contract_c": (ex.get("settled") or {}).get("per_contract_c"),
                          "markout_c": (a["live_markouts_c"] or {}).get("60")})
        out.append({"strategy": strat, "markout_horizon_s": 60, "rungs": rungs})
    return out


def replace(path: Path, text: str):
    """Whole file or nothing: daily.jsonl is the experiment's paired record, and a run that
    dies mid-write must not leave it or the published payload cut short."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def down_dates() -> set[str]:
    """Days the laptop was shut: every arm sat idle, so they are not paired units of evidence."""
    if not DOWNTIME.exists():
        return set()
    out = set()
    for w in json.loads(DOWNTIME.read_text()).get("windows") or []:
        d, end = datetime.fromisoformat(w["start"]).date(), datetime.fromisoformat(w["end"]).date()
        while d <= end:
            out.add(d.isoformat())
            d += timedelta(days=1)
    return out


def compare(rows: list[dict], down: set[str]) -> tuple[dict, list[dict], dict]:
    """Per-arm day-over-day deltas, the paired comparisons and the multiple-comparison block,
    from cumulative daily rows."""
    deltas = {a: [(r1[a] - r0[a]) for r0, r1 in zip(rows, rows[1:])
                  if a in r0 and a in r1 and r1["date"] not in down] for a in ARMS}
    comps = []
    for t, control in [("v2_niche", "baseline"), ("v2_crypto", "baseline")] + list(SKEW_CONTROL.items()):
        # Paired by day: an arm that joined later is compared only over the days both ran.
        days = [r1["date"] for r0, r1 in zip(rows, rows[1:])
                if all(a in r0 and a in r1 for a in (t, control)) and r1["date"] not in down]
        by = {a: {r1["date"]: r1[a] - r0[a] for r0, r1 in zip(rows, rows[1:]) if a in r0 and a in r1}
              for a in (t, control)}
        diff = [by[t][d] - by[control][d] for d in days]
        ci = boot_ci(diff)
        n = len(diff)
        verdict = ("collecting" if n < MIN_DAYS or ci is None else
                   "better" if ci[0] > 0 else "worse" if ci[1] < 0 else "indistinguishable")
        comps.append({"treatment": t, "control": control, "metric": "pnl_per_day",
                      "diff": round(sum(diff) / n, 3) if n else None, "ci": ci, "verdict": verdict,
                      **power(diff)})
    tested = [c for c in comps if c["p_value"] is not None]
    bonferroni = 0.05 / len(tested) if tested else None
    # Below MIN_DAYS a p-value is noise (two near-equal days give p = 0), so it cannot pass.
    scored = [c for c in tested if c["verdict"] != "collecting"]
    # Many arms against a control: at 5% each, some "better" verdicts are expected by chance.
    return deltas, comps, {
        "tests": len(tested), "alpha": 0.05, "bonferroni_alpha": bonferroni,
        "expected_false_positives": round(0.05 * len(tested), 2),
        "nominal": [f"{c['treatment']} vs {c['control']}" for c in scored if c["p_value"] < 0.05],
        "survive_bonferroni": [f"{c['treatment']} vs {c['control']}" for c in scored
                               if c["p_value"] < bonferroni]}


def build(data: Path, client, with_markouts: bool = True, day: str | None = None) -> dict:
    # Candle markouts cost one request per market, so only the three original arms pay
    # for them; every v2 arm (ladder included) also carries its own live markouts.
    cutoffs = report_cutoffs(REPORT_LOG)
    arms = [score_arm(a, data / a / "portfolio.json", client,
                      with_markouts and a in ("baseline", "v2_niche", "v2_crypto"), cutoffs) for a in ARMS]
    for a in arms:
        a["live_markouts_c"] = live_markouts(data / a["name"] / "fills.jsonl")
        a["ladder"] = ladder_of(a["name"])
        # v1 records no mid at fill, markout or position path, so baseline carries none of these.
        if (data / a["name"] / "fills.jsonl").exists():
            final = {t: 100 * p["last_mid_dollars"] for t, p in
                     json.loads((data / a["name"] / "portfolio.json").read_text())["positions"].items()}
            a.update(flow(data / a["name"] / "fills.jsonl", final,
                          (CRYPTO if "crypto" in a["name"] else NICHE).edge.q_max, a["pnl"]))
    daily_path = data / "daily.jsonl"
    today = day or datetime.now().date().isoformat()
    rows = [json.loads(x) for x in daily_path.read_text().splitlines()] if daily_path.exists() else []
    rows = [r for r in rows if r["date"] != today] + [{"date": today, **{a["name"]: a["pnl"] for a in arms}}]
    replace(daily_path, "".join(json.dumps(r) + "\n" for r in rows))
    down = down_dates()
    unscored = {r["date"] for r in rows if r["date"] < SCORED_FROM} - down
    down |= unscored
    deltas, comps, mc = compare(rows, down)
    for a in arms:
        d = deltas[a["name"]]
        a["units"] = len(d)
        a["pnl_per_unit"] = round(sum(d) / len(d), 3) if d else None
        a["pnl_per_unit_ci"] = boot_ci(d)
    # The same statistics on the cash-flow pnl: each day's row less the ledger gap built up by then.
    fixed = [dict(r) for r in rows]
    for a in arms:
        if "restated" not in a:
            continue
        gaps = a["restated"].pop("gap_by_day")
        late = gaps.pop(None, 0.0)       # fills after the last scheduled report: in the newest row only
        for r in fixed:
            if a["name"] in r:
                r[a["name"]] = round(r[a["name"]] - sum(v for d, v in gaps.items() if d <= r["date"])
                                     - late * (r is fixed[-1]), 2)
        a["restated"]["cumulative"] = {r["date"]: r[a["name"]] for r in fixed if a["name"] in r}
    rdeltas, rcomps, rmc = compare(fixed, down)
    for a in arms:
        if "restated" in a:
            d = rdeltas[a["name"]]
            a["restated"].update(pnl_per_unit=round(sum(d) / len(d), 3) if d else None, pnl_per_unit_ci=boot_ci(d))
    n_days = sum(1 for r in rows[1:] if r["date"] not in down)
    daily, prev = [], {}
    for r in rows:
        daily.append({"date": r["date"], "pnl": {a: round(r[a] - prev.get(a, 0.0), 2) for a in ARMS if a in r},
                      "units": {a: 0 if r["date"] in down else 1 for a in ARMS if a in r},
                      **({"excluded": "before_scoring" if r["date"] in unscored else "downtime"}
                         if r["date"] in down else {})})
        prev = r
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "experiment": "Kalshi market making: v1 against the v2 engine",
        "venue": "Kalshi", "paper": True, "started": PHASE_STARTED,
        "phase": PHASE, "phase_rule": PHASE_RULE, "previous_phases": PHASES,
        "unit": "day", "min_units_for_verdict": MIN_DAYS,
        "status": "verdict" if n_days >= MIN_DAYS else "collecting",
        "headline": headline(n_days, arms, comps),
        "arms": arms, "comparisons": comps, "daily": daily, "latency_curve": latency_curve(arms),
        "skew_markouts": skew_markouts(data),
        "kill_criteria": KILL, "caveats": CAVEATS,
        "multiple_comparisons": mc,
        "restated": {"comparisons": rcomps, "multiple_comparisons": rmc},
    }


def headline(n_days, arms, comps) -> str:
    base = next(a for a in arms if a["name"] == "baseline")
    if n_days < MIN_DAYS:
        bits = [f"{a['name']} {a['pnl']:+.2f} over {a['fills']} fills" for a in arms]
        return (f"Collecting: day {n_days} of {MIN_DAYS} before the arms are scored against each other. "
                f"Running totals, not results: {'; '.join(bits)}.")
    parts = []
    for c in comps:
        if c["control"] != "baseline" or not c["ci"]:
            continue
        lo, hi = c["ci"]
        parts.append(f"{c['treatment']} {c['verdict']} than v1 ({c['diff']:+.2f}/day, 95% CI {lo:+.2f} to {hi:+.2f})")
    return f"After {n_days} days: " + "; ".join(parts) + f". v1 itself: {base['pnl']:+.2f}."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=None)
    ap.add_argument("--date", default=None, help="session day this snapshot belongs to (default today)")
    ap.add_argument("--no-markouts", action="store_true", help="skip the candle fetch (fast, offline-ish)")
    a = ap.parse_args()
    cfg = Config.from_env()
    doc = build(cfg.data_dir / "ab", KalshiClient.from_config(cfg), not a.no_markouts, a.date)
    print(doc["headline"])
    for r in doc["arms"]:
        print(f"  {r['name']:10} fills={r['fills']:5} pnl={r['pnl']:+8.2f} realized={r['realized']:+8.2f} "
              f"resolved={r['resolved_contracts']} passive={r['passive_exit_share']} exits={r['exits']} "
              f"markouts={r['markouts_c']}")
    for c in doc["comparisons"]:
        print(f"  {c['treatment']} - {c['control']}: {c['diff']} {c['ci']} -> {c['verdict']}"
              f"  p={c['p_value']} mde={c['mde']} sessions_to_detect={c['sessions_to_detect']}")
    mc = doc["multiple_comparisons"]
    print(f"{mc['tests']} comparisons: {len(mc['nominal'])} below p=0.05 (about {mc['expected_false_positives']} "
          f"expected by chance), {len(mc['survive_bonferroni'])} survive Bonferroni: {mc['survive_bonferroni']}")
    if a.output:
        Path(a.output).parent.mkdir(parents=True, exist_ok=True)
        replace(Path(a.output), json.dumps(doc, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
