"""Shared helpers: HTTP with retries, team lookup tables, paths, small maths."""
from __future__ import annotations

import datetime as dt
import json
import math
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "history"
CACHE = ROOT / "data" / "cache"
SITE_DATA = ROOT / "docs" / "data"
ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

_local = threading.local()
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


class SourceError(RuntimeError):
    """A data source could not be read after several attempts."""


def get_json(url: str, params: dict | None = None, tries: int = 4, timeout: int = 20, missing_ok: bool = False):
    """GET JSON with retries. Returns None for a 404 when missing_ok is set."""
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
        _local.session.headers.update(_HEADERS)
    problem = "no attempt made"
    for attempt in range(tries):
        try:
            r = _local.session.get(url, params=params, timeout=timeout)
            if r.status_code == 404 and missing_ok:
                return None
            if r.ok:
                return r.json()
            problem = f"HTTP {r.status_code}"
            if 400 <= r.status_code < 500 and r.status_code not in (403, 408, 429):
                break
        except (requests.RequestException, ValueError) as exc:
            problem = type(exc).__name__
        if attempt < tries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise SourceError(f"{url.split('?')[0]}: {problem}")


# abbr: (ESPN id, Action Network id, NBA.com id, name, nickname, latitude, longitude, altitude ft, time zone)
_TEAMS = {
    "ATL": (1, 159, 1610612737, "Atlanta Hawks", "Hawks", 33.7573, -84.3963, 1050, "America/New_York"),
    "BOS": (2, 164, 1610612738, "Boston Celtics", "Celtics", 42.3662, -71.0621, 20, "America/New_York"),
    "BKN": (17, 165, 1610612751, "Brooklyn Nets", "Nets", 40.6826, -73.9754, 50, "America/New_York"),
    "CHA": (30, 158, 1610612766, "Charlotte Hornets", "Hornets", 35.2251, -80.8392, 750, "America/New_York"),
    "CHI": (4, 169, 1610612741, "Chicago Bulls", "Bulls", 41.8807, -87.6742, 595, "America/Chicago"),
    "CLE": (5, 167, 1610612739, "Cleveland Cavaliers", "Cavaliers", 41.4965, -81.6882, 650, "America/New_York"),
    "DAL": (6, 180, 1610612742, "Dallas Mavericks", "Mavericks", 32.7905, -96.8103, 430, "America/Chicago"),
    "DEN": (7, 174, 1610612743, "Denver Nuggets", "Nuggets", 39.7487, -105.0077, 5280, "America/Denver"),
    "DET": (8, 170, 1610612765, "Detroit Pistons", "Pistons", 42.3411, -83.0553, 600, "America/Detroit"),
    "GS": (9, 182, 1610612744, "Golden State Warriors", "Warriors", 37.7680, -122.3877, 10, "America/Los_Angeles"),
    "HOU": (10, 178, 1610612745, "Houston Rockets", "Rockets", 29.7508, -95.3621, 50, "America/Chicago"),
    "IND": (11, 168, 1610612754, "Indiana Pacers", "Pacers", 39.7640, -86.1555, 715, "America/Indiana/Indianapolis"),
    "LAC": (12, 184, 1610612746, "LA Clippers", "Clippers", 33.9450, -118.3431, 110, "America/Los_Angeles"),
    "LAL": (13, 186, 1610612747, "Los Angeles Lakers", "Lakers", 34.0430, -118.2673, 285, "America/Los_Angeles"),
    "MEM": (29, 177, 1610612763, "Memphis Grizzlies", "Grizzlies", 35.1382, -90.0506, 337, "America/Chicago"),
    "MIA": (14, 160, 1610612748, "Miami Heat", "Heat", 25.7814, -80.1870, 6, "America/New_York"),
    "MIL": (15, 172, 1610612749, "Milwaukee Bucks", "Bucks", 43.0451, -87.9172, 617, "America/Chicago"),
    "MIN": (16, 171, 1610612750, "Minnesota Timberwolves", "Timberwolves", 44.9795, -93.2761, 830, "America/Chicago"),
    "NO": (3, 179, 1610612740, "New Orleans Pelicans", "Pelicans", 29.9490, -90.0821, 3, "America/Chicago"),
    "NY": (18, 162, 1610612752, "New York Knicks", "Knicks", 40.7505, -73.9934, 33, "America/New_York"),
    "OKC": (25, 175, 1610612760, "Oklahoma City Thunder", "Thunder", 35.4634, -97.5151, 1200, "America/Chicago"),
    "ORL": (19, 161, 1610612753, "Orlando Magic", "Magic", 28.5392, -81.3839, 82, "America/New_York"),
    "PHI": (20, 163, 1610612755, "Philadelphia 76ers", "76ers", 39.9012, -75.1720, 39, "America/New_York"),
    "PHX": (21, 183, 1610612756, "Phoenix Suns", "Suns", 33.4457, -112.0712, 1086, "America/Phoenix"),
    "POR": (22, 176, 1610612757, "Portland Trail Blazers", "Trail Blazers", 45.5316, -122.6668, 50, "America/Los_Angeles"),
    "SAC": (23, 185, 1610612758, "Sacramento Kings", "Kings", 38.5802, -121.4997, 30, "America/Los_Angeles"),
    "SA": (24, 181, 1610612759, "San Antonio Spurs", "Spurs", 29.4270, -98.4375, 650, "America/Chicago"),
    "TOR": (28, 166, 1610612761, "Toronto Raptors", "Raptors", 43.6435, -79.3791, 250, "America/Toronto"),
    "UTAH": (26, 173, 1610612762, "Utah Jazz", "Jazz", 40.7683, -111.9011, 4226, "America/Denver"),
    "WSH": (27, 157, 1610612764, "Washington Wizards", "Wizards", 38.8981, -77.0209, 25, "America/New_York"),
}
TEAMS = {
    a: dict(abbr=a, espn=str(v[0]), an=v[1], nba=v[2], name=v[3], nick=v[4], lat=v[5], lon=v[6], alt=v[7], tz=v[8])
    for a, v in _TEAMS.items()
}
BY_ESPN = {t["espn"]: a for a, t in TEAMS.items()}
BY_AN = {t["an"]: a for a, t in TEAMS.items()}
BY_NBA = {t["nba"]: a for a, t in TEAMS.items()}


def now_utc() -> dt.datetime:
    return dt.datetime.now(UTC)


def parse_time(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def et_date(s: str | dt.datetime) -> str:
    """The US Eastern calendar date the NBA uses for a game."""
    t = parse_time(s) if isinstance(s, str) else s
    return t.astimezone(ET).date().isoformat()


def season_of(date_iso: str) -> int:
    """ESPN season number: 2027 is the 2026-27 season."""
    d = dt.date.fromisoformat(date_iso[:10])
    return d.year + 1 if d.month >= 8 else d.year


def miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    h = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% range for a win rate; behaves well for small samples."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, c - h), min(1.0, c + h)


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item"):
        o = o.item()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o


def write_json(path: Path, data) -> None:
    """Write via a temp file so a crash never leaves a half-written page file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(_clean(data), ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default
