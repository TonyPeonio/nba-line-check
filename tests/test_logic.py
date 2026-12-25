"""Offline checks of the rules the page depends on. No network needed."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from scraper import facts, history as h, learn as L, model as M, players, weather
from scraper.common import TEAMS, SourceError, et_date, miles, season_of, wilson, write_json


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


def season_of_games(n=900, seed=1):
    """A made-up schedule with results, for checking what the models are allowed to see."""
    rng, teams = np.random.default_rng(seed), list(TEAMS)
    pairs = [rng.choice(teams, 2, replace=False) for _ in range(n)]
    days = pd.date_range("2023-10-24", periods=n, freq="8h")
    d = pd.DataFrame({"eid": [str(i) for i in range(n)], "date": days.strftime("%Y-%m-%d"), "start": days.strftime("%Y-%m-%dT%H:%MZ"), "type": "reg", "season": [season_of(x) for x in days.strftime("%Y-%m-%d")],
                      "home": [p[0] for p in pairs], "away": [p[1] for p in pairs], "hs": rng.integers(90, 130, n), "neutral": 0, "sp_open": rng.integers(-9, 9, n) + 0.5,
                      "tot_open": 224.5, "tot_close": rng.integers(210, 240, n) + 0.5, "mon_home": rng.integers(1, 99, n), "tix_home": rng.integers(1, 99, n)})
    d["as"], d["sp_close"] = rng.integers(90, 130, n), d["sp_open"] + rng.integers(-2, 3, n)
    return d.reindex(columns=h.MARKET_COLS)


NO_REFS = pd.DataFrame(columns=h.REF_COLS)


def all_games(d, monkeypatch, tmp_path):
    monkeypatch.setattr(L, "OLD_GAMES", tmp_path / "none.csv")
    return L.all_games(d)


def test_model_never_trains_on_the_future():
    n = 1500
    date = pd.Series(pd.date_range("2023-10-01", periods=n, freq="16h").strftime("%Y-%m-%d"))
    X, seen = pd.DataFrame({"a": np.arange(n, dtype=float)}), []

    class Spy:
        def fit(self, X, y):
            self.last = date[X.index].max()
            return self

        def predict(self, X):
            seen.append((self.last, date[X.index].min()))
            return np.zeros(len(X))

    out = L.walk_forward(X, np.zeros(n), date.str[:7], Spy, "2024-01", least=100)
    assert len(seen) >= 5 and all(a < b and a[:7] < b[:7] for a, b in seen)
    assert np.isnan(out[date < "2024-01-01"]).all() and not np.isnan(out[date >= "2024-02-01"]).any()


def test_game_inputs_ignore_this_result_and_later_ones(monkeypatch, tmp_path):
    d = season_of_games()
    refs = d[["date", "home", "away"]].assign(ref1="A", ref2=[f"R{i % 7}" for i in range(len(d))], ref3=None)
    before = L.game_inputs(all_games(d, monkeypatch, tmp_path), refs)
    changed = d.copy()
    changed.loc[600:, ["hs", "as"]] = [160, 80]
    after = L.game_inputs(all_games(changed, monkeypatch, tmp_path), refs)
    pd.testing.assert_frame_equal(before.iloc[:601], after.iloc[:601])
    assert not before.iloc[601:].equals(after.iloc[601:]), "earlier results should matter to later games"


def test_player_inputs_ignore_this_result_and_later_ones():
    rng, rows = np.random.default_rng(2), []
    for g in range(60):
        for pid, team, opp in (("1", "NY", "BOS"), ("2", "BOS", "NY")):
            rows.append({"pid": pid, "eid": str(g), "date": str(dt.date(2025, 10, 22) + dt.timedelta(days=2 * g)), "season": 2026, "team": team, "opp": opp,
                         "min": 30.0 + g % 5, "pts": float(rng.integers(5, 40)), "reb": 5.0, "ast": 5.0})
    logs = pd.DataFrame(rows)
    changed = logs.copy()
    changed.loc[changed["eid"].astype(int) >= 40, ["pts", "min"]] = [99.0, 48.0]
    a, b = (L.player_form(x).drop(columns=["pts", "min"]) for x in (logs, changed))
    early = a["eid"].astype(int) <= 40
    pd.testing.assert_frame_equal(a[early], b[early])
    assert not a[~early].equals(b[~early])
    blank = logs.astype({"pts": object, "min": object})      # tonight's game has no result yet and must still get inputs
    blank.loc[blank["eid"] == "59", ["pts", "min", "reb", "ast"]] = None
    t, u = L.player_form(blank), L.player_form(logs)
    for c in ("pts_season", "pts_form", "min_form", "pts_allowed", "off"):
        assert t[c].tolist() == pytest.approx(u[c].tolist(), nan_ok=True)


def test_profit_is_counted_at_the_real_price():
    over, under = L.values([0.6], [-120], [100])
    assert over[0] == pytest.approx(0.6 * (1 + 100 / 120) - 1) and under[0] == pytest.approx(-0.2)
    d = pd.DataFrame({"date": ["2025-01-01", "2025-11-01"], "over": [1, 0], "fair": [0.5, 0.5], "px_over": [-110, -110], "px_under": [-110, 120], "ret_over": [100 / 110, -1], "ret_under": [-1, 1.2],
                      "open": [20.5, 9.5], "last": [20.5, 12.5]})
    r = L.prop_record(d, np.array([0.6, 0.4]))
    assert (r["before"]["lines"], r["exam"]["lines"], r["every"]["picks"]["n"], r["every"]["still"]["n"]) == (1, 1, 2, 1)
    assert r["exam"]["picks"]["ret"] == pytest.approx(1.2) and r["every"]["picks"]["overs"] == 0.5


def test_line_record_counts_only_decided_games():
    r = L.line_record([3, -3, 0.1, 3, np.nan], [5, 5, 5, 0, 5], pd.Series(["2024-01-01", "2024-01-01", "2025-11-01", "2025-11-01", "2025-11-01"]), 12.8)
    assert (r["every"]["n"], r["every"]["k"], r["exam"]["n"], r["picks"]["n"], r["exam_picks"]["n"]) == (3, 2, 1, 2, 0)


def test_elimination_games_skip_game_seven():
    home = [("NY", 10)] * 3 + [("NY", -10)] * 3 + [("NY", 5)]       # NY leads 3-0, loses three, then plays game 7
    g = pd.DataFrame([{"type": "post", "season": 2026, "home": t, "away": "BOS", "margin": m, "cover": m - 2.5} for t, m in home])
    x = M.facing_elimination(g)
    assert x.tolist() == [12.5, 12.5, 12.5], "BOS faces elimination in games 4 to 6 and covers each time"


def test_near_misses_counts_equal_bands():
    g = pd.DataFrame({"sp_close": [-12, -12, -12, 12, -12, -4], "margin": [5, 20, 30, -3, -8, 2]})
    g["eid"] = list("abcdef")
    short, covered = M.near_misses(g)
    assert (short["k"], short["n"]) == (2, 3) and (covered["k"], covered["n"]) == (2, 5)
    short, covered = M.near_misses(g, {"a"})
    assert (short["k"], short["n"]) == (1, 2) and covered["n"] == 5, "an overtime win still counts as a bet, but not as easing off"


def test_overtime_does_not_look_like_easing_off():
    """Fair games: margins are symmetric around the spread, ties go to overtime and end close."""
    rng, n = np.random.default_rng(4), 60000
    margin = np.round(rng.normal(12, 12.6, n))
    tied = margin == 0
    margin[tied] = rng.choice([-5, -3, 3, 5, 7, 9], tied.sum())
    g = pd.DataFrame({"eid": [str(i) for i in range(n)], "sp_close": -12.0, "margin": margin})
    logs = pd.DataFrame({"eid": np.repeat(g["eid"], 2), "team": ["NY", "BOS"] * n, "min": np.repeat(np.where(tied, 265.0, 240.0), 2)})
    extra = M.overtime(logs)
    assert len(extra) == tied.sum()
    assert abs(M.near_misses(g, extra)[0]["rate"] - 0.5) < 0.01


def test_both_sides_of_a_game():
    x = M.both_sides(frame(tix_home=70, mon_home=40, sp_open=1.5, sp_close=3.5))      # NY lost by 10
    home, away = x.iloc[0], x.iloc[1]
    assert (home["tickets"], home["money"], home["move"], home["cover_by"]) == (70, 40, 2, -6.5)
    assert (away["tickets"], away["money"], away["move"], away["cover_by"]) == (30, 60, -2, 6.5)


def test_referees_keep_one_record_when_a_name_changes():
    d = pd.DataFrame({"date": ["2023-01-01", "2024-01-01", "2025-01-01"], "ref1": ["Cheryl Flores", "Che Flores", "Sha'Rae Mitchell"], "ref2": ["Sharae Mitchell", None, "Che Flores"], "ref3": None})
    r = h.one_name_each(d)
    assert r["ref1"].tolist() == ["Che Flores", "Che Flores", "Sha'Rae Mitchell"] and r["ref2"].fillna("").tolist() == ["Sha'Rae Mitchell", "", "Che Flores"]


def test_months_need_lines_for_most_games():
    g = pd.DataFrame({"eid": [str(i) for i in range(12)], "date": ["2024-10-25"] * 4 + ["2024-11-10"] * 4 + ["2024-12-10"] * 4})
    p = pd.DataFrame({"eid": [str(i) for i in (0, 1, 2, 4, 5, 8) for _ in range(12)]})
    assert M.prop_periods(p, g) == [["2024-10", "2024-11"]]


def test_losing_a_play_in_game_is_not_elimination():
    m = pd.DataFrame([("2026-04-14", "PHX", "POR", 100, 110), ("2026-04-17", "PHX", "GS", 120, 110), ("2026-04-14", "MIA", "CHI", 90, 99)], columns=["date", "home", "away", "hs", "as"]).assign(season=2026, type="post")
    assert facts.last_meeting("PHX", "POR", m, "2026-10-21")["eliminated"] is False
    assert facts.last_meeting("CHI", "MIA", m, "2026-10-21")["eliminated"] is True


def outage(monkeypatch, hurt, played=True):
    """One game's card with every outside source faked; `hurt` is the injury list, or None when it is down."""
    def down(*a, **k):
        raise SourceError("down")
    for name, value in (("news", []), ("prop_rows", []), ("ref_rows", []), ("ref_records", {})):
        monkeypatch.setattr(facts, name, lambda *a, v=value: v)
    monkeypatch.setattr(facts, "injuries", down if hurt is None else lambda: hurt)
    monkeypatch.setattr(facts, "fetch_market_day", down)
    monkeypatch.setattr(facts.learn, "all_games", lambda m: m)
    monkeypatch.setattr(weather, "get_json", down)
    dates = [f"2026-11-{d:02d}" for d in range(1, 13)] if played else [f"2026-03-{d:02d}" for d in range(1, 13)]
    season = 2027 if played else 2026
    m = pd.DataFrame({"date": dates, "season": season, "type": "reg", "home": "NY", "away": "BOS", "hs": 110, "as": 100})
    logs = pd.DataFrame([{"pid": pid, "eid": d, "date": d, "season": season, "team": team, "opp": opp, "min": 34.0, "pts": 25.0, "reb": 5, "ast": 5, "usual": 25.0}
                         for d in dates for pid, team, opp, until in (("1", "NY", "BOS", 8), ("2", "NY", "BOS", 12), ("3", "BOS", "NY", 12)) if int(d[-2:]) <= until])
    roster = [{"pid": p, "name": n, "team": t, "dob": "2000-01-01", "birth_city": None, "birth_country": None} for p, n, t in (("1", "Hurt Star", "NY"), ("2", "Fit Star", "NY"), ("3", "Old Friend", "BOS"))]
    bios = {"3": {"stints": [{"team": "NY", "start": 2020, "end": 2024}, {"team": "BOS", "start": 2024, "end": None}]}}
    ev = {"eid": "g", "start": "2026-11-14T00:00Z" if played else "2026-10-21T00:00Z", "date": "2026-11-13" if played else "2026-10-20", "home": "NY", "away": "BOS", "neutral": True, "city": "Atlantis",
          "region": None, "venue": "", "tv": None, "home_rec": "", "away_rec": "", "note": None, "state": "pre", "status": "STATUS_SCHEDULED", "hs": None, "as": None}
    status = {}
    cards, *_ = facts.build(facts.parse_time(ev["start"]), [ev], [ev], m, {"logs": logs, "back": pd.DataFrame()}, bios, roster, lambda name, ok, bad: status.update({name: ok}))
    return cards[0], status


OUT = {"1": {"name": "Hurt Star", "team": "NY", "status": "Out", "updated": None, "what": "right knee", "back": None, "url": ""}}


def test_without_the_injury_list_nobody_is_said_to_be_back(monkeypatch):
    card, status = outage(monkeypatch, None)
    assert card["injuries_known"] is False and card["returning"] == [] and not any("could be back" in t["text"] for t in card["top"])
    assert any("Old Friend faces a former team" in t["text"] and "if healthy" in t["text"] for t in card["top"])
    assert card["lines_known"] is False and not status["injury reports"] and not status["live betting splits"]
    card, _ = outage(monkeypatch, OUT)
    assert card["out"][0]["missed"] == 4 and not any("if healthy" in t["text"] for t in card["top"])


def test_an_unknown_city_gets_no_borrowed_weather_or_miles(monkeypatch):
    card, status = outage(monkeypatch, OUT)
    assert card["weather"] is None and card["alt"] is None and card["state"]["NY"]["miles"] is None and not status["weather"]
    assert weather.place("NY", True, "Paris")[2] == "Europe/Paris", "known neutral cities need no lookup"


def test_one_request_brings_every_forecast(monkeypatch):
    asked = []

    def fake(url, params, **k):
        asked.append(params)
        hours = [f"2026-11-{d:02d}T{t:02d}:00" for d in (12, 13) for t in range(24)]
        return [{"hourly": {"time": hours, "temperature_2m": [float(lat[:2])] * 48, "snowfall": [0.1] * 48, "wind_speed_10m": [5.0] * 48, "wind_gusts_10m": [9.0] * 48, "weather_code": [0] * 48}}
                for lat in params["latitude"].split(",")]
    monkeypatch.setattr(weather, "get_json", fake)
    ny, la = weather.place("NY", False, None), weather.place("LAL", False, None)
    r = weather.forecasts([("a", ny, "2026-11-13T20:10Z"), ("b", la, "2026-11-13T21:00Z"), ("c", ny, "2026-11-13T22:00Z")])
    assert len(asked) == 1 and (r["a"]["temp"], r["b"]["temp"], r["c"]["temp"]) == (40, 34, 40) and r["a"]["snow"] == 2.5 and r["a"]["harsh"]


def test_a_busy_weather_service_leaves_the_last_forecast(monkeypatch, tmp_path):
    (tmp_path / "facts.json").write_text('{"games": [{"eid": "g", "weather": {"temp": 50, "harsh": false}}]}', encoding="utf-8")
    monkeypatch.setattr(facts, "SITE_DATA", tmp_path)
    monkeypatch.setattr(weather, "place", lambda *a: (40.0, -74.0, "America/New_York", 10))
    card, status = outage(monkeypatch, OUT)
    assert card["weather"]["temp"] == 50 and not status["weather"]


def test_before_the_season_nobody_played_last_game(monkeypatch):
    card, _ = outage(monkeypatch, OUT, played=False)
    assert card["out"][0]["missed"] is None and card["out"][0]["old_avg"]


def test_a_missing_roster_falls_back_to_last_time():
    bios = {"1": {"name": "A", "team": "NY", "stints": []}, "2": {"name": "B", "team": "BOS", "stints": []}, "3": {"name": "C", "team": "NY", "stints": []}}
    have = [{"pid": "2", "name": "B", "team": "BOS"}, {"pid": "3", "name": "C", "team": "BOS"}]      # C was traded, New York's roster is down
    assert [(p["pid"], p["team"]) for p in players.fill_rosters(have, bios)] == [("2", "BOS"), ("3", "BOS"), ("1", "NY")]


def test_old_lines_are_settled_by_a_third_source():
    import importlib.util
    spec = importlib.util.spec_from_file_location("backfill_old", h.HISTORY.parent.parent / "scripts" / "backfill_old.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    d = pd.DataFrame({"books": [9, 9, 9, 0], "sp_open": [-12.5, -5.5, -4, 3], "sp_close": [-8.5, -5, -4, 3], "s": [-12.5, 6.5, -4.5, np.nan], "s3": [-8.5, 6.5, -4, np.nan],
                      "tot_open": 210.0, "tot_close": 210.0, "t": 210.0, "t3": 210.0, "ml_home": [-1020, 240, -180, np.nan], "ml_away": [820, -260, 160, np.nan]})
    r = b.settle(d)
    assert r["sp_close"].tolist() == [-8.5, 6.5, -4, 3] and np.isnan(r["ml_home"][0]) and r["ml_home"][1] == 240
    assert r["sp_open"][0] == -12.5 and np.isnan(r["sp_open"][1]), "a swapped sign takes the opener with it"


def test_late_prices_are_paid_at_the_last_price():
    d = pd.DataFrame({"date": ["2025-11-01"] * 3, "over": [0, 0, 0], "fair": 0.5, "px_over": -110, "px_under": -110, "ret_over": -1.0, "ret_under": 100 / 110,
                      "open": [20.5, 9.5, 5.5], "last": [20.5, 9.5, 6.5], "now_over": [110, -110, -110], "now_under": [-140, -110, -110]})
    r = L.prop_record(d, np.array([0.45, 0.45, 0.45]))["late"]
    assert r["lines"] == 2 and r["opening"]["n"] == r["kept"]["n"] == 2, "a line whose number moved is no longer the same bet"
    assert r["opening"]["ret"] == pytest.approx(100 / 110) and r["kept"]["ret"] == pytest.approx((100 / 140 + 100 / 110) / 2)
    assert r["picks"]["n"] == 1, "at -140 a 55% under is no longer worth it"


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
    f = M.player_frames(m, {"7": {"stints": [{"team": "MIN", "start": 2015, "end": 2024}, {"team": "NY", "start": 2024, "end": None}]}}, logs)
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


def bet(value, price, side=None, pid="7"):
    return {"type": {"name": "Total Points"}, "athlete": {"$ref": f"x/athletes/{pid}?a"}, "open": {"target": {"value": value}, **({side: {}} if side else {})}, "current": {},
            "odds": {"american": {"open": price, "value": "-135"}}}


def test_main_player_line_is_picked_from_the_labelled_pair(monkeypatch):
    ev = {"eid": "1", "date": "2024-12-25", "start": "2024-12-25T20:00Z"}
    assert "Total Points" in h.STATS

    def rows(*items):
        monkeypatch.setattr(h, "get_json", lambda *a, **k: {"items": list(items), "pageCount": 1})
        return [(r["open"], r["px_over"], r["px_under"]) for r in h.prop_rows(ev)]

    assert rows(bet(24.5, "-120"), bet(24.5, "+100")) == [(24.5, -120, 100)]
    assert h.prop_rows(ev)[0]["now_over"] == -135
    assert rows(bet(30, "+260"), bet(24.5, "+100", "under"), bet(24.5, "-120", "over"), bet(20, "-300")) == [(24.5, -120, 100)]
    assert rows(bet(24.5, "-120"), bet(30.5, "+260")) == [], "two different numbers and no labels: the main line is unknown"
    assert rows(bet(24.5, "-120", "over"), bet(24.5, "+100", "under"), bet(30.5, "+260", "over"), bet(30.5, "-350", "under")) == []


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
