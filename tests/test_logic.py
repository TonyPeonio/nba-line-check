"""Offline checks of the rules the page depends on. No network needed."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from scraper import facts, history as h, model as M, players
from scraper.common import TEAMS, et_date, miles, season_of, wilson, write_json


def offer(side, value, odds=-110, tix=None, money=None):
    return {"side": side, "value": value, "odds": odds, "is_live": False, "bet_info": {"tickets": {"percent": tix}, "money": {"percent": money}}}


def day_payload(**over):
    g = {"id": 1, "home_team_id": TEAMS["NY"]["an"], "away_team_id": TEAMS["SA"]["an"], "type": "reg", "status": "complete", "start_time": "2026-12-25T01:00:00.000Z",
         "num_bets": 9, "boxscore": {"total_home_points": 100, "total_away_points": 110},
         "markets": {"15": {"event": {"spread": [offer("away", -5.5, tix=57, money=82), offer("home", 5.5, tix=43, money=18)],
                                      "total": [offer("over", 213.5, tix=0, money=0), offer("under", 213.5, tix=0, money=0)],
                                      "moneyline": [offer("home", 0, 171, 40, 26), offer("away", 0, -205, 60, 74)]}},
                     "30": {"event": {"spread": [offer("home", 1.5), offer("away", -1.5)]}}}}
    return {"games": [{**g, **over}]}


def test_market_row_keeps_sides_straight():
    r = h.market_rows(day_payload())[0]
    assert (r["home"], r["away"], r["hs"], r["as"]) == ("NY", "SA", 100, 110)
    assert (r["sp_open"], r["sp_close"], r["tix_home"], r["mon_home"]) == (1.5, 5.5, 43, 18)
    assert (r["ml_home"], r["ml_away"], r["mlmon_home"]) == (171, -205, 26)
    assert r["date"] == "2026-12-24"          # 1am UTC is still the night before in New York


def test_empty_split_is_missing_not_zero():
    r = h.market_rows(day_payload())[0]
    assert r["mon_over"] is None and r["tix_over"] is None


def test_preseason_and_exhibitions_are_skipped():
    assert h.market_rows(day_payload(type="pre")) == []
    assert h.market_rows(day_payload(home_team_id=99999)) == []


def frame(**kw):
    base = dict(id=1, eid="1", date="2026-12-24", start="2026-12-25T01:00Z", type="reg", season=2027, home="NY", away="SA", hs=100, neutral=0, tv="", sp_open=1.5,
                sp_close=5.5, tot_open=228, tot_close=213.5, ml_home=171, ml_away=-205, tix_home=43, mon_home=18, tix_over=60, mon_over=60, mltix_home=40, mlmon_home=26, bets=9)
    base["as"] = 110
    return M.prepare(pd.DataFrame([{**base, **kw}]).reindex(columns=h.MARKET_COLS))


@pytest.mark.parametrize("hs,as_,won,cover_by", [(100, 110, 1, 4.5), (100, 105, 1, -0.5), (101, 100, 0, -6.5)])
def test_public_side_away(hs, as_, won, cover_by):
    v = M.public_view(frame(hs=hs, **{"as": as_})).iloc[0]
    assert (v["pub_team"], v["money"], v["line"], v["move"]) == ("SA", 82, -5.5, -4)
    assert v["won"] == won and v["cover_by"] == pytest.approx(cover_by)
    assert 0.6 < v["p_win"] < 0.7


def test_public_side_home():
    v = M.public_view(frame(sp_close=-3, sp_open=-5, mon_home=90, tix_home=70, hs=110, ml_home=-150, ml_away=130, **{"as": 108})).iloc[0]
    assert (v["pub_team"], v["line"], v["cover_by"], v["move"], v["won"]) == ("NY", -3, -1, 2, 1)


def test_conflicting_spread_and_moneyline_are_dropped():
    assert pd.isna(frame(sp_close=-8, ml_home=300, ml_away=-400)["sp_close"].iloc[0])
    assert frame(sp_close=8, ml_home=300, ml_away=-400)["sp_close"].iloc[0] == 8


def test_implied_odds():
    assert M.implied(pd.Series([-110.0, 100.0, 200.0])) == pytest.approx([0.5238, 0.5, 0.3333], abs=1e-3)
    assert h._american("Even") == 100 and h._american("-115") == -115 and h._american("+105") == 105 and h._american(None) is None


def test_wilson_range():
    lo, hi = wilson(75, 141)
    assert lo == pytest.approx(0.4498, abs=1e-3) and hi == pytest.approx(0.6123, abs=1e-3)
    assert wilson(0, 0) == (0.0, 1.0)


def test_model_never_trains_on_the_future():
    rng, n = np.random.default_rng(1), 1500
    dates = pd.date_range("2023-10-01", periods=n, freq="16h")
    rows = pd.concat([frame()] * n, ignore_index=True)
    rows["date"], rows["mon_home"], rows["tix_home"] = dates.strftime("%Y-%m-%d"), rng.integers(1, 99, n), rng.integers(1, 99, n)
    rows["hs"], rows["as"] = rng.integers(90, 130, n), rng.integers(90, 130, n)
    v = M.public_view(M.prepare(rows.reindex(columns=h.MARKET_COLS)))
    v = v[v["cover_by"] != 0]
    seen = []

    class Spy:
        def fit(self, X, y):
            self.last = v.loc[X.index, "date"].max()
            return self

        def predict_proba(self, X):
            seen.append((self.last, v.loc[X.index, "date"].min()))
            return np.full((len(X), 2), 0.5)

    M.walk_forward(v, Spy)
    assert len(seen) >= 5 and all(a < b and a[:7] < b[:7] for a, b in seen)


def test_model_finds_a_planted_fix():
    """If lopsided games really were fixed against the crowd, the tests here must notice."""
    rng, n = np.random.default_rng(5), 4000
    x = pd.DataFrame({"money": rng.integers(50, 100, n), "cover_by": rng.choice([-5.0, 5.0], n)})
    fixed = (x["money"] >= 80) & (rng.random(n) < 0.35)
    x.loc[fixed, "cover_by"] = -5.0
    assert M.slope(x)["hi"] < 0
    g = x[x["money"] >= 80]
    assert M.rate_test(int((g["cover_by"] > 0).sum()), len(g))["p"] < 0.001


def test_lopsided_games_are_judged_within_each_season():
    # Season one reports 81-100% splits and always covers; season two reports 51-70% and never does.
    v = pd.DataFrame({"season": [2024] * 20 + [2025] * 20, "money": [*range(81, 101), *range(51, 71)], "cover_by": [1.0] * 20 + [-1.0] * 20})
    r = M.lopsided(v)
    assert (r["season"], r["season_n"], r["all_n"]) == (2024, 11, 11)
    assert r["n"] == 4 and r["k"] == 2, "each season should add its own top tenth"


def test_holm_is_stricter_than_raw():
    t = [{"p": 0.01}, {"p": 0.04}, {"p": 0.5}]
    M.holm(t)
    assert [round(x["p_adj"], 2) for x in t] == [0.03, 0.08, 0.5]


def test_missed_games_and_former_team():
    m = pd.DataFrame({"date": [f"2026-11-{d:02d}" for d in range(1, 21)], "season": 2027, "home": "NY", "away": ["MIN"] + ["BOS"] * 19})
    logs = pd.DataFrame([{"pid": "7", "eid": str(d), "date": f"2026-11-{d:02d}", "season": 2027, "team": "NY", "opp": "MIN" if d == 1 else "BOS", "min": 30.0,
                          "pts": 20.0 if d != 16 else 10.0, "reb": 5, "ast": 5} for d in list(range(1, 13)) + [16, 17]])
    old, M.load = M.load, lambda *_: logs
    try:
        f = M.player_frames(m, {"7": {"stints": [{"team": "MIN", "start": 2015, "end": 2024}, {"team": "NY", "start": 2024, "end": None}]}})
    finally:
        M.load = old
    assert f["back"][["date", "missed"]].values.tolist() == [["2026-11-16", 3]] and f["back"]["diff"].iloc[0] == -10
    assert f["old_team"]["date"].tolist() == ["2026-11-01"]


def test_text_helpers():
    assert facts.span([{"start": 2007, "end": 2008}, {"start": 2008, "end": 2016}]) == "2007–16"
    assert facts.span([{"start": 2020, "end": 2021}, {"start": 2022, "end": 2023}]) == "2020–21, 2022–23"
    assert facts.article("right elbow") == "a right elbow injury" and facts.article("ankle") == "an ankle injury"
    assert facts.article("right ankle sprain") == "a right ankle sprain" and facts.article("illness") == "illness"
    assert facts.owns("Thunder") == "Thunder's" and facts.owns("Knicks") == "Knicks'"


def test_shared_seasons_are_parsed(monkeypatch):
    monkeypatch.setattr(players, "get_json", lambda *a, **k: {"teamHistory": [{"id": "20", "seasons": "2019-2022*", "logo": "/nba/"}, {"id": "13", "seasons": "2026-CURRENT", "logo": "/nba/"}]})
    assert players._team_history("1") == [{"team": "PHI", "start": 2019, "end": 2022}, {"team": "LAL", "start": 2026, "end": None}]


def test_dates_distance_and_json(tmp_path):
    assert et_date("2026-12-26T03:30Z") == "2026-12-25" and season_of("2026-12-25") == 2027 and season_of("2026-06-13") == 2026
    assert 2400 < miles(TEAMS["NY"]["lat"], TEAMS["NY"]["lon"], TEAMS["LAL"]["lat"], TEAMS["LAL"]["lon"]) < 2500
    write_json(tmp_path / "a.json", {"x": float("nan"), "y": np.int64(3)})
    assert (tmp_path / "a.json").read_text() == '{"x":null,"y":3}'


def test_upcoming_window():
    now = dt.datetime(2026, 12, 25, 3, tzinfo=dt.timezone.utc)
    ev = [{"eid": str(i), "date": d, "start": d + "T20:00Z", "state": st, "status": "STATUS_SCHEDULED"} for i, (d, st) in enumerate(
        [("2026-12-23", "post"), ("2026-12-24", "pre"), ("2026-12-26", "pre"), ("2026-12-28", "pre"), ("2026-12-29", "pre"), ("2027-02-01", "pre")])]
    assert [e["date"] for e in facts.upcoming(ev, now)] == ["2026-12-24", "2026-12-26", "2026-12-28"]
