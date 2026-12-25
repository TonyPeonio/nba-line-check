"""Weather in the arena's city. Games are indoors, so this is about travel, crowds and testing the theory."""
from __future__ import annotations

import datetime as dt
from functools import lru_cache

import pandas as pd

from .common import HISTORY, TEAMS, SourceError, get_json, parse_time
from .history import pool

FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FILE = HISTORY / "weather.csv"
UNITS = {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"}
CODES = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy", 45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle",
         55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
         67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Showers", 81: "Showers", 82: "Heavy showers",
         85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorms", 96: "Thunderstorms with hail", 99: "Thunderstorms with hail"}


def _daily(team: str, start: str, end: str) -> list[dict]:
    t = TEAMS[team]
    j = get_json(ARCHIVE, {"latitude": t["lat"], "longitude": t["lon"], "start_date": start, "end_date": end, "timezone": t["tz"],
                           "daily": "snowfall_sum,wind_speed_10m_max,temperature_2m_min", **UNITS}, timeout=40)
    d = j["daily"]
    return [{"date": a, "team": team, "snow_in": s, "wind_mph": w, "low_f": lo}
            for a, s, w, lo in zip(d["time"], d["snowfall_sum"], d["wind_speed_10m_max"], d["temperature_2m_min"]) if None not in (s, w, lo)]


def update_history(market: pd.DataFrame) -> list:
    """Keeps one row per home game. The archive runs a few days behind, so gaps fill in on later runs."""
    old = pd.read_csv(FILE) if FILE.exists() else pd.DataFrame(columns=["date", "team", "snow_in", "wind_mph", "low_f"])
    have = set(zip(old["date"], old["team"]))
    need = market[market["neutral"].astype(float) != 1]
    todo: dict[str, list] = {}
    for d, t in zip(need["date"], need["home"]):
        if (d, t) not in have:
            todo.setdefault(t, []).append(d)
    newest = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    todo = {t: [d for d in ds if d <= newest] for t, ds in todo.items()}
    got, bad = pool(lambda t: [r for r in _daily(t, min(todo[t]), max(todo[t])) if r["date"] in set(todo[t])], [t for t in todo if todo[t]], 3)
    rows = [r for x in got for r in x]
    if rows:
        df = pd.concat([old, pd.DataFrame(rows)]) if len(old) else pd.DataFrame(rows)
        df.drop_duplicates(["date", "team"], keep="last").sort_values(["date", "team"]).to_csv(FILE, index=False, lineterminator="\n")
    return bad


# Where the league plays its neutral-site games: latitude, longitude, time zone, altitude in feet.
CITIES = {"Mexico City": (19.43, -99.13, "America/Mexico_City", 7349), "Paris": (48.85, 2.35, "Europe/Paris", 138), "London": (51.51, -0.13, "Europe/London", 82),
          "Manchester": (53.48, -2.24, "Europe/London", 167), "Berlin": (52.52, 13.41, "Europe/Berlin", 243), "Las Vegas": (36.17, -115.14, "America/Los_Angeles", 2001),
          "Indianapolis": (39.77, -86.16, "America/Indiana/Indianapolis", 715)}


@lru_cache(None)
def _look_up(city: str):
    try:
        r = (get_json(GEOCODE, {"name": city, "count": 1}).get("results") or [None])[0]
    except SourceError:
        r = None
    return (r["latitude"], r["longitude"], r["timezone"], round((r.get("elevation") or 0) * 3.281)) if r else None


def place(home: str, neutral: bool, city: str | None):
    """Coordinates, time zone and altitude for a game, or None for a neutral site that cannot be found."""
    t = TEAMS[home]
    if not neutral:
        return t["lat"], t["lon"], t["tz"], t["alt"]
    return CITIES.get(city) or (_look_up(city) if city else None)


def forecasts(games: list[tuple]) -> dict:
    """{eid: conditions} for (eid, place, start). One request covers every arena, because the service limits how many it answers."""
    spots = sorted({p[:2] for _, p, _ in games})
    if not spots:
        return {}
    j = get_json(FORECAST, {"latitude": ",".join(str(a) for a, _ in spots), "longitude": ",".join(str(b) for _, b in spots), "timezone": "UTC", "past_days": 1,
                            "forecast_days": 10, "hourly": "temperature_2m,snowfall,wind_speed_10m,wind_gusts_10m,weather_code", **UNITS}, timeout=40)
    j = j if isinstance(j, list) else [j]
    if len(j) != len(spots):
        raise SourceError(f"forecast: asked for {len(spots)} places, got {len(j)}")
    hourly = {s: x["hourly"] for s, x in zip(spots, j)}
    return {eid: at_tipoff(hourly[p[:2]], start) for eid, p, start in games}


def at_tipoff(h: dict, start: str) -> dict | None:
    """Conditions around tip-off plus the snow and wind over the 24 hours before it, when teams travel."""
    tip = parse_time(start).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")
    if tip not in h["time"]:
        return None
    i = h["time"].index(tip)
    w = slice(max(0, i - 24), i + 1)
    snow = sum(x or 0 for x in h["snowfall"][w])
    wind, gust = max(x or 0 for x in h["wind_speed_10m"][w]), max(x or 0 for x in h["wind_gusts_10m"][w])
    temp = h["temperature_2m"][i]
    return {"temp": round(temp), "sky": CODES.get(h["weather_code"][i], "—"), "snow": round(snow, 1), "wind": round(wind), "gust": round(gust),
            "harsh": bool(snow >= 2 or wind >= 35 or temp <= 5 or h["weather_code"][i] in (66, 67, 75, 86, 95, 96, 99))}
