"""Runs the whole update: top up the history, re-test the theories, retrain the model, write the page's data.

  python -m scraper.run             everything
  python -m scraper.run --no-history  skip the history top-up (quicker while working on the page)
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
import traceback

os.environ.setdefault("OMP_NUM_THREADS", "1")      # small models run faster on one core, and it must be set before they load

import pandas as pd  # noqa: E402

from . import facts, history, model, players, weather  # noqa: E402
from .common import CACHE, ET, SITE_DATA, TEAMS, now_utc, read_json, season_of, write_json

STATUS: list[dict] = []


def log(name: str, ok: bool, problems: list) -> None:
    detail = str(problems[0][1] if isinstance(problems[0], tuple) else problems[0])[:160] if problems else ""
    STATUS.append({"source": name, "ok": bool(ok), "detail": detail})
    print(f"{'ok  ' if ok else 'FAIL'} {name} {detail}", flush=True)


def attempt(name: str, fn, *a):
    """A source that fails is reported on the page; it never takes the rest of the site down."""
    try:
        return fn(*a)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        log(name, False, [f"{type(exc).__name__}: {exc}"])
        return None


def new_player_logs(fresh: list[str], now: dt.datetime) -> None:
    logs = history.load(history.LOGS, history.LOG_COLS)
    season = season_of(now.astimezone(ET).date().isoformat())
    jobs = [(p, s) for p in fresh if p not in set(logs["pid"]) for s in range(season - 3, season + 1)]
    got, bad = history.pool(lambda j: history.athlete_log(*j), jobs, 6)
    rows = [r for x in got for r in x]
    if rows:
        history.save(pd.concat([logs, pd.DataFrame(rows)]), history.LOGS, history.LOG_COLS, ["pid", "eid"], ["date", "eid", "pid"])
    log("new players", not bad, bad)


def prop_board(lines: list[dict], reads: dict, top: int = 12) -> list[dict]:
    """The player lines where the model expects the most, best first, one per player."""
    rows, seen = [], set()
    for r in lines:
        x = reads.get((r["eid"], r["pid"], r["stat"]))
        if x and max(x["v_over"], x["v_under"]) >= 0:
            over = x["v_over"] > x["v_under"]
            rows.append({"eid": r["eid"], "date": r["date"], "pid": r["pid"], "name": r["name"], "team": r["team"], "opp": r["opp"], "stat": r["stat"], "line": x["line"], "over": over,
                         "chance": x["p"] if over else 1 - x["p"], "price": x["px_over"] if over else x["px_under"], "implied": x["fair"] if over else 1 - x["fair"], "value": x["v_over"] if over else x["v_under"]})
    out = []
    for r in sorted(rows, key=lambda r: -r["value"]):
        if r["pid"] not in seen:
            seen.add(r["pid"])
            out.append(r)
    return out[:top]


def main() -> None:
    t0, now = time.time(), now_utc()
    if "--no-history" not in sys.argv:
        attempt("history update", history.update, log)
        attempt("weather history", lambda: weather.update_history(history.load(history.MARKET, history.MARKET_COLS)))
    roster, bad = players.rosters()
    log("team rosters", not bad, bad)
    if len(roster) < 300:
        raise SystemExit("Rosters are incomplete, keeping the previous page.")
    bios = players.load_bios()
    before = {k: v["team"] for k, v in bios.items()}
    bios, bad = players.team_histories(roster, bios)
    log("player team history", not bad, bad)
    fresh = [p["pid"] for p in roster if before.get(p["pid"]) != p["team"]]
    if fresh:
        players.save_bios(bios)
        attempt("new players", new_player_logs, fresh, now)

    report, lookup, fitted, m, frames = model.run(bios)
    log("market model", True, [])
    events = facts.season_events(now)
    games = facts.upcoming(events, now)
    log("schedule", True, [])
    cards, rows, crews, lines = facts.build(now, events, games, m, frames, bios, roster, log)
    report["tonight"] = attempt("tonight's model read", model.tonight, rows, crews, m, fitted) or []
    reads = attempt("tonight's player lines", model.tonight_props, lines, rows, m, frames["logs"], fitted) or {}
    report["prop_board"] = prop_board(lines, reads)
    for c in cards:
        for p in c["stars"]:
            p["read"] = reads.get((c["eid"], p["pid"], "pts"))

    teams = {a: {"name": t["name"], "nick": t["nick"]} for a, t in TEAMS.items()}
    stamp = now.isoformat(timespec="seconds")
    write_json(SITE_DATA / "facts.json", {"updated": stamp, "teams": teams, "games": cards})
    write_json(SITE_DATA / "market.json", {"updated": stamp, **report})
    write_json(SITE_DATA / "lookup.json", lookup)
    write_json(SITE_DATA / "status.json", {"updated": stamp, "sources": STATUS})
    # GitHub pauses scheduled jobs after 60 quiet days, so leave a weekly mark through the off-season.
    beat = CACHE / "heartbeat.json"
    last = (read_json(beat, {}) or {}).get("week")
    week = now.strftime("%G-W%V")
    if last != week:
        write_json(beat, {"week": week})
    print(f"{len(cards)} games, {sum(not s['ok'] for s in STATUS)} source problems, {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
