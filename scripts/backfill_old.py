"""One-time download of the seasons before betting splits began, plus player lines the first download missed.

  python scripts/backfill_old.py games <dir>       2011-12 to 2022-23 games with lines -> oldgames.csv
                                                   (run `scripts/backfill.py archive` first; its file can be deleted afterwards)
  python scripts/backfill_old.py boxes <dir>       every player's box scores           -> oldlogs.csv.gz, playerlogs.csv, careers.csv
  python scripts/backfill_old.py refs              officials, 2015-16 to 2022-23       -> refs.csv
  python scripts/backfill_old.py props <part>      player lines: 2023, 2024 or 2025 (season they belong to, see PARTS) -> oldprops.csv.gz

<dir> holds pb_YYYY.parquet and sc_YYYY.parquet: espn_nba_player_boxscores and espn_nba_schedules from
github.com/sportsdataverse/sportsdataverse-data (CC BY 4.0). Needs pyarrow, which the daily job does not.
"""
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scraper import history as h  # noqa: E402
from scraper.common import BY_ESPN, HISTORY, et_date  # noqa: E402

OLD = range(2012, 2024)
NOT_BOOKS = {"21", "23", "37", "44", "46", "48", "59", "2000", "1001", "1002", "1003", "1004", "1005"}      # projections, averages, openers and live odds
PROJECTIONS = {"1001", "1002", "1003", "1004"}


def schedule(folder, years) -> pd.DataFrame:
    out = []
    for y in years:
        s = pd.read_parquet(Path(folder) / f"sc_{y}.parquet")
        s = s[s["status_type_completed"].astype(bool) & s["season_type"].isin([2, 3, 5])]
        for c in ("broadcast_market", "broadcast_name"):
            s[c] = s[c] if c in s else None
        d = pd.DataFrame({"eid": s["game_id"].astype("int64").astype(str), "start": s["date"].astype(str), "season": y,
                          "type": np.where(s["season_type"] == 2, "reg", "post"),
                          "home": [BY_ESPN.get(str(int(x))) for x in s["home_id"]], "away": [BY_ESPN.get(str(int(x))) for x in s["away_id"]],
                          "hs": pd.to_numeric(s["home_score"]), "as": pd.to_numeric(s["away_score"]), "neutral": s["neutral_site"].astype(int),
                          "tv": np.where(s["broadcast_market"] == "national", s["broadcast_name"], None)})
        out.append(d.dropna(subset=["home", "away"]))
    d = pd.concat(out).drop_duplicates("eid")
    d["date"] = d["start"].map(et_date)
    return d[(d["hs"] > 50) & (d["as"] > 50)]


def fetch_odds(eid):
    j = h.get_json(f"{h.CORE}/events/{eid}/competitions/{eid}/odds", {"limit": 100}, missing_ok=True) or {}
    return eid, [[str(x["provider"]["id"]), x["provider"].get("name"), x.get("spread"), x.get("overUnder"),
                  (x.get("homeTeamOdds") or {}).get("moneyLine"), (x.get("awayTeamOdds") or {}).get("moneyLine")] for x in j.get("items") or []]


def closing(books):
    """Middle closing line across real sportsbooks, with the moneyline of the book closest to it."""
    b = [x for x in books if x[0] not in NOT_BOOKS and x[2] is not None and abs(x[2]) <= 30]
    if not b:
        return 0, None, None, None, None
    sp = round(statistics.median(x[2] for x in b) * 2) / 2
    tot = [x[3] for x in b if x[3] and 150 <= x[3] <= 280]
    ml = sorted(((abs(x[2] - sp), x[4], x[5]) for x in b if x[4] and x[5] and abs(x[4]) >= 100 and abs(x[5]) >= 100), key=lambda x: x[0])
    return len(b), sp, round(statistics.median(tot) * 2) / 2 if tot else None, *(ml[0][1:] if ml else (None, None))


def settle(d: pd.DataFrame) -> pd.DataFrame:
    """Archive numbers far from several books. Most are typing errors, but ESPN saved some books before late injury news,
    and there teamrankings (which kept updating) sides with the archive. The archive then stays and the books' stale moneyline goes."""
    for close, book, third, opened, far in (("sp_close", "s", "s3", "sp_open", 3), ("tot_close", "t", "t3", "tot_open", 6)):
        apart = d[close].notna() & d[book].notna() & (d["books"] >= 3) & ((d[close] - d[book]).abs() >= far)
        stale = apart & ((d[third] - d[close]).abs() <= (d[third] - d[book]).abs())
        wrong = apart & ~stale
        print(close, "missing", int(d[close].isna().sum()), "filled", int((d[close].isna() & d[book].notna()).sum()), "corrected", int(wrong.sum()), "archive kept", int(stale.sum()))
        d[close] = d[book].where(wrong | d[close].isna(), d[close])
        d.loc[wrong & ((d[opened] - d[close]).abs() >= far), opened] = np.nan      # the opener carries the same mistake
        if close == "sp_close":
            d.loc[stale, ["ml_home", "ml_away"]] = np.nan
    return d


def games(folder):
    s = schedule(folder, OLD)
    a = pd.read_csv(HISTORY / "archive_2011_2022.csv").rename(columns={"hs": "hs2", "as": "as2"})
    late = a["date"].between("2019-08-01", "2019-10-15")      # the 2020 bubble, filed under the wrong year
    a.loc[late, "date"] = "2020" + a.loc[late, "date"].str[4:]
    d = s.merge(a, on=["date", "home", "away"], how="left")
    print("games", len(d), "with archive lines", d.sp_close.notna().sum(), "of", len(a), "archive rows")
    bad = d["hs2"].notna() & ((d["hs"] != d["hs2"]) | (d["as"] != d["as2"]))
    print("scores that disagree with the archive:", int(bad.sum()))
    d.loc[bad, ["sp_open", "sp_close", "tot_open", "tot_close"]] = np.nan
    cache = Path(folder) / "odds.json"      # every book's line for every game, fetched once
    odds = json.loads(cache.read_text()) if cache.exists() else {}
    got, fail = h.pool(fetch_odds, [e for e in d["eid"] if e not in odds], 8)
    odds.update(dict(got))
    cache.write_text(json.dumps(odds))
    print("odds requests", len(got), "failed", len(fail), fail[:2])
    e = pd.DataFrame([(k, *closing(v)) for k, v in odds.items()], columns=["eid", "books", "s", "t", "ml_home", "ml_away"]).set_index("eid")
    d = d.set_index("eid").join(e)
    both = d.dropna(subset=["sp_close", "s"])
    print(f"archive vs sportsbooks on {len(both)} games: spread within 1 {((both.sp_close - both.s).abs() <= 1).mean():.1%}, total within 2 {((both.tot_close - both.t).abs() <= 2).mean():.1%}")
    third = {k: next((x[2:4] for x in v if x[0] == "1002"), [None, None]) for k, v in odds.items()}
    d["s3"], d["t3"] = (pd.to_numeric(pd.Series([third[k][i] for k in d.index], index=d.index)) for i in (0, 1))
    d = settle(d)
    clash = (d["sp_close"].abs() >= 1.5) & d["ml_home"].notna() & (np.sign(d["sp_close"]) != np.where(d["ml_home"] < d["ml_away"], -1, 1))
    print("spread and moneyline still name different favourites, dropped:", int(clash.sum()))
    d.loc[clash, ["sp_open", "sp_close"]] = np.nan
    # Some 2012-13 games have no real sportsbook on file, only projections. Those cannot replace a line, but they expose a swapped sign.
    guess = pd.Series({k: statistics.median(x[2] for x in v if x[0] in PROJECTIONS and x[2] is not None) if any(x[0] in PROJECTIONS and x[2] is not None for x in v) else np.nan
                       for k, v in odds.items()}).reindex(d.index)
    swapped = (d["books"].fillna(0) == 0) & (d["sp_close"] * guess < 0) & ((d["sp_close"] - guess).abs() >= 8)
    print("sign swapped in the archive, dropped:", int(swapped.sum()))
    d.loc[swapped, ["sp_open", "sp_close"]] = np.nan
    d = d.reset_index()
    cols = ["eid", "date", "start", "type", "season", "home", "away", "hs", "as", "neutral", "tv", "sp_open", "sp_close", "tot_open", "tot_close", "ml_home", "ml_away"]
    d = h.save(d, HISTORY / "oldgames.csv", cols, ["eid"], ["start", "eid"])
    print(d.groupby("season")[["eid", "sp_open", "sp_close", "tot_close", "ml_home"]].count())


def box_table(folder, years) -> pd.DataFrame:
    out = []
    for y in years:
        d = pd.read_parquet(Path(folder) / f"pb_{y}.parquet", columns=["game_id", "season", "season_type", "game_date_time", "athlete_id", "team_id", "opponent_team_id", "minutes", "points", "rebounds", "assists"])
        d = d[d["season_type"].isin([2, 3, 5]) & (d["minutes"] > 0) & d["athlete_id"].notna()]
        out.append(pd.DataFrame({"pid": d["athlete_id"].astype("int64").astype(str), "eid": d["game_id"].astype("int64").astype(str),
                                 "date": d["game_date_time"].dt.tz_convert("America/New_York").dt.strftime("%Y-%m-%d"), "season": y,
                                 "team": d["team_id"].astype("int64").astype(str).map(BY_ESPN), "opp": d["opponent_team_id"].astype("int64").astype(str).map(BY_ESPN),
                                 "min": d["minutes"], "pts": d["points"], "reb": d["rebounds"], "ast": d["assists"]}).dropna(subset=["team", "opp"]))
    return pd.concat(out).drop_duplicates(["pid", "eid"])


def boxes(folder):
    every = box_table(folder, range(2003, 2028))
    print(every.groupby("season").agg(rows=("pid", "size"), games=("eid", "nunique")).T.to_string())
    h.save(every[every["season"].isin(OLD)], HISTORY / "oldlogs.csv.gz", h.LOG_COLS, ["pid", "eid"], ["date", "eid", "pid"])
    c = every.groupby(["pid", "team"], as_index=False)["date"].min()
    c.sort_values(["pid", "date"]).to_csv(HISTORY / "careers.csv", index=False, lineterminator="\n")
    have, new = h.load(h.LOGS, h.LOG_COLS), every[every["season"] >= 2024]
    both = have.merge(new, on=["pid", "eid"], suffixes=("", "2"))
    print("current rows", len(have), "also in the open data", len(both), "same points", f"{(both.pts == both.pts2).mean():.4%}", "same minutes", f"{(both['min'] == both.min2).mean():.4%}",
          "same date and team", f"{((both.date == both.date2) & (both.team == both.team2)).mean():.4%}")
    d = h.save(pd.concat([new, have]), h.LOGS, h.LOG_COLS, ["pid", "eid"], ["date", "eid", "pid"])      # our own rows win
    print("player-games since 2023:", len(have), "->", len(d), "| older:", int(every["season"].isin(OLD).sum()), "| careers", len(c))


def refs():
    g = pd.read_csv(HISTORY / "oldgames.csv", dtype={"eid": str})
    days = sorted(g[g["season"] >= 2016]["date"].unique())
    got, fail = h.pool(h.ref_rows, days, 5)
    print("ref days", len(days), "failed", len(fail), fail[:2])
    d = h.save(pd.concat([h.load(h.REFS, h.REF_COLS), pd.DataFrame([r for x in got for r in x])]), h.REFS, h.REF_COLS, ["date", "home", "away"], ["date", "home"])
    print("games with officials", len(d), d["date"].min())


# part: (first day, last day, books in order of preference)
PARTS = {"2023": ("2022-10-01", "2023-07-01", ("40", "45", "47")), "2024": ("2023-10-01", "2023-12-31", ("40", "45", "47")),
         "2025": ("2024-10-01", "2025-07-01", ("58",)), "2026": ("2025-10-01", "2026-07-01", ("58",))}


def props(part):
    a, b, books = PARTS[part]
    g = pd.concat([pd.read_csv(HISTORY / "oldgames.csv", dtype={"eid": str}), pd.read_csv(h.MARKET, dtype={"eid": str})])
    g = g[g["date"].between(a, b) & g["eid"].notna()]
    have = h.load(h.PROPS, h.PROP_COLS)
    known = have.groupby("eid").size()
    todo = [{"eid": e, "date": d, "start": s} for e, d, s in zip(g["eid"], g["date"], g["start"]) if known.get(e, 0) < 10]

    def one(ev):
        seen = {}
        for bk in books:
            for r in h.prop_rows(ev, bk):
                seen.setdefault((r["pid"], r["stat"]), r)
        return list(seen.values())

    got, fail = h.pool(one, todo, 6)
    d = pd.DataFrame([r for x in got for r in x])
    d.to_csv(sys.argv[3] if len(sys.argv) > 3 else HISTORY / f"props_{part}.part.csv", index=False)
    print(part, "games", len(todo), "failed", len(fail), fail[:2], "lines", len(d))
    if len(d):
        print(d.groupby([d.date.str[:7], "stat"]).size().unstack().T.to_string(), "\n", d["book"].value_counts().to_dict())


if __name__ == "__main__":
    t = time.time()
    {"games": games, "boxes": boxes, "refs": refs, "props": props}[sys.argv[1]](*sys.argv[2:3])
    print(f"{sys.argv[1]} done in {time.time() - t:.0f}s")
