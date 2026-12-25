"""One-time download of the history files. The daily job only tops them up afterwards.

  python scripts/backfill.py market [raw_dir]   scores, lines, betting splits, officials
  python scripts/backfill.py players            team history and game logs for current rosters
  python scripts/backfill.py props              sportsbook player lines
  python scripts/backfill.py openers            2023-24 opening lines from ESPN
  python scripts/backfill.py archive <file>     2011-2022 lines from flancast90/sportsbookreview-scraper (MIT)

raw_dir may hold already downloaded responses (an_raw/YYYYMMDD.json.gz, ref_raw/YYYY-MM-DD.json.gz).
"""
import datetime as dt
import gzip
import json
import statistics
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scraper import history as h  # noqa: E402
from scraper import players  # noqa: E402
from scraper.common import ET, HISTORY, TEAMS, now_utc, season_of  # noqa: E402

TODAY = now_utc().astimezone(ET).date()
FIRST = dt.date(2023, 10, 24)


def days():
    d = FIRST
    while d <= TODAY:
        if not (d.month in (7, 8, 9) or (d.month == 6 and d.day > 25)):
            yield d.isoformat()
        d += dt.timedelta(days=1)


def events():
    months = sorted({d[:4] + d[5:7] for d in days()})
    got, bad = h.pool(h.month_events, months, 4)
    assert not bad, bad
    return [e for x in got for e in x]


def market(raw=None):
    raw = Path(raw) if raw else None

    def splits(d):
        f = raw and raw / "an_raw" / f"{d.replace('-', '')}.json.gz"
        return h.market_rows(json.load(gzip.open(f)) if f and f.exists() else h.fetch_market_day(d))

    def refs(d):
        f = raw and raw / "ref_raw" / f"{d}.json.gz"
        return h.ref_rows(d, json.load(gzip.open(f)) if f and f.exists() else None)

    got, bad = h.pool(splits, days(), 5)
    print("market days", len(got), "failed", bad[:3])
    df = pd.DataFrame(h.finished([r for x in got for r in x])).reindex(columns=h.MARKET_COLS)
    ev = events()
    df = h.save(h.attach_events(df, ev), h.MARKET, h.MARKET_COLS, ["id"], ["start", "id"])
    got, bad = h.pool(refs, days(), 4)
    print("ref days", len(got), "failed", bad[:3])
    r = h.save(pd.DataFrame([x for y in got for x in y]), h.REFS, h.REF_COLS, ["date", "home", "away"], ["date", "home"])
    fin = [e for e in ev if e["state"] == "post" and e["status"] == "STATUS_FINAL"]
    print("market rows", len(df), "| ESPN finals", len(fin), "| matched to ESPN", df.eid.notna().sum(), "| refs", len(r))


def player_logs():
    roster = players.rosters()[0]
    ids = [p["pid"] for p in roster]
    print("rostered players", len(ids))
    bios, bad = players.team_histories(roster, {})
    print("team histories", len(bios), "failed", bad[:3])
    players.save_bios(bios)
    jobs = [(p["pid"], s) for p in roster for s in range(season_of(FIRST.isoformat()), season_of(TODAY.isoformat()) + 1)
            if s >= season_of(TODAY.isoformat()) - (p.get("exp") or 0)]
    got, bad = h.pool(lambda j: h.athlete_log(*j), jobs, 8)
    print("log requests", len(jobs), "failed", len(bad), bad[:3])
    df = h.save(pd.DataFrame([r for x in got for r in x]), h.LOGS, h.LOG_COLS, ["pid", "eid"], ["date", "eid", "pid"])
    print("player-games", len(df), df.date.min(), df.date.max())


def props():
    ev = [e for e in events() if e["state"] == "post" and e["status"] == "STATUS_FINAL"]
    jobs = [(e, "58") for e in ev if e["date"] < "2024-07-01"] + [(e, "100") for e in ev if e["date"] >= "2025-12-01"]
    got, bad = h.pool(lambda j: h.prop_rows(*j), jobs, 7)
    print("prop requests", len(jobs), "failed", len(bad), bad[:3])
    df = h.save(pd.DataFrame([r for x in got for r in x]), h.PROPS, h.PROP_COLS, ["eid", "pid", "stat"], ["date", "eid", "pid", "stat"])
    print("player lines", len(df)); print(df.groupby([df.date.str[:7], "stat"]).size().unstack())


def openers():
    """Fill opening lines the main source lacks (2023-24) from ESPN's archive, after checking the two agree elsewhere."""
    m = h.load(h.MARKET, h.MARKET_COLS)

    def num(d, *path):
        for k in path:
            d = (d or {}).get(k)
        try:
            return float(str(d).replace("+", "").lower().replace("pk", "0").replace("even", "0"))
        except (TypeError, ValueError):
            return None

    def one(eid):
        j = h.get_json(f"{h.CORE}/events/{eid}/competitions/{eid}/odds", missing_ok=True) or {}
        items = {str(x["provider"]["id"]): x for x in j.get("items") or []}
        # Any single book has some junk openers in this archive, so take the middle value across books (each company once).
        books = [items[b] for b in ("58", "40", "47", "45", "50", "41", "53", "36") if b in items]
        sp = [v for v in (num(x, "homeTeamOdds", "open", "pointSpread", "american") for x in books) if v is not None and abs(v) <= 30]
        tot = [v for v in (num(x, "open", "total", "american") for x in books) if v is not None and 180 <= v <= 280]
        mid = lambda v: round(statistics.median(v) * 2) / 2 if v else None
        return eid, mid(sp), mid(tot), len(sp)

    def grab(ids):
        got, bad = h.pool(one, ids, 8)
        assert len(bad) < 0.02 * len(ids) + 1, bad[:3]
        return {e: (s, t, n) for e, s, t, n in got}

    both = m[(m["season"] == 2025) & m["sp_open"].notna()].sample(100, random_state=3)
    chk = grab(list(both["eid"]))
    gap = pd.Series([abs(chk[e][0] - s) for e, s in zip(both["eid"], both["sp_open"]) if chk[e][0] is not None])
    print(f"agreement on {len(gap)} shared games: same {(gap == 0).mean():.0%}, within 1 point {(gap <= 1).mean():.0%}, biggest gap {gap.max()}")
    need = m[m["season"] == 2024]      # the main source has no openers at all for this season
    got = grab(list(need["eid"]))
    for i in need.index:
        s, t, n = got.get(m.at[i, "eid"], (None, None, 0))
        if s is not None:
            m.at[i, "sp_open"] = None if n == 1 and abs(s - m.at[i, "sp_close"]) >= 8 else s      # one book, far from the close: junk
        if t is not None:
            m.at[i, "tot_open"] = t
    h.save(m, h.MARKET, h.MARKET_COLS, ["id"], ["start", "id"])
    print("filled spreads", len(need) - m.loc[need.index, "sp_open"].isna().sum(), "totals", len(need) - m.loc[need.index, "tot_open"].isna().sum(), "of", len(need))


def archive(path):
    nick = {t["nick"].replace(" ", ""): a for a, t in TEAMS.items()}
    nick.update({"Trailblazers": "POR", "Seventysixers": "PHI", "GoldenState": "GS", "NewJersey": "BKN"})
    out = []
    for g in json.load(open(path, encoding="utf-8")):
        a, b = (nick.get(str(g[k]).replace(" ", "")) for k in ("home_team", "away_team"))
        num = [g[k] for k in ("home_open_spread", "home_close_spread", "open_over_under", "close_over_under")]
        try:
            hs, as_ = int(g["home_final"]), int(g["away_final"])
            so, sc, to, tc = map(float, num)
        except (TypeError, ValueError):
            continue
        if a and b and abs(so) <= 30 and abs(sc) <= 30 and 150 <= to <= 280 and 150 <= tc <= 280 and hs > 50 and as_ > 50:
            d = str(int(g["date"]))
            out.append((f"{d[:4]}-{d[4:6]}-{d[6:]}", a, b, hs, as_, so, sc, to, tc))
    df = pd.DataFrame(out, columns=["date", "home", "away", "hs", "as", "sp_open", "sp_close", "tot_open", "tot_close"])
    n = len(df)
    df = df.drop_duplicates(["date", "home", "away"]).sort_values(["date", "home"])
    df.to_csv(HISTORY / "archive_2011_2022.csv", index=False, lineterminator="\n")
    print("archive games", len(df), "duplicates dropped", n - len(df))


if __name__ == "__main__":
    t = time.time()
    {"market": market, "players": player_logs, "props": props, "openers": openers, "archive": archive}[sys.argv[1]](*sys.argv[2:])
    print(f"{sys.argv[1]} done in {time.time() - t:.0f}s")
