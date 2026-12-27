"""What MarketPosition.add_fill should do, against a corrected copy (FixedPosition.add_fill:
drop its body into position.py at a phase boundary), and the report's `restated` block, which
reaches the same numbers from cash flows without touching the ledger."""
import importlib.util
import json
import random
from pathlib import Path

import pytest

from pmm.trader.position import Fill, MarketPosition, Portfolio, save_portfolio

_spec = importlib.util.spec_from_file_location("ab_report", Path(__file__).resolve().parents[1] / "scripts" / "ab_report.py")
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)


class FixedPosition(MarketPosition):
    def add_fill(self, fill: Fill) -> None:
        self.fills.append(fill)
        self.fees_paid += fill.fee_dollars
        self.realized_pnl -= fill.fee_dollars
        sign = 1 if fill.side == "yes" else -1
        delta = sign * fill.count if fill.action == "buy" else -sign * fill.count
        price = fill.price_dollars if fill.side == "yes" else 1 - fill.price_dollars
        if self.yes_contracts == 0 or (self.yes_contracts > 0) == (delta > 0):
            new_qty = self.yes_contracts + delta
            self.avg_cost_dollars = (self.avg_cost_dollars * self.yes_contracts + price * delta) / new_qty
            self.yes_contracts = new_qty
            return
        held = self.yes_contracts
        self.realized_pnl += (price - self.avg_cost_dollars) * (1 if held > 0 else -1) * min(abs(delta), abs(held))
        self.yes_contracts += delta
        if self.yes_contracts == 0:
            self.avg_cost_dollars = 0.0
        elif (self.yes_contracts > 0) != (held > 0):      # flipped: what is left was opened by this fill
            self.avg_cost_dollars = price
        # a partial close leaves the cost basis of what is still held alone


def fill(action, count, price, side="yes", fee=0.0, ts="2026-12-01T10:00:00+00:00", oid="v2-1"):
    return Fill(ts=ts, ticker="A", side=side, action=action, count=count, price_dollars=price, order_id=oid,
                fee_dollars=fee)


def position(*fills, cls=FixedPosition):
    p = cls(ticker="A", subsector="x")
    for f in fills:
        p.add_fill(f)
    return p


def test_partial_close_keeps_cost_basis():
    p = position(fill("buy", 2, 0.40), fill("sell", 1, 0.30))
    assert (p.yes_contracts, p.avg_cost_dollars, p.realized_pnl) == (1, 0.40, pytest.approx(-0.10))
    assert p.unrealized_pnl(0.30) == pytest.approx(-0.10)
    s = position(fill("sell", 3, 0.60), fill("buy", 1, 0.70))
    assert (s.yes_contracts, s.avg_cost_dollars, s.realized_pnl) == (-2, 0.60, pytest.approx(-0.10))


def test_flip_resets_cost_basis_to_the_flipping_price():
    p = position(fill("buy", 2, 0.40), fill("sell", 3, 0.50))
    assert (p.yes_contracts, p.avg_cost_dollars, p.realized_pnl) == (-1, 0.50, pytest.approx(0.20))


def test_full_close_zeroes_cost_basis():
    p = position(fill("buy", 2, 0.40), fill("buy", 2, 0.10, side="no"))    # buying NO at 10 sells YES at 90
    assert (p.yes_contracts, p.avg_cost_dollars, p.realized_pnl) == (0, 0.0, pytest.approx(1.00))


def test_adding_averages_and_fees_are_realized():
    p = position(fill("buy", 1, 0.40, fee=0.01), fill("buy", 3, 0.60))
    assert (p.yes_contracts, p.avg_cost_dollars, p.realized_pnl, p.fees_paid) == (4, pytest.approx(0.55), -0.01, 0.01)


def cash_pnl(fills, mark):
    cash = q = 0
    for f in fills:
        d = (1 if f.side == "yes" else -1) * (f.count if f.action == "buy" else -f.count)
        cash -= d * (f.price_dollars if f.side == "yes" else 1 - f.price_dollars) + f.fee_dollars
        q += d
    return cash + q * mark


def test_ledger_equals_cash_flows_on_any_fill_sequence():
    rng = random.Random(3)
    wrong = 0
    for _ in range(200):
        fills = [fill(rng.choice(("buy", "sell")), rng.randint(1, 4), rng.randint(1, 99) / 100,
                      side=rng.choice(("yes", "no")), fee=rng.choice((0.0, 0.01))) for _ in range(12)]
        mark = rng.randint(1, 99) / 100
        p = position(*fills)
        assert p.realized_pnl + p.unrealized_pnl(mark) == pytest.approx(cash_pnl(fills, mark))
        live = position(*fills, cls=MarketPosition)
        wrong += abs(live.realized_pnl + live.unrealized_pnl(mark) - cash_pnl(fills, mark)) > 1e-9
    assert wrong > 100      # the live add_fill misses on most sequences with a partial close


def report(tmp_path, monkeypatch, fills, rows):
    monkeypatch.setattr(ab, "DOWNTIME", tmp_path / "none.json")
    monkeypatch.setattr(ab, "SCORED_FROM", "2026-11-01")
    monkeypatch.setattr(ab, "ARMS", {k: ab.ARMS[k] for k in ("baseline", "v2_niche")})
    monkeypatch.setattr(ab, "SKEW_CONTROL", {})
    monkeypatch.setattr(ab, "latency_curve", lambda arms: [])
    log = tmp_path / "report.log"
    log.write_text("=== 2026-12-01T14:00:00Z report start ===\n=== 2026-12-02T06:05:00Z report start ===\n"
                   "noise\n=== 2026-12-03T14:00:00Z report start ===\n")
    monkeypatch.setattr(ab, "REPORT_LOG", log)
    pf = Portfolio()
    for f in fills:
        pf.position("A", "x").add_fill(f)
    pf.position("A", "x").last_mid_dollars = 0.30
    save_portfolio(pf, tmp_path / "v2_niche" / "portfolio.json")
    save_portfolio(Portfolio(), tmp_path / "baseline" / "portfolio.json")
    (tmp_path / "daily.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return ab.build(tmp_path, client=None, with_markouts=False, day="2026-12-03")


FILLS = [fill("buy", 2, 0.40),                                             # day 1
         fill("sell", 1, 0.30, ts="2026-12-02T05:00:00+00:00"),            # day 1's late session: gap +10c
         fill("buy", 2, 0.50, ts="2026-12-03T10:00:00+00:00"),             # day 3
         fill("sell", 2, 0.30, ts="2026-12-03T11:00:00+00:00")]            # day 3: gap +13.3c more
ROWS = [{"date": "2026-11-30", "baseline": 0.0, "v2_niche": 0.0},
        {"date": "2026-12-01", "baseline": 0.0, "v2_niche": -0.1},
        {"date": "2026-12-02", "baseline": 0.0, "v2_niche": -0.1}]


def test_restated_block_is_the_cash_flow_pnl_per_day(tmp_path, monkeypatch):
    doc = report(tmp_path, monkeypatch, FILLS, ROWS)
    arm = doc["arms"][1]
    fixed = position(*FILLS)
    r = arm["restated"]
    assert arm["pnl"] == -0.37 and r["pnl"] == round(fixed.realized_pnl + fixed.unrealized_pnl(0.30), 2) == -0.6
    assert r["ledger_gap"] == 0.23
    assert r["cumulative"] == {"2026-11-30": 0.0, "2026-12-01": -0.2, "2026-12-02": -0.2, "2026-12-03": -0.6}
    assert r["pnl_per_unit"] == pytest.approx(-0.2)
    assert doc["arms"][0]["restated"] == {"pnl": 0.0, "ledger_gap": 0.0, "cumulative": dict.fromkeys(r["cumulative"], 0.0),
                                          "pnl_per_unit": 0.0, "pnl_per_unit_ci": [0.0, 0.0]}
    c, rc = doc["comparisons"][0], doc["restated"]["comparisons"][0]
    assert (c["treatment"], c["diff"], rc["diff"]) == ("v2_niche", pytest.approx(-0.123), pytest.approx(-0.2))
    assert doc["restated"]["multiple_comparisons"]["tests"] == 1


@pytest.mark.parametrize("damage", ["missing", "torn"])
def test_a_missing_or_unreadable_portfolio_is_not_scored_as_zero(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(ab, "ARMS", {"v2_niche": ab.ARMS["v2_niche"]})
    (tmp_path / "v2_niche").mkdir()
    if damage == "torn":
        (tmp_path / "v2_niche" / "portfolio.json").write_text('{"positions": {')
    (tmp_path / "daily.jsonl").write_text('{"date": "2026-12-01", "v2_niche": -5.0}\n')
    with pytest.raises((FileNotFoundError, json.JSONDecodeError)):
        ab.build(tmp_path, client=None, with_markouts=False, day="2026-12-02")
    assert (tmp_path / "daily.jsonl").read_text() == '{"date": "2026-12-01", "v2_niche": -5.0}\n'


def test_a_collecting_comparison_cannot_survive_the_correction():
    rows = [{"date": f"2026-12-{d:02d}", "baseline": 0.0, "v2_niche": v, "v2_crypto": 0.0}
            for d, v in enumerate((-1.0, -3.1, -4.9, -7.2), 1)]
    _, comps, mc = ab.compare(rows, set())
    niche = next(c for c in comps if c["treatment"] == "v2_niche")
    assert niche["verdict"] == "collecting" and niche["p_value"] is not None
    assert mc["nominal"] == [] and mc["survive_bonferroni"] == []
