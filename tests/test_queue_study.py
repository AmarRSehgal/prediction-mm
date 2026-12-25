import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("queue_study", Path(__file__).resolve().parents[1] / "research" / "queue_study.py")
qs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(qs)

BOOK = {"bids": [[40, 5], [39, 5], [38, 5], [37, 5], [36, 50]], "asks": [[42, 5], [43, 5], [44, 5], [45, 5], [46, 5]]}


def tape(tmp_path, prints):
    (tmp_path / "v2_niche").mkdir()
    (tmp_path / "tape_niche.jsonl").write_text("".join(json.dumps({**BOOK, **p}) + "\n" for p in prints) + "{torn")
    return tmp_path


def test_queue_must_be_eaten_before_the_joiner_fills(tmp_path, capsys):
    # A: 6 sell at the 40 bid clear the 5 ahead and fill our one. B: 5 only reach us. Buys never fill the ask.
    prints = [{"t": 0, "ticker": "A", "taker_side": "buy", "price_c": 42, "size": 1},
              {"t": 10, "ticker": "A", "taker_side": "sell", "price_c": 40, "size": 6},
              {"t": 0, "ticker": "B", "taker_side": "buy", "price_c": 42, "size": 1},
              {"t": 10, "ticker": "B", "taker_side": "sell", "price_c": 40, "size": 5},
              {"t": 400, "ticker": "B", "taker_side": "sell", "price_c": 40, "size": 1}]
    fill = {"ticker": "A", "t": 10, "side": "buy", "price_c": 40, "markouts": {"60": -1.5}}
    data = tape(tmp_path, prints)
    (data / "v2_niche" / "fills.jsonl").write_text(json.dumps(fill) + "\n")

    qs.study(data, "niche")

    out = capsys.readouterr().out
    assert "all  n=    4   25.0%" in out            # the A bid of four touch joins (two markets, two sides)
    assert "all  n=    1   -1.50c" in out           # the fill found its print; 65 rest behind 40
    assert "       65 to        65  n=    1" in out


def test_tape_without_a_book_is_refused(tmp_path):
    (tmp_path / "tape_niche.jsonl").write_text(json.dumps({"t": 0, "ticker": "A", "taker_side": "buy", "price_c": 1, "size": 1}) + "\n")
    with pytest.raises(SystemExit, match="no prints"):
        qs.study(tmp_path, "niche")
