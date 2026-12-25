import importlib.util
import json
from pathlib import Path

import pytest

from pmm.trader.position import Fill, Portfolio, save_portfolio

_spec = importlib.util.spec_from_file_location("ab_report", Path(__file__).resolve().parents[1] / "scripts" / "ab_report.py")
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)

ROWS = [
    # bought 2 at 40 under a 42 mid that is 41 a minute later: 4c spread, 2c given back
    {"ticker": "A", "t": 0, "side": "buy", "price_c": 40, "size": 2, "mid_c": 42, "position": 2, "fee": 0.01,
     "age_s": 4.0, "hours_to_close": 1.0, "markouts": {"10": 2, "60": 1}},
    # sold 2 at 45 over a 44 mid that is 46 a minute later: 2c spread, 4c given back
    {"ticker": "A", "t": 1800, "side": "sell", "price_c": 45, "size": 2, "mid_c": 44, "position": 0, "fee": 0.0,
     "age_s": 8.0, "hours_to_close": 0.5, "markouts": {"10": None, "60": -1}},
    # no 60s markout: nothing of it can be split
    {"ticker": "B", "t": 0, "side": "buy", "price_c": 50, "size": 1, "mid_c": 51, "position": 1, "fee": 0.0,
     "age_s": 6.0, "hours_to_close": 1.0, "markouts": {"60": None}},
]
FINAL = {"A": 100.0, "B": 60.0}      # A's round trip is flat, so its final price cancels


def write(tmp_path, rows):
    p = tmp_path / "fills.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows) + "{torn")
    return p


def test_each_term_by_hand(tmp_path):
    # A made 2 x 5c less the 1c fee, B is marked 10c up: 0.19 in all
    d = ab.flow(write(tmp_path, ROWS), FINAL, 5, pnl=0.19)["decomposition"]
    assert (d["spread"], d["adverse"]) == (0.06, -0.06)
    assert d["carry"] == pytest.approx(2 * (100 - 41) / 100 - 2 * (100 - 46) / 100)
    assert (d["unsplit"], d["unsplit_fills"], d["fees"], d["ledger_gap"]) == (0.1, 1, -0.01, 0.0)
    assert d["unattributed"] == pytest.approx(d["unsplit"] + d["fees"])
    assert d["adverse_by_horizon"] == {"10": {"fills": 1, "dollars": 0.0, "per_contract_c": 0.0},
                                       "60": {"fills": 2, "dollars": -0.06, "per_contract_c": -1.5}}


def test_inventory_is_time_weighted_per_market(tmp_path):
    out = ab.flow(write(tmp_path, ROWS), FINAL, 2, 0.0)
    # Capped at the last fill (t=1800): A holds 2, its limit, and B holds 1 for all of their 1800s.
    assert out["inventory"] == {"mean_abs": 1.5, "max_abs": 2, "limit": 2, "time_at_limit": 0.5, "time_flat": 0.0,
                                "turnover_per_h": 3.333, "markets": 2}   # 5 contracts over 5400 contract-seconds
    assert out["fill_stats"] == {"median_age_s": 6.0}
    # A market that closed before the last fill counts to its close: 2 held for 900 of A's 1800s.
    early = [dict(ROWS[0], hours_to_close=0.5), dict(ROWS[1], t=900, hours_to_close=0.25),
             dict(ROWS[2], t=3600, hours_to_close=1.0)]
    inv = ab.flow(write(tmp_path, early), FINAL, 5, 0.0)["inventory"]
    assert (inv["mean_abs"], inv["time_flat"]) == (1.0, 0.5)
    assert ab.flow(write(tmp_path, []), FINAL, 5, 0.0)["inventory"] is None


def report(tmp_path, monkeypatch, fills, rows):
    monkeypatch.setattr(ab, "DOWNTIME", tmp_path / "none.json")
    monkeypatch.setattr(ab, "ARMS", {"v2_niche": ab.ARMS["v2_niche"]})
    monkeypatch.setattr(ab, "SKEW_CONTROL", {})
    monkeypatch.setattr(ab, "latency_curve", lambda arms: [])
    monkeypatch.setattr(ab, "headline", lambda *a: "")
    pf = Portfolio()
    for action, count, price, oid, fee in fills:
        pf.position("A", "x").add_fill(Fill(ts="2026-12-01T00:00:00+00:00", ticker="A", side="yes", action=action,
                                            count=count, price_dollars=price, order_id=oid, fee_dollars=fee))
    pf.position("A", "x").last_mid_dollars = fills[-1][2]
    save_portfolio(pf, tmp_path / "v2_niche" / "portfolio.json")
    write(tmp_path / "v2_niche", rows)
    return ab.build(tmp_path, client=None, with_markouts=False, day="2026-12-02")["arms"][0]


def test_decomposition_sums_to_reported_pnl(tmp_path, monkeypatch):
    """Bought 2 at 40 (1c fee) under a 42 mid, 41 a minute later, settled yes."""
    arm = report(tmp_path, monkeypatch, [("buy", 2, 0.40, "v2-1", 0.01), ("sell", 2, 1.0, "SETTLE", 0.0)], ROWS[:1])
    d = arm["decomposition"]
    assert (d["spread"], d["adverse"], d["carry"], d["unattributed"]) == (0.04, -0.02, 1.18, -0.01)
    assert (d["fees"], d["unsplit"], d["ledger_gap"]) == (-0.01, 0.0, 0.0)
    assert arm["pnl"] == 1.19
    assert d["spread"] + d["adverse"] + d["carry"] + d["unattributed"] == pytest.approx(arm["pnl"])


def test_KNOWN_BUG_partial_close_resets_cost_basis_and_shows_as_ledger_gap(tmp_path, monkeypatch):
    """Buy 2 at 40, sell 1 at 30, sell 1 at 30 loses 20c. MarketPosition.add_fill moves the
    remaining contract's cost to 30 on the first sell, so the portfolio reports -10c."""
    rows = [dict(ROWS[0], fee=0.0, position=2),
            dict(ROWS[0], fee=0.0, t=60, side="sell", price_c=30, size=1, mid_c=30, position=1, markouts={"60": 0}),
            dict(ROWS[0], fee=0.0, t=120, side="sell", price_c=30, size=1, mid_c=30, position=0, markouts={"60": 0})]
    arm = report(tmp_path, monkeypatch, [("buy", 2, 0.40, "v2-1", 0.0), ("sell", 1, 0.30, "v2-2", 0.0),
                                         ("sell", 1, 0.30, "v2-3", 0.0)], rows)
    d = arm["decomposition"]
    assert arm["pnl"] == -0.1
    assert d["spread"] + d["adverse"] + d["carry"] == pytest.approx(-0.2)
    assert d["ledger_gap"] == d["unattributed"] == 0.1


def test_a_failed_write_leaves_the_old_file(tmp_path, monkeypatch):
    p = tmp_path / "daily.jsonl"
    p.write_text("old")
    ab.replace(p, "new")
    assert (p.read_text(), list(tmp_path.iterdir())) == ("new", [p])
    monkeypatch.setattr(Path, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        ab.replace(p, "newer")
    assert p.read_text() == "new"
