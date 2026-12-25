"""Builds and extends the results history that every number on the site is based on.

Four plain CSV files in data/history, each only ever extended with finished games:
  market.csv      one row per game: score, opening/closing lines, share of bets and money
  refs.csv        the officials assigned to each game
  playerlogs.csv  one row per player per game (players on a current roster)
  props.csv       sportsbook player lines (points, rebounds, assists)
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt

import pandas as pd

from .common import (BY_AN, BY_ESPN, BY_NBA, ET, HISTORY, TEAMS, et_date, get_json, now_utc, parse_time, season_of)

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"
CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
ACTION = "https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/nba"
OFFICIALS = "https://official.nba.com/wp-json/api/v1/get-game-officials"

MARKET = HISTORY / "market.csv"
REFS = HISTORY / "refs.csv"
LOGS = HISTORY / "playerlogs.csv"
PROPS = HISTORY / "props.csv"

MARKET_COLS = ["id", "eid", "date", "start", "type", "season", "home", "away", "hs", "as", "neutral", "tv",
               "sp_open", "sp_close", "tot_open", "tot_close", "ml_home", "ml_away",
               "tix_home", "mon_home", "tix_over", "mon_over", "mltix_home", "mlmon_home", "bets"]
REF_COLS = ["date", "home", "away", "ref1", "ref2", "ref3"]
LOG_COLS = ["pid", "eid", "date", "season", "team", "opp", "min", "pts", "reb", "ast"]
TEXT_COLS = ["eid", "date", "start", "type", "home", "away", "tv", "ref1", "ref2", "ref3", "pid", "team", "opp", "stat"]
PROP_COLS = ["eid", "date", "pid", "stat", "open", "last", "last_pre", "px_over", "px_under", "book", "now_over", "now_under"]


# ---------- betting market ----------

def _share(offers: list[dict], side: str, kind: str):
    """Percent of tickets or money on one side; None when the source has no real split."""
    got = {}
    for o in offers:
        v = ((o.get("bet_info") or {}).get(kind) or {}).get("percent")
        if v is not None:
            got[o["side"]] = v
    # A missing split is published as 0 and 0. Real splits add up to about 100.
    return got.get(side) if len(got) == 2 and 95 <= sum(got.values()) <= 105 else None


def market_rows(payload: dict) -> list[dict]:
    """Turn one Action Network day into tidy rows. Book 15 is the consensus line, 30 the opener."""
    rows = []
    for g in payload.get("games") or []:
        home, away = BY_AN.get(g["home_team_id"]), BY_AN.get(g["away_team_id"])
        if not home or not away or g.get("type") == "pre":
            continue
        m = g.get("markets") or {}
        now = (m.get("15") or {}).get("event") or {}
        opened = (m.get("30") or {}).get("event") or {}

        def val(ev, market, side, key="value"):
            return next((o.get(key) for o in ev.get(market) or [] if o.get("side") == side and not o.get("is_live")), None)

        box = g.get("boxscore") or {}
        sp, tot, ml = now.get("spread") or [], now.get("total") or [], now.get("moneyline") or []
        date = et_date(g["start_time"])
        rows.append({
            "id": g["id"], "eid": None, "date": date, "start": g["start_time"][:16] + "Z", "type": g.get("type"),
            "season": season_of(date), "home": home, "away": away, "status": g.get("status"),
            "hs": box.get("total_home_points"), "as": box.get("total_away_points"), "neutral": None, "tv": None,
            "sp_open": val(opened, "spread", "home"), "sp_close": val(now, "spread", "home"),
            "tot_open": val(opened, "total", "over"), "tot_close": val(now, "total", "over"),
            "ml_home": val(now, "moneyline", "home", "odds"), "ml_away": val(now, "moneyline", "away", "odds"),
            "tix_home": _share(sp, "home", "tickets"), "mon_home": _share(sp, "home", "money"),
            "tix_over": _share(tot, "over", "tickets"), "mon_over": _share(tot, "over", "money"),
            "mltix_home": _share(ml, "home", "tickets"), "mlmon_home": _share(ml, "home", "money"),
            "bets": g.get("num_bets"),
        })
    return rows


def fetch_market_day(date_iso: str, books: str = "15,30") -> dict:
    return get_json(ACTION, {"bookIds": books, "date": date_iso.replace("-", ""), "periods": "event"}, missing_ok=True) or {}


# ---------- schedule and scores (ESPN) ----------

def month_events(yyyymm: str) -> list[dict]:
    j = get_json(f"{SITE}/scoreboard", {"dates": yyyymm, "limit": 500})
    return [e for e in (parse_event(x) for x in j.get("events", [])) if e]


def parse_event(e: dict) -> dict | None:
    c = e["competitions"][0]
    side = {t["homeAway"]: t for t in c["competitors"]}
    home, away = (BY_ESPN.get(str(side[s]["team"]["id"])) for s in ("home", "away"))
    if not home or not away or e.get("season", {}).get("type") not in (2, 3, 5):
        return None
    v = c.get("venue") or {}
    national = [n for b in c.get("broadcasts") or [] if b.get("market") == "national" for n in b.get("names", [])]

    def rec(t):
        return next((r["summary"] for r in t.get("records") or [] if r.get("type") == "total"), None)

    return {"eid": e["id"], "start": e["date"], "date": et_date(e["date"]), "home": home, "away": away,
            "state": e["status"]["type"]["state"], "status": e["status"]["type"]["name"],
            "hs": _num(side["home"].get("score")), "as": _num(side["away"].get("score")),
            "neutral": bool(c.get("neutralSite")), "venue": v.get("fullName"),
            "city": (v.get("address") or {}).get("city"), "region": (v.get("address") or {}).get("state")
            or (v.get("address") or {}).get("country"),
            "tv": ", ".join(dict.fromkeys(national)), "season_type": e["season"]["type"],
            "note": next((n.get("headline") for n in c.get("notes") or []), None),
            "home_rec": rec(side["home"]), "away_rec": rec(side["away"]), "raw_odds": c.get("odds") or []}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------- officials ----------

def ref_rows(date_iso: str, payload: dict | None = None) -> list[dict]:
    j = payload if payload is not None else get_json(OFFICIALS, {"date": date_iso})
    out = []
    for r in ((j.get("nba") or {}).get("Table") or {}).get("rows") or []:
        home, away = BY_NBA.get(r["home_team_id"]), BY_NBA.get(r["away_team_id"])
        if home and away:
            d = dt.datetime.strptime(r["game_date"], "%m/%d/%Y").date().isoformat()
            out.append({"date": d, "home": home, "away": away,
                        **{f"ref{i}": r.get(f"official{i}") for i in (1, 2, 3)}})
    return out


# ---------- player game logs ----------

def athlete_log(pid: str, season: int) -> list[dict]:
    """Every regular-season and playoff game one player appeared in during a season."""
    j = get_json(f"{WEB}/athletes/{pid}/gamelog", {"season": season}, missing_ok=True) or {}
    names, events, out = j.get("names") or [], j.get("events") or {}, []
    for st in j.get("seasonTypes") or []:
        if "preseason" in (st.get("displayName") or "").lower():
            continue
        for cat in st.get("categories") or []:
            for row in cat.get("events") or []:
                e = events.get(row["eventId"])
                if not e:
                    continue
                s = dict(zip(names, row["stats"]))
                team, opp = BY_ESPN.get(str((e.get("team") or {}).get("id"))), BY_ESPN.get(str((e.get("opponent") or {}).get("id")))
                mins = _num(s.get("minutes"))
                if team and opp and mins:
                    out.append({"pid": str(pid), "eid": row["eventId"], "date": et_date(e["gameDate"]), "season": season,
                                "team": team, "opp": opp, "min": mins, "pts": _num(s.get("points")),
                                "reb": _num(s.get("totalRebounds")), "ast": _num(s.get("assists"))})
    return list({r["eid"]: r for r in out}.values())


def box_rows(ev: dict) -> list[dict]:
    """The same rows from one finished game's box score, used for the daily update."""
    j = get_json(f"{SITE}/summary", {"event": ev["eid"]})
    out = []
    for t in (j.get("boxscore") or {}).get("players") or []:
        team = BY_ESPN.get(str(t["team"]["id"]))
        if not team:
            continue
        opp = ev["away"] if team == ev["home"] else ev["home"]
        for block in t.get("statistics") or []:
            keys = block.get("keys") or block.get("names") or []
            for a in block.get("athletes") or []:
                s = dict(zip(keys, a.get("stats") or []))
                mins = _num(s.get("minutes", s.get("MIN")))
                if mins:
                    out.append({"pid": str(a["athlete"]["id"]), "eid": ev["eid"], "date": ev["date"],
                                "season": season_of(ev["date"]), "team": team, "opp": opp, "min": mins,
                                "pts": _num(s.get("points", s.get("PTS"))), "reb": _num(s.get("rebounds", s.get("REB"))),
                                "ast": _num(s.get("assists", s.get("AST")))})
    return out


# ---------- player lines ----------

STATS = {"Total Points": "pts", "Total Rebounds": "reb", "Total Assists": "ast"}


def prop_rows(ev: dict, book: str = "100") -> list[dict]:
    """One line per player and stat, with the opening and latest price of each side.

    `last_pre` is 1 when the latest line is stamped before tip-off. ESPN's stamps run hours ahead, so 0 does not mean in-game.
    Each line arrives as two entries. Older entries say which is the over; newer ones do not, but keep
    the same order (over first), which scripts/check_prop_order.py confirms against results.
    Some seasons also list "8 or more points" style bets, which carry no over/under label; the labelled pair is the main line.
    """
    url, items, page, pages = f"{CORE}/events/{ev['eid']}/competitions/{ev['eid']}/odds/{book}/propBets", [], 1, 1
    while page <= pages:
        j = get_json(url, {"limit": 1000, "page": page}, missing_ok=True) or {}
        items += j.get("items") or []
        page, pages = page + 1, min(int(j.get("pageCount") or 1), 6)
    found: dict[tuple, list] = {}
    for q in items:
        stat = STATS.get((q.get("type") or {}).get("name"))
        if not stat:
            continue
        o, c = q.get("open") or {}, q.get("current") or {}
        opened, last = _num((o.get("target") or {}).get("value")), _num((c.get("target") or {}).get("value"))
        if opened is None and last is None:
            continue
        side = "over" if "over" in o or "over" in c else "under" if "under" in o or "under" in c else None
        pid = q["athlete"]["$ref"].split("/athletes/")[1].split("?")[0]
        american = (q.get("odds") or {}).get("american") or {}
        price = (_american(american.get("open")), _american(american.get("value")))
        pre = int(parse_time(q["lastUpdated"]) <= parse_time(ev["start"])) if q.get("lastUpdated") else 0
        found.setdefault((pid, stat), []).append((opened, last, side, price, pre))
    out = []
    for (pid, stat), e in found.items():
        if any(x[2] for x in e):
            pairs = [[x for x in e if x[2] and x[:2] == t] for t in dict.fromkeys(x[:2] for x in e if x[2])]
            pairs = [g for g in pairs if sorted(x[2] for x in g) == ["over", "under"]]
            e = pairs[0] if len(pairs) == 1 else [(0,), (1,)]
        if len({x[:2] for x in e}) != 1:
            continue      # alternate lines mixed in: which one is the main line is unknown
        by_side = {x[2]: x[3] for x in e if x[2]}
        if len(e) == 2 and not by_side:
            by_side = {"over": e[0][3], "under": e[1][3]}
        (over, now_over), (under, now_under) = by_side.get("over", (None, None)), by_side.get("under", (None, None))
        out.append({"eid": ev["eid"], "date": ev["date"], "pid": pid, "stat": stat, "open": e[0][0], "last": e[0][1],
                    "last_pre": e[0][4], "px_over": over, "px_under": under, "book": int(book), "now_over": now_over, "now_under": now_under})
    return out


def _american(v):
    """American odds as a number; 'Even' is +100."""
    if isinstance(v, str) and v.strip().lower() in ("even", "ev"):
        return 100.0
    n = _num(str(v).replace("+", "")) if v is not None else None
    return n if n is not None and abs(n) >= 100 else None


# ---------- files ----------

def load(path, cols) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, dtype={"id": "Int64", "eid": "string", "pid": "string"}, keep_default_na=True)
    return one_name_each(df) if path == REFS else df


# The same official, listed under another name in some seasons.
REF_ALIAS = {"cherylflores": "cheflores", "matthewmyers": "mattmyers", "dannicamosher": "dannicabaroody", "cppainter": "chelisapainter"}


def ref_key(name) -> str:
    k = "".join(c for c in str(name).lower() if c.isalpha())
    return REF_ALIAS.get(k, k)


def one_name_each(df: pd.DataFrame) -> pd.DataFrame:
    """Spells each referee the way the newest game does, so one person has one record."""
    cols = ["ref1", "ref2", "ref3"]
    newest: dict[str, str] = {}
    for row in df.sort_values("date", kind="stable")[cols].astype(object).itertuples(index=False):
        newest.update({ref_key(n): n for n in row if isinstance(n, str)})
    for c in cols:
        df[c] = [newest[ref_key(n)] if isinstance(n, str) else None for n in df[c].astype(object)]
    return df


def save(df: pd.DataFrame, path, cols, keys, sort) -> pd.DataFrame:
    """Newest version of each row wins; stable order keeps git changes small."""
    df = df.reindex(columns=cols).drop_duplicates(keys, keep="last").sort_values(sort, kind="stable").reset_index(drop=True)
    for c in df.columns.difference(TEXT_COLS):      # one number format, whatever mix of types came in
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    zipped = {"method": "gzip", "mtime": 0} if path.suffix == ".gz" else None
    df.to_csv(tmp, index=False, lineterminator="\n", float_format="%.10g", compression=zipped)
    tmp.replace(path)
    return df


def pool(fn, items, workers=6):
    """Run fn over items; returns results and the items that failed, never raising for one bad item."""
    ok, bad = [], []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, x): x for x in items}
        for f in cf.as_completed(futs):
            try:
                ok.append(f.result())
            except Exception as exc:  # noqa: BLE001 - reported by the caller
                bad.append((futs[f], f"{type(exc).__name__}: {exc}"))
    return ok, bad


def finished(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("status") == "complete" and r["hs"] and r["as"]]


def attach_events(market: pd.DataFrame, events: list[dict]) -> pd.DataFrame:
    """Add ESPN's id, neutral-site flag and national TV to market rows, matched on date and teams."""
    look = {(e["date"], e["home"], e["away"]): e for e in events}
    look.update({(e["date"], e["away"], e["home"]): e for e in events if e["neutral"]})
    m = market.copy()
    for c in ("eid", "neutral", "tv"):
        m[c] = m[c].astype(object)
    for i, k in enumerate(zip(m["date"], m["home"], m["away"])):
        e = look.get(k)
        if e:
            m.iat[i, m.columns.get_loc("eid")] = e["eid"]
            m.iat[i, m.columns.get_loc("neutral")] = int(e["neutral"])
            m.iat[i, m.columns.get_loc("tv")] = e["tv"] or None
    return m


def update(log) -> None:
    """Daily top-up: re-read the last few days so late corrections are picked up."""
    today = now_utc().astimezone(ET).date()
    market = load(MARKET, MARKET_COLS)
    last = dt.date.fromisoformat(market["date"].max()) if len(market) else today - dt.timedelta(days=3)
    since = (last - dt.timedelta(days=2)).isoformat()
    months, d = [], dt.date.fromisoformat(since).replace(day=1)
    while d <= today:
        months.append(d.strftime("%Y%m"))
        d = (d + dt.timedelta(days=32)).replace(day=1)
    evs, bad = pool(month_events, months, 3)
    log("ESPN results", len(bad) == 0, bad)
    events = [e for x in evs for e in x]
    done = [e for e in events if e["date"] >= since and e["state"] == "post" and e["status"] == "STATUS_FINAL"]
    days = sorted({e["date"] for e in done})       # only days with finished games, so the off-season costs nothing
    if not days:
        return

    got, bad = pool(lambda x: market_rows(fetch_market_day(x)), days, 4)
    new = finished([r for rows in got for r in rows])
    log("betting splits history", not bad and bool(new), bad or ([] if new else ["no finished games came back"]))
    if new:
        fresh = attach_events(pd.DataFrame(new).reindex(columns=MARKET_COLS), events)
        fresh = fresh[fresh["eid"].isin({e["eid"] for e in done})]      # ESPN can call a game over later; without its box score everyone would look absent
        market = save(pd.concat([market.astype(object), fresh.astype(object)]), MARKET, MARKET_COLS, ["id"], ["start", "id"])

    got, bad = pool(ref_rows, days, 3)
    log("NBA referee assignments", len(bad) == 0, bad)
    rows = [r for x in got for r in x]
    if rows:
        save(pd.concat([load(REFS, REF_COLS), pd.DataFrame(rows)]), REFS, REF_COLS, ["date", "home", "away"], ["date", "home"])

    logs, props = load(LOGS, LOG_COLS), load(PROPS, PROP_COLS)
    got, bad = pool(box_rows, done, 5)
    log("player box scores", len(bad) == 0, bad)
    rows = [r for x in got for r in x]
    if rows:
        save(pd.concat([logs, pd.DataFrame(rows)]), LOGS, LOG_COLS, ["pid", "eid"], ["date", "eid", "pid"])
    have = set(props["eid"])
    got, bad = pool(prop_rows, [e for e in done if e["eid"] not in have], 5)
    log("player lines", len(bad) == 0, bad)
    rows = [r for x in got for r in x]
    if rows:
        save(pd.concat([props, pd.DataFrame(rows)]), PROPS, PROP_COLS, ["eid", "pid", "stat"], ["date", "eid", "pid", "stat"])
