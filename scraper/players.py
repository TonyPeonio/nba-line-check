"""Rosters, season averages, former teams, injuries and what players do after sitting out."""
from __future__ import annotations

from .common import BY_ESPN, CACHE, TEAMS, get_json, read_json, write_json
from .history import SITE, WEB, pool

BIOS = CACHE / "team_history.json"


def _roster(abbr: str) -> list[dict]:
    j = get_json(f"{SITE}/teams/{TEAMS[abbr]['espn']}/roster")
    out = []
    for a in j["athletes"]:
        bp = a.get("birthPlace") or {}
        out.append({"pid": str(a["id"]), "name": a["displayName"], "team": abbr,
                    "pos": (a.get("position") or {}).get("abbreviation"), "exp": (a.get("experience") or {}).get("years"),
                    "dob": (a.get("dateOfBirth") or "")[:10], "birth_city": bp.get("city"), "birth_state": bp.get("state"),
                    "birth_country": bp.get("country")})
    return out


def rosters() -> tuple[list[dict], list]:
    got, bad = pool(_roster, list(TEAMS), 6)
    return [p for team in got for p in team], bad


def _team_history(pid: str) -> list[dict]:
    """[{team, start, end}] with end None for the current team. NBA teams only."""
    j = get_json(f"{WEB}/athletes/{pid}/bio", missing_ok=True) or {}
    out = []
    for t in j.get("teamHistory") or []:
        abbr = BY_ESPN.get(str(t.get("id")))
        if not abbr or "/nba/" not in str(t.get("logo", "")) + str(t.get("links", "")):
            continue
        for span in str(t.get("seasons") or "").split(","):
            a, _, b = span.replace("*", "").strip().partition("-")     # ESPN stars a season split between teams
            a, b = a.strip(), b.strip()
            if a.isdigit():
                end = None if b.upper().startswith("CUR") else int(b) if b.isdigit() else int(a)
                out.append({"team": abbr, "start": int(a), "end": end})
    return out


def team_histories(roster: list[dict], cached: dict) -> tuple[dict, list]:
    """Only asks again for players who are new or have changed teams since the last run."""
    need = [p for p in roster if cached.get(p["pid"], {}).get("team") != p["team"]]
    got, bad = pool(lambda p: (p, _team_history(p["pid"])), need, 8)
    out = dict(cached)
    for p, stints in got:
        out[p["pid"]] = {"name": p["name"], "team": p["team"], "stints": stints}
    return out, bad


def fill_rosters(roster: list[dict], bios: dict) -> list[dict]:
    """A team whose roster did not load keeps the players it had last time, without birthdays and birthplaces."""
    have, known = {p["team"] for p in roster}, {p["pid"] for p in roster}
    return roster + [{"pid": k, "name": v["name"], "team": v["team"], "pos": None, "exp": None, "dob": "", "birth_city": None, "birth_state": None, "birth_country": None}
                     for k, v in bios.items() if v["team"] not in have and k not in known]


def load_bios() -> dict:
    return read_json(BIOS, {})


def save_bios(b: dict) -> None:
    write_json(BIOS, dict(sorted(b.items())))
