"""Tab 1: everything worth knowing about the next few nights of games, in plain words."""
from __future__ import annotations

import datetime as dt
import re

import pandas as pd

from . import learn, weather
from .common import BY_ESPN, ET, SITE_DATA, TEAMS, get_json, miles, parse_time, read_json, season_of
from .history import (MARKET_COLS, REFS, REF_COLS, SITE, fetch_market_day, load, market_rows, month_events, pool, ref_key,
                      prop_rows, ref_rows)

DAYS_AHEAD = 8      # how far to look for games
GAME_DAYS = 3       # how many days with games to show


def upcoming(season_events: list[dict], now: dt.datetime) -> list[dict]:
    today = now.astimezone(ET).date()
    out = [e for e in season_events if e["state"] != "post" and e["status"] not in ("STATUS_POSTPONED", "STATUS_CANCELED")
           and today.isoformat() <= e["date"] <= (today + dt.timedelta(days=DAYS_AHEAD)).isoformat()]
    keep = sorted({e["date"] for e in out})[:GAME_DAYS]
    return sorted((e for e in out if e["date"] in keep), key=lambda e: (e["start"], e["eid"]))


def season_events(now: dt.datetime) -> list[dict]:
    """This season's schedule from two months back to the end of the window."""
    today = now.astimezone(ET).date()
    months = sorted({(today + dt.timedelta(days=k)).strftime("%Y%m") for k in range(-62, DAYS_AHEAD + 1)})
    got, bad = pool(month_events, months, 3)
    if bad:
        raise RuntimeError(f"schedule: {bad[0][1]}")
    return list({e["eid"]: e for x in got for e in x}.values())


# ---------- players ----------

def injuries() -> dict:
    j = get_json(f"{SITE}/injuries")
    out = {}
    for t in j.get("injuries") or []:
        team = BY_ESPN.get(str(t.get("id")))
        for i in t.get("injuries") or []:
            link = next((l["href"] for l in i["athlete"].get("links") or [] if "/id/" in l["href"]), "")
            pid = re.search(r"/id/(\d+)", link)
            d = i.get("details") or {}
            part = " ".join(str(x) for x in (d.get("side"), d.get("type")) if x and x not in ("Not Specified",))
            out[pid.group(1) if pid else i["athlete"]["displayName"]] = {
                "name": i["athlete"]["displayName"], "team": team, "status": i.get("status"), "updated": i.get("date"),
                "what": "personal reasons" if part.strip().lower() == "personal" else
                part.strip().lower() + (f" {d['detail'].lower()}" if d.get("detail") and d["detail"] != "Not Specified" else ""),
                "back": d.get("returnDate"), "url": link.split("?")[0]}
    if not out:
        raise RuntimeError("injury list came back empty")
    return out


def averages(logs: pd.DataFrame, season: int) -> dict:
    """This season's averages, or last season's for anyone with fewer than 5 games so far (marked `old`)."""
    def table(s):
        g = logs[logs["season"] == s].groupby("pid").agg(gp=("pts", "size"), min=("min", "mean"), pts=("pts", "mean"), last=("date", "max"))
        return g.round(1).to_dict("index")
    now, before = table(season), table(season - 1)
    out = {}
    for pid in {**before, **now}:
        a, b = now.get(pid), before.get(pid)
        use = a if a and (a["gp"] >= 5 or not b) else b
        out[pid] = {**use, "old": use is b, "gp": a["gp"] if a else 0, "last": a["last"] if a else None}
    return out


def role(a: dict | None) -> str:
    if not a:
        return "depth"
    if a["pts"] >= 20 or (a["min"] >= 32 and a["pts"] >= 16):
        return "star"
    return "starter" if a["min"] >= 24 else "rotation" if a["min"] >= 12 else "depth"


def span(stints: list[dict]) -> str:
    """'2007–16', joining back-to-back entries (a franchise that moved is listed twice)."""
    runs: list[list[int]] = []
    for s in sorted(stints, key=lambda s: s["start"]):
        end = s["end"] or s["start"]
        if runs and s["start"] <= runs[-1][1]:
            runs[-1][1] = max(runs[-1][1], end)
        else:
            runs.append([s["start"], end])
    return ", ".join(str(a) if a == b else f"{a}–{str(b)[2:]}" for a, b in runs)


def old_team(p: dict, opp: str, bio: dict | None, logs: pd.DataFrame, avg: dict) -> dict | None:
    stints = [s for s in (bio or {}).get("stints", []) if s["team"] == opp and s["end"] is not None]
    mine = logs[logs["pid"] == p["pid"]]
    there = mine[mine["team"] == opp]
    if not stints and there.empty:
        return None
    left = there["date"].max() if len(there) else None
    since = mine[(mine["opp"] == opp) & (mine["team"] != opp) & ((mine["date"] > left) if left else True)]
    usual = since["usual"].mean() if len(since) else None
    return {"pid": p["pid"], "name": p["name"], "team": p["team"], "opp": opp,
            "years": span(stints) if stints else f"until {dt.date.fromisoformat(left):%b %Y}",
            "first_back": bool(left and since.empty), "left": left, "n": len(since),
            "avg_vs": round(float(since["pts"].mean()), 1) if len(since) else None,
            "usual": round(float(usual), 1) if usual is not None and usual == usual else None,
            "last_vs": None if since.empty else {"date": since.iloc[-1]["date"], "pts": float(since.iloc[-1]["pts"])},
            "role": role(avg), "min": (avg or {}).get("min"), "pts": (avg or {}).get("pts")}


# ---------- teams ----------

def team_state(abbr: str, ev: dict, events: list[dict], here: tuple | None) -> dict:
    """Rest, travel and form going into one game. Distance needs both places to be known."""
    start = parse_time(ev["start"])
    past = sorted((e for e in events if abbr in (e["home"], e["away"]) and parse_time(e["start"]) < start and e["eid"] != ev["eid"]
                   and e["status"] not in ("STATUS_POSTPONED", "STATUS_CANCELED")), key=lambda e: e["start"])
    out = {"rest": None, "b2b": False, "miles": None, "last4": 0, "form": None, "streak": 0, "tz_shift": 0, "road_trip": 0}
    d = dt.date.fromisoformat(ev["date"])
    if past:
        q = past[-1]
        out["rest"] = (d - dt.date.fromisoformat(q["date"])).days - 1
        out["b2b"] = out["rest"] == 0
        was = weather.place(q["home"], q["neutral"], q["city"])
        out["from"] = q["city"] or TEAMS[q["home"]]["name"]
        if was and here:
            out["miles"] = round(miles(was[0], was[1], here[0], here[1]))
        if was and here and out["rest"] <= 2:
            out["tz_shift"] = tz_hours(here[2], start) - tz_hours(was[2], start)
        out["last4"] = 1 + sum((d - dt.date.fromisoformat(e["date"])).days <= 3 for e in past)   # games in 4 nights, tonight included
        for e in reversed(past):
            if e["home"] == abbr and not e["neutral"]:
                break
            out["road_trip"] += 1
    done = [e for e in past if e["state"] == "post" and e["hs"] is not None]
    res = [(e["hs"] > e["as"]) == (e["home"] == abbr) for e in done]
    if res:
        out["form"] = f"{sum(res[-10:])}-{len(res[-10:]) - sum(res[-10:])}"
        for r in reversed(res):
            if r != res[-1]:
                break
            out["streak"] += 1 if res[-1] else -1
    return out


def tz_hours(name: str, when: dt.datetime) -> int:
    from zoneinfo import ZoneInfo
    return round(when.astimezone(ZoneInfo(name)).utcoffset().total_seconds() / 3600)


def last_meeting(home: str, away: str, m: pd.DataFrame, before: str) -> dict | None:
    lo = (dt.date.fromisoformat(before) - dt.timedelta(days=400)).isoformat()
    x = m[(((m["home"] == home) & (m["away"] == away)) | ((m["home"] == away) & (m["away"] == home))) & (m["date"] < before) & (m["date"] >= lo)]
    if x.empty:
        return None
    r = x.iloc[-1]
    win, lose = (r["home"], r["away"]) if r["hs"] > r["as"] else (r["away"], r["home"])
    later = m[((m["home"] == lose) | (m["away"] == lose)) & (m["date"] > r["date"]) & (m["season"] == r["season"]) & (m["type"] == "post")]
    return {"date": r["date"], "eliminated": bool(r["type"] == "post" and later.empty), "winner": win, "loser": lose, "by": abs(float(r["hs"] - r["as"])), "score": f"{int(max(r['hs'], r['as']))}-{int(min(r['hs'], r['as']))}",
            "playoffs": r["type"] == "post"}


def news(abbr: str) -> list[dict]:
    j = get_json(f"{SITE}/news", {"team": TEAMS[abbr]["espn"], "limit": 12})
    out = []
    for a in j.get("articles") or []:
        link = ((a.get("links") or {}).get("web") or {}).get("href")
        if link and link.startswith("https://") and a.get("headline"):
            out.append({"title": a["headline"], "url": link, "when": a.get("published")})
    return out[:3]


def ref_records(m: pd.DataFrame) -> dict:
    r = load(REFS, REF_COLS).merge(m[["date", "home", "away", "points", "tot_close"]], on=["date", "home", "away"]).dropna(subset=["tot_close"])
    r = r[r["points"] != r["tot_close"]]
    r["over"] = (r["points"] > r["tot_close"]).astype(int)
    g = r.melt(id_vars=["over"], value_vars=["ref1", "ref2", "ref3"], value_name="ref").dropna(subset=["ref"]).groupby("ref")["over"].agg(["size", "mean"])
    return {ref_key(k): {"n": int(v["size"]), "over": float(v["mean"])} for k, v in g.iterrows()}


# ---------- putting a game together ----------

def nick(a: str) -> str:
    return TEAMS[a]["nick"]


def owns(name: str) -> str:
    return name + ("'" if name.endswith("s") else "'s")


def pretty(d: str) -> str:
    x = dt.date.fromisoformat(d[:10])
    return f"{x:%b} {x.day}"


def standouts(g: dict) -> list[dict]:
    """The few things to know first, most important first. Each has a type so the page can label it."""
    out = []

    def add(weight, kind, text):
        out.append({"w": weight, "kind": kind, "text": text})

    for p in g["out"]:
        avg = f"{'Averaged' if p['old_avg'] else 'Averages'} {p['pts']:.0f} points a night{' last season' if p['old_avg'] else ''}." if p["pts"] else ""
        if p["role"] == "star" and p["status"] == "Out" and p["due"]:
            add(88, "injury", f"{p['name']} ({nick(p['team'])}, {p['what'] or 'injury'}) is listed as out but could return for this one. {avg} Check before tip-off.")
        elif p["role"] == "star" and p["status"] == "Out":
            fresh = p["missed"] is not None and p["missed"] <= 3
            add(95 if fresh else 62, "injury", f"{p['name']} is out for the {nick(p['team'])} ({p['what'] or 'injury'}). {avg}"
                + ("" if fresh or not p["missed"] else f" Not new: {p['missed']} games missed, so the line already reflects it."))
        elif p["role"] in ("star", "starter") and p["status"] != "Out":
            add(80 if p["role"] == "star" else 58, "injury", f"{p['name']} ({nick(p['team'])}) is {p['status'].lower()} with {article(p['what'])}. Check before tip-off.")
    maybe = "" if g["injuries_known"] else ", if healthy (the injury list did not load)"
    for p in g["old_team"]:
        if p["role"] == "depth":
            continue
        big = p["role"] in ("star", "starter")
        if p["first_back"]:
            add(92 if big else 70, "oldteam", f"First game for {p['name']} against the {nick(p['opp'])} since leaving{maybe}. Last played for them in {dt.date.fromisoformat(p['left']):%B %Y}.")
        elif big:
            tail = f" Averaging {p['avg_vs']:.0f} in {p['n']} games against them since (usual: {p['usual']:.0f})." if p["n"] >= 2 and p["usual"] is not None else ""
            add(74 if p["role"] == "star" else 55, "oldteam", f"{p['name']} faces a former team, the {nick(p['opp'])} ({p['years']}){maybe}.{tail}")
    for p in g["returning"]:
        if p["role"] in ("star", "starter"):
            add(78 if p["role"] == "star" else 60, "return", f"{p['name']} ({nick(p['team'])}) could be back after missing {p['missed']} game{'s' * (p['missed'] != 1)}.")
    h, a = g["home"], g["away"]
    sh, sa = g["state"][h], g["state"][a]
    for t, s, o in ((h, sh, sa), (a, sa, sh)):
        if s["b2b"] and not o["b2b"]:
            add(68, "rest", f"The {nick(t)} played last night" + (f" in {s['from']} and traveled {s['miles']:,} miles" if (s["miles"] or 0) > 100 else "") + f". The {nick(o_name(g, t))} are rested.")
        elif s["last4"] >= 3 and not s["b2b"]:
            add(45, "rest", f"This is the {owns(nick(t))} third game in four nights.")
        if abs(s["streak"]) >= 5:
            add(57, "form", f"The {nick(t)} have {'won' if s['streak'] > 0 else 'lost'} {abs(s['streak'])} in a row.")
    lm = g["last_meeting"]
    if lm and lm["eliminated"] and season_of(lm["date"]) < season_of(g["date"]):
        add(76, "payback", f"Playoff rematch: the {nick(lm['winner'])} eliminated the {nick(lm['loser'])} last postseason, and this is the first meeting since.")
    elif lm and lm["by"] >= 20:
        add(56, "payback", f"The {nick(lm['winner'])} beat the {nick(lm['loser'])} by {lm['by']:.0f} last time, on {pretty(lm['date'])}.")
    w = g["weather"]
    if w and w["harsh"]:
        add(50, "weather", f"Rough weather in {g['city']}: {w['sky'].lower()}, {w['temp']}°F, wind {w['wind']} mph" + (f", {w['snow']} in. of snow" if w["snow"] else "") + ". It can delay travel and thin the crowd.")
    b = g["betting"]
    if b and b.get("money") is not None:
        if b["money"] >= 80:
            add(66, "money", f"{b['money']:.0f}% of the money is on the {nick(b['team'])}.")
        if b["moved"] is not None and abs(b["moved"]) >= 3:
            to = h if b["moved"] < 0 else a
            add(64, "money", f"The line has moved {abs(b['moved']):g} points toward the {nick(to)} since it opened.")
    return [{k: x[k] for k in ("kind", "text")} for x in sorted(out, key=lambda x: -x["w"])[:5]]


def o_name(g: dict, t: str) -> str:
    return g["away"] if t == g["home"] else g["home"]


def article(what: str) -> str:
    """'right elbow' reads as 'a right elbow injury'; anything longer already names the injury."""
    if not what:
        return "an injury"
    if what in ("illness", "personal reasons", "concussion", "rest"):
        return {"concussion": "a concussion"}.get(what, what)
    text = f"{what} injury" if len(what.split()) <= 2 else what
    return text if text.endswith(("soreness", "tendinitis", "surgery")) else f"{'an' if text[0] in 'aeiou' else 'a'} {text}"


def betting(row: dict | None) -> dict | None:
    if not row or row["sp_close"] is None:
        return None
    b = {"spread": row["sp_close"], "opened": row["sp_open"], "total": row["tot_close"], "total_opened": row["tot_open"],
         "ml_home": row["ml_home"], "ml_away": row["ml_away"], "bets": row["bets"], "over_money": row["mon_over"], "over_bets": row["tix_over"],
         "moved": None if row["sp_open"] is None else row["sp_close"] - row["sp_open"], "team": None, "money": None, "tickets": None}
    if row["mon_home"] is not None and row["tix_home"] is not None:
        home = row["mon_home"] >= 50
        b.update(team=row["home"] if home else row["away"], money=row["mon_home"] if home else 100 - row["mon_home"],
                 tickets=row["tix_home"] if home else 100 - row["tix_home"])
    return b


def build(now, events, games, m, frames, bios, roster, log) -> tuple[list[dict], pd.DataFrame, pd.DataFrame]:
    """Returns the game cards, then what the totals model needs for tonight: betting rows and officials."""
    logs = frames["logs"]
    season = season_of(now.astimezone(ET).date().isoformat())
    avg = averages(logs, season)
    try:
        hurt = injuries()
        log("injury reports", True, [])
    except RuntimeError as exc:      # includes SourceError
        hurt = None
        log("injury reports", False, [exc])
    back = frames["back"]
    past_back = back.groupby("pid")["diff"].agg(["size", "mean"]).to_dict("index") if len(back) else {}

    dates = sorted({g["date"] for g in games})
    got, bad = pool(lambda d: market_rows(fetch_market_day(d)), dates, 3)
    log("live betting splits", not bad, bad)
    no_lines = {d for d, _ in bad}
    lines = {(r["date"], r["home"], r["away"]): r for x in got for r in x}
    got, bad = pool(ref_rows, [d for d in dates if d <= (now.astimezone(ET).date() + dt.timedelta(days=1)).isoformat()], 2)
    log("tonight's referees", not bad, bad)
    refs = {(r["date"], r["home"], r["away"]): [r[f"ref{i}"] for i in (1, 2, 3) if r[f"ref{i}"]] for x in got for r in x}
    crews = pd.DataFrame([r for x in got for r in x]).reindex(columns=REF_COLS)
    records = ref_records(learn.all_games(m))
    teams = sorted({t for g in games for t in (g["home"], g["away"])})
    got, bad = pool(lambda t: (t, news(t)), teams, 5)
    log("team news", len(bad) <= len(teams) // 4, bad)
    stories = dict(got)
    got, bad = pool(lambda g: (g["eid"], {(r["pid"], r["stat"]): r for r in prop_rows(g)}), games, 5)
    log("player lines tonight", not bad, bad)
    props = dict(got)
    spots = {g["eid"]: weather.place(g["home"], g["neutral"], g["city"]) for g in games}
    bad = [(g["eid"], f"could not find {g['city']}") for g in games if not spots[g["eid"]]]
    try:
        sky = weather.forecasts([(g["eid"], spots[g["eid"]], g["start"]) for g in games if spots[g["eid"]]])
    except RuntimeError as exc:      # keep the forecasts already on the page
        bad.append(exc)
        sky = {g["eid"]: g.get("weather") for g in (read_json(SITE_DATA / "facts.json", {}) or {}).get("games", [])}
    log("weather", not bad, bad)
    by_team: dict[str, list] = {}
    for p in roster:
        by_team.setdefault(p["team"], []).append(p)
    seen = set(zip(logs["date"], logs["team"]))      # a game whose box score has not arrived says nothing about who sat out
    played = {t: sorted({d for d, h, a in zip(m["date"], m["home"], m["away"]) if t in (h, a) and season_of(d) == season and (d, t) in seen}) for t in teams}

    cards, rows = [], []
    for g in games:
        home, away = g["home"], g["away"]
        row = lines.get((g["date"], home, away))
        if row:
            rows.append({**row, "eid": g["eid"], "neutral": int(g["neutral"]), "tv": g["tv"]})
        out, old, ret, motive = [], [], [], []
        for team, opp in ((home, away), (away, home)):
            for p in by_team.get(team, []):
                a, i = avg.get(p["pid"]), (hurt or {}).get(p["pid"])
                last = a["last"] if a else None
                gone = sum(d > last for d in played[team]) if last else (len(played[team]) or None) if a else None      # None: the season has not started
                line = (props.get(g["eid"]) or {}).get((p["pid"], "pts"))
                base = {"pid": p["pid"], "name": p["name"], "team": team, "role": role(a), "pts": (a or {}).get("pts"), "min": (a or {}).get("min"),
                        "old_avg": bool(a and a["old"]), "missed": gone, "prop": (line["last"] or line["open"]) if line else None}
                if i:
                    out.append({**base, "status": i["status"], "what": i["what"], "back": i["back"], "url": i["url"],
                                "due": bool(i["back"] and i["back"] <= g["date"])})
                playing = not (i and i["status"] == "Out")
                if playing:
                    o = old_team(p, opp, bios.get(p["pid"]), regular_or(logs, p["pid"]), a)
                    if o:
                        old.append({**o, "prop": base["prop"]})
                    if hurt is not None and gone and a["min"] >= 15 and a["gp"] >= 5:      # without the injury list, anyone hurt would look ready
                        h = past_back.get(p["pid"])
                        ret.append({**base, "n": int(h["size"]) if h else 0, "diff": round(float(h["mean"]), 1) if h and h["size"] >= 3 else None})
                    if a and a["min"] >= 15:
                        why = []
                        if p["dob"][5:] == g["date"][5:]:
                            why.append("Birthday game")
                        if team == away and p["birth_city"] and p["birth_city"] == g["city"] and p["birth_country"] in ("USA", "Canada"):
                            why.append(f"Born in {p['birth_city']}")
                        if why:
                            motive.append({"name": p["name"], "team": team, "why": why, "pts": a["pts"], "min": a["min"]})
        order = {"star": 0, "starter": 1, "rotation": 2, "depth": 3}
        out.sort(key=lambda p: (order[p["role"]], -(p["pts"] or 0)))
        old.sort(key=lambda p: (order[p["role"]], not p["first_back"], -(p["min"] or 0)))
        ret.sort(key=lambda p: (order[p["role"]], -(p["pts"] or 0)))
        motive.sort(key=lambda p: -p["min"])
        spot = spots[g["eid"]]
        crew = refs.get((g["date"], home, away)) or []
        card = {k: g[k] for k in ("eid", "start", "date", "home", "away", "neutral", "venue", "city", "region", "tv", "home_rec", "away_rec", "note", "state")}
        card.update(injuries_known=hurt is not None, lines_known=g["date"] not in no_lines, out=out, old_team=old, returning=ret, motive=motive[:6], weather=sky.get(g["eid"]), alt=spot[3] if spot else None,
                    state={t: team_state(t, g, events, spot) for t in (home, away)}, last_meeting=last_meeting(home, away, m, g["date"]),
                    betting=betting(row), refs=[{"name": r, **(records.get(ref_key(r)) or {"n": 0, "over": None})} for r in crew],
                    news=[{**n, "team": t} for t in (away, home) for n in stories.get(t, [])], live=g["state"])
        card["missing_pts"] = {t: round(sum(p["pts"] or 0 for p in out if p["team"] == t and p["status"] == "Out" and p["role"] != "depth"), 1) for t in (home, away)}
        card["stars"] = sorted(({"name": p["name"], "team": p["team"], "line": v["last"] or v["open"], "avg": avg[p["pid"]]["pts"], "old_avg": avg[p["pid"]]["old"]}
                                for p in by_team.get(home, []) + by_team.get(away, [])
                                for v in [(props.get(g["eid"]) or {}).get((p["pid"], "pts"))] if v and (v["last"] or v["open"] or 0) >= 24.5 and p["pid"] in avg),
                               key=lambda x: -x["line"])
        card["top"] = standouts(card)
        cards.append(card)
    return cards, pd.DataFrame(rows).reindex(columns=MARKET_COLS), crews


def regular_or(logs: pd.DataFrame, pid: str) -> pd.DataFrame:
    """This player's rows only; cached because it is asked for hundreds of times."""
    c = regular_or.__dict__.setdefault("cache", {})
    if c.get("id") != id(logs):
        c.clear()
        c["id"], c["groups"] = id(logs), dict(tuple(logs.groupby("pid")))
    return c["groups"].get(pid, logs.iloc[0:0])
