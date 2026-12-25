"""One-time download of the seasons before betting splits began, plus player lines the first download missed.

  python scripts/backfill_old.py games <dir>       2011-12 to 2022-23 games with lines -> oldgames.csv
                                                   (run `scripts/backfill.py archive` first; its file can be deleted afterwards)
  python scripts/backfill_old.py boxes <dir>       every player's box scores           -> oldlogs.csv.gz, playerlogs.csv, careers.csv
  python scripts/backfill_old.py refs              officials, 2015-16 to 2022-23       -> refs.csv
  python scripts/backfill_old.py props <part>      player lines: 2023, 2024 or 2025 (season they belong to, see PARTS) -> oldprops.csv.gz

<dir> holds pb_YYYY.parquet and sc_YYYY.parquet: espn_nba_player_boxscores and espn_nba_schedules from
github.com/sportsdataverse/sportsdataverse-data (CC BY 4.0). Needs pyarrow, which the daily job does not.
"""
import datetime as dt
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
BOOKS = ("58", "40", "45", "47", "41", "50", "53", "36")      # one entry per company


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


def closing(eid):
    """Middle closing line across books, with the moneyline of the book closest to it."""
    j = h.get_json(f"{h.CORE}/events/{eid}/competitions/{eid}/odds", missing_ok=True) or {}
    items = {str(x["provider"]["id"]): x for x in j.get("items") or []}
    b = [items[k] for k in BOOKS if k in items and items[k].get("spread") is not None and abs(items[k]["spread"]) <= 30]
    if not b:
        return eid, None, None, None, None
    sp = round(statistics.median(x["spread"] for x in b) * 2) / 2
    tot = [x["overUnder"] for x in b if x.get("overUnder") and 150 <= x["overUnder"] <= 280]
    ml = [(abs(x["spread"] - sp), (x.get("homeTeamOdds") or {}).get("moneyLine"), (x.get("awayTeamOdds") or {}).get("moneyLine")) for x in b]
    ml = sorted((x for x in ml if x[1] and x[2] and abs(x[1]) >= 100 and abs(x[2]) >= 100), key=lambda x: x[0])
    return eid, sp, round(statistics.median(tot) * 2) / 2 if tot else None, *(ml[0][1:] if ml else (None, None))


def games(folder):
    s = schedule(folder, OLD)
    a = pd.read_csv(HISTORY / "archive_2011_2022.csv").rename(columns={"hs": "hs2", "as": "as2"})
    d = s.merge(a, on=["date", "home", "away"], how="left")
    print("games", len(d), "with archive lines", d.sp_close.notna().sum(), "of", len(a), "archive rows")
    bad = d["hs2"].notna() & ((d["hs"] != d["hs2"]) | (d["as"] != d["as2"]))
    print("scores that disagree with the archive:", int(bad.sum()))
    d.loc[bad, ["sp_open", "sp_close", "tot_open", "tot_close"]] = np.nan
    check = d[d["sp_close"].notna()].sample(150, random_state=5)["eid"].tolist()
    need = d[d["sp_close"].isna()]["eid"].tolist()
    got, fail = h.pool(closing, need + check, 8)
    print("odds requests", len(need) + len(check), "failed", len(fail), fail[:2])
    e = pd.DataFrame(got, columns=["eid", "s", "t", "ml_home", "ml_away"]).set_index("eid")
    c = d[d["eid"].isin(check)].set_index("eid").join(e[["s", "t"]]).dropna(subset=["s"])
    print(f"archive vs ESPN on {len(c)} games: spread within 1 {((c.sp_close - c.s).abs() <= 1).mean():.0%}, total within 2 {((c.tot_close - c.t).abs() <= 2).mean():.0%}")
    d = d.set_index("eid").join(e)
    d["sp_close"], d["tot_close"] = d["sp_close"].fillna(d["s"]), d["tot_close"].fillna(d["t"])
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
