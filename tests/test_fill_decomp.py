import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import fill_decomp as fd  # noqa: E402


def fill(t, side, price, mid, m60, tactic="join", age=2.0, size=1):
    return {"t": t, "side": side, "price_c": price, "mid_c": mid, "size": size, "tactic": tactic,
            "age_s": age, "markouts": {"60": m60}}


def test_spread_and_adverse_split_by_tactic_and_age(tmp_path, capsys):
    (tmp_path / "v2_niche").mkdir()
    rows = [fill(0, "buy", 40, 41, -1.0), fill(86400, "sell", 45, 43, 0.0),
            fill(0, "buy", 40, 41, None), fill(0, "buy", 40, None, 1.0),   # unsplittable: skipped
            fill(0, "buy", 30, 34, 2.0, tactic="improve", age=200)]
    (tmp_path / "v2_niche" / "fills.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + "{torn")
    fd.ARMS = ("v2_niche",)
    fd.main(tmp_path)
    out = {line.split("  ")[1].strip(): line for line in capsys.readouterr().out.splitlines() if "tactic" in line or "age " in line}
    # join: spreads +1 and +2 -> +1.50; adverse (-1-1) and (0-2) -> -2.00, over two days
    assert "+1.50c" in out["tactic join"] and "-2.00c" in out["tactic join"] and " 2  " in out["tactic join"]
    # one day of improve fills: point estimate only, no interval
    assert "+4.00c" in out["tactic improve"] and "nan" in out["tactic improve"]
    assert "age 100-infs" in out
