"""Run after each update. If any of this fails, the new data is not published and the last good page stays up."""
import json
import re

import pandas as pd
import pytest

from scraper import history as h, learn
from scraper.common import SITE_DATA, TEAMS


def read(name):
    f = SITE_DATA / f"{name}.json"
    if not f.exists():
        pytest.skip("run `python -m scraper.run` first")
    return json.loads(f.read_text(encoding="utf-8"))


def test_games_are_complete():
    d = read("facts")
    ids = [g["eid"] for g in d["games"]]
    assert len(ids) == len(set(ids))
    for g in d["games"]:
        assert g["home"] in TEAMS and g["away"] in TEAMS and g["home"] != g["away"]
        assert set(g["state"]) == {g["home"], g["away"]}
        for p in g["out"] + g["old_team"] + g["returning"]:
            assert p["team"] in (g["home"], g["away"]), p
        for p in g["old_team"]:
            assert p["opp"] != p["team"]
        out = {p["pid"] for p in g["out"] if p["status"] == "Out"}
        assert not out & {p["pid"] for p in g["old_team"] + g["returning"]}, "a player listed out is also listed as playing"
        for t in g["top"]:
            assert not re.search(r"None|nan|\bNaN\b|  ", t["text"]), t["text"]
        b = g["betting"]
        if b:
            assert abs(b["spread"]) <= 30 and (b["money"] is None or 50 <= b["money"] <= 100)


def test_market_report_is_sane():
    m = read("market")
    assert m["games"] >= 4400 and m["with_splits"] >= 4000 and len(m["theories"]) >= 12
    for t in m["theories"]:
        assert t["verdict"] in ("yes", "slight", "no", "opposite", "small") and 0 <= t["p"] <= t["p_adj"] <= 1
        if t["kind"] == "rate":
            assert t["lo"] <= t["rate"] <= t["hi"]
    assert m["lopsided"]["all_n"] == m["buckets"][-1]["n"] and 0 <= m["lopsided"]["rate"] <= 1
    for s in m["seasons"]:
        assert 0.4 < s["fav"]["rate"] < 0.6 and 0.4 < s["over"]["rate"] < 0.6, s["season"]
    model = m["model"]
    assert m["all_games"] >= 19000 and m["all_from"] < "2012" and len(m["seasons"]) >= 16
    for name, r in model["lines"].items():
        assert r["every"]["n"] >= r["exam"]["n"] and r["every"]["n"] >= r["picks"]["n"], name
        assert 0.4 < r["every"]["rate"] < 0.58, f"{name}: too good to be true usually means a leak"
    p = model["props"]
    assert p["every"]["lines"] == p["before"]["lines"] + p["exam"]["lines"] >= 110000
    assert p["before"]["to"] < model["exam"] <= p["exam"]["from"]
    assert abs(p["every"]["picks"]["ret"]) < 0.15, "too good to be true usually means a leak"
    assert m["prop_lines"] >= 165000 and len(model["over_table"]) >= 8


def test_tonights_lines_are_real_bets():
    d, m = read("facts"), read("market")
    teams = {g["eid"]: {g["home"], g["away"]} for g in d["games"]}
    out = {p["pid"] for g in d["games"] for p in g["out"] if p["status"] == "Out"}
    for r in m["prop_board"]:
        assert {r["team"], r["opp"]} == teams[r["eid"]] and r["pid"] not in out, r
        assert 0.4 < r["chance"] < 0.75 and r["value"] >= 0 and r["price"], r
    for g in m["tonight"]:
        assert g["read"] is None or 0.5 <= g["read"]["chance"] < 0.7


def test_history_files():
    m = h.load(h.MARKET, h.MARKET_COLS)
    assert m["id"].is_unique and not m.duplicated(["date", "home", "away"]).any()
    assert m["hs"].between(60, 200).all() and m["as"].between(60, 200).all() and (m["hs"] != m["as"]).all()
    old = pd.read_csv(learn.OLD_GAMES, dtype={"eid": "string"})
    assert old["eid"].is_unique and not set(old["eid"]) & set(m["eid"].dropna()) and old["date"].max() < m["date"].min()
    logs = h.load(h.LOGS, h.LOG_COLS)
    assert not logs.duplicated(["pid", "eid"]).any() and logs["min"].between(0, 70).all() and logs["pts"].between(0, 101).all()
