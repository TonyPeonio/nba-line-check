"""Tests whether NBA betting results look manipulated, and trains a model to look for hidden patterns.

Ground rules, so the page never claims more than the data shows:
  * every theory gets a sample size, a 95% range and a p-value corrected for testing many theories
  * the model is only scored on games played after everything it was trained on
  * "strange" games are called strange, never fixed
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import learn
from .common import HISTORY, wilson
from .history import LOG_COLS, LOGS, MARKET, MARKET_COLS, PROP_COLS, PROPS, REF_COLS, REFS, load, one_name_each

WEATHER, CAREERS = HISTORY / "weather.csv", HISTORY / "careers.csv"


# ---------- preparation ----------

def implied(ml: pd.Series) -> pd.Series:
    ml = pd.to_numeric(ml, errors="coerce")
    return np.where(ml < 0, -ml / (-ml + 100), 100 / (ml + 100))


def games() -> pd.DataFrame:
    return prepare(load(MARKET, MARKET_COLS))


def prepare(m: pd.DataFrame) -> pd.DataFrame:
    """Derived columns, identical for past games and tonight's."""
    m = m.copy()
    for c in MARKET_COLS[8:]:
        if c != "tv":
            m[c] = pd.to_numeric(m[c], errors="coerce")
    m = m[m["season"].notna()].copy()
    m["margin"] = m["hs"] - m["as"]
    m["points"] = m["hs"] + m["as"]
    # A spread and moneyline that disagree on the favourite is a data error, not information.
    clash = (m["sp_close"].abs() > 3) & (np.sign(m["ml_home"]) == np.sign(m["sp_close"]) * -1) & (np.sign(m["ml_away"]) == np.sign(m["sp_close"]))
    m.loc[clash | (m["sp_close"].abs() > 30), ["sp_open", "sp_close", "ml_home", "ml_away"]] = np.nan
    for a, b in (("sp_open", "sp_close"), ("tot_open", "tot_close")):
        m.loc[(m[a] - m[b]).abs() > 15, a] = np.nan
    ph, pa = implied(m["ml_home"]), implied(m["ml_away"])
    m["p_home"] = ph / (ph + pa)
    m["slate"] = m.groupby("date")["id"].transform("size")
    m["showcase"] = ((m["slate"] == 1) & (m["type"] == "reg")) | m["tv"].fillna("").str.contains(r"\b(?:ESPN|ABC|TNT|NBC|Peacock|Prime)", regex=True)
    m["start"] = m["start"].astype(str)
    return m.sort_values(["start", "id"]).reset_index(drop=True)


def public_view(m: pd.DataFrame) -> pd.DataFrame:
    """One row per game seen from the side holding most of the spread money ("the public side")."""
    d = m.dropna(subset=["mon_home", "tix_home", "sp_close"]).copy()
    h = (d["mon_home"] > 50) | ((d["mon_home"] == 50) & (d["tix_home"] >= 50))
    s = np.where(h, 1, -1)
    d["pub_home"] = h.astype(int)
    d["money"] = np.where(h, d["mon_home"], 100 - d["mon_home"])
    d["tickets"] = np.where(h, d["tix_home"], 100 - d["tix_home"])
    d["line"] = s * d["sp_close"]                      # negative: the public side is favoured
    d["move"] = s * (d["sp_close"] - d["sp_open"])     # positive: line moved in the public side's favour (more points)
    d["cover_by"] = s * d["margin"] + d["line"]
    d["won"] = np.where(h, d["margin"] > 0, d["margin"] < 0).astype(int)
    d["p_win"] = np.where(h, d["p_home"], 1 - d["p_home"])
    d["pub_team"] = np.where(h, d["home"], d["away"])
    return d


# ---------- statistics ----------

def _norm_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


def rate_test(k: int, n: int, expect: float = 0.5) -> dict:
    lo, hi = wilson(k, n)
    z = (k - n * expect) / math.sqrt(n * expect * (1 - expect)) if n else 0.0
    return {"n": int(n), "k": int(k), "rate": k / n if n else None, "lo": lo, "hi": hi, "expect": expect, "p": _norm_p(z)}


def mean_test(values: pd.Series, groups: pd.Series) -> dict:
    """Average with a range that allows for repeated games by the same player."""
    v = values.to_numpy(float)
    n, mean = len(v), float(np.mean(v)) if len(v) else 0.0
    if n < 10:
        return {"n": n, "mean": mean, "lo": None, "hi": None, "p": 1.0}
    sums = pd.Series(v - mean).groupby(groups.to_numpy()).sum()
    g = len(sums)
    se = math.sqrt(float((sums ** 2).sum()) * g / max(g - 1, 1)) / n
    return {"n": n, "players": g, "mean": mean, "lo": mean - 1.96 * se, "hi": mean + 1.96 * se, "p": _norm_p(mean / se) if se else 1.0}


def holm(tests: list[dict]) -> None:
    """Holm correction: with this many theories, one would look 'significant' by luck alone."""
    order = sorted(range(len(tests)), key=lambda i: tests[i]["p"])
    worst = 0.0
    for rank, i in enumerate(order):
        worst = max(worst, min(1.0, tests[i]["p"] * (len(tests) - rank)))
        tests[i]["p_adj"] = worst


# ---------- player effects ----------

def player_frames(m: pd.DataFrame, bios: dict, logs: pd.DataFrame, careers: pd.DataFrame | None = None) -> dict:
    """How players score against former teams and in the first game after sitting out. `m` is the schedule."""
    if logs.empty:
        return {"old_team": pd.DataFrame(), "back": pd.DataFrame(), "logs": logs}
    logs = logs.sort_values(["pid", "date", "eid"]).reset_index(drop=True)
    g = logs.groupby(["pid", "season"])
    n, tot, mins = g["pts"].transform("size"), g["pts"].transform("sum"), g["min"].transform("sum")
    logs["others"] = n - 1
    logs["usual"] = (tot - logs["pts"]) / (n - 1).clip(lower=1)      # average of the player's OTHER games that season
    logs["usual_min"] = (mins - logs["min"]) / (n - 1).clip(lower=1)
    logs["diff"], logs["diff_min"] = logs["pts"] - logs["usual"], logs["min"] - logs["usual_min"]

    # Former team: a stint there that began before this game while playing for someone else now.
    seen = logs[["pid", "team", "date"]]
    if careers is not None and len(careers):
        seen = pd.concat([seen, careers[["pid", "team", "date"]]])
    first_seen = seen.groupby(["pid", "team"])["date"].min().to_dict()
    stints = {p: b["stints"] for p, b in bios.items()}

    def former(pid, team, opp, date, season):
        if team == opp:
            return False
        if first_seen.get((pid, opp), "9999") < date:
            return True
        return any(s["team"] == opp and s["start"] < season - 1 for s in stints.get(pid, []))

    lists = {c: logs[c].astype(object).tolist() for c in ("pid", "team", "opp", "date", "season")}      # plain lists loop far faster than columns
    logs["former"] = [former(*k) for k in zip(*lists.values())]

    # Team games missed between two appearances for the same team in the same season.
    sched: dict[tuple, list] = {}
    for d, s, h, a in zip(*(m[c].astype(object).tolist() for c in ("date", "season", "home", "away"))):
        for t in (h, a):
            sched.setdefault((t, int(s)), []).append(d)
    pos = {k: {d: i for i, d in enumerate(sorted(set(v)))} for k, v in sched.items()}
    prev = logs.groupby(["pid", "season", "team"])["date"].shift(1).astype(object).tolist()
    missed = []
    for t, s, d, p in zip(lists["team"], lists["season"], lists["date"], prev):
        at = pos.get((t, int(s)), {})
        missed.append(at[d] - at[p] - 1 if isinstance(p, str) and d in at and p in at else -1)
    logs["missed"] = missed
    # Role players sit when their role shrinks, so their season average flatters them. Compare a return with games 2 to 5
    # before the absence instead (the last one is skipped, since that is where injuries happen).
    k = logs.groupby(["pid", "season"], sort=False)
    for c in ("pts", "min"):
        logs[f"{c}_before"] = pd.concat([k[c].shift(i) for i in (2, 3, 4, 5)], axis=1).mean(axis=1)
    regular = logs[(logs["others"] >= 9) & (logs["usual_min"] >= 15)]
    back = regular[(regular["missed"] >= 1) & regular["pts_before"].notna()].copy()
    back["diff"], back["diff_min"] = back["pts"] - back["pts_before"], back["min"] - back["min_before"]
    return {"old_team": regular[regular["former"]], "back": back, "logs": logs, "regular": regular}


def prop_results(logs: pd.DataFrame, p: pd.DataFrame) -> pd.DataFrame:
    """Each main player line next to what the player did. Alternate lines at long odds are left out."""
    if p.empty or logs.empty:
        return pd.DataFrame(columns=["stat", "open", "actual"])
    long = logs.melt(id_vars=["pid", "eid"], value_vars=["pts", "reb", "ast"], var_name="stat", value_name="actual")
    d = p.merge(long, on=["pid", "eid", "stat"], how="inner").dropna(subset=["open", "actual"])
    d = d[d["open"] != d["actual"]].reset_index(drop=True)
    d["over"] = (d["actual"] > d["open"]).astype(int)
    a, b = implied(d["px_over"]), implied(d["px_under"])
    d["fair"] = np.where((a + b > 1) & (a + b < 1.2), a / (a + b), np.nan)     # over's chance once the book's cut is removed
    pay = np.where(d["px_over"] < 0, -100 / d["px_over"], d["px_over"] / 100)
    payu = np.where(d["px_under"] < 0, -100 / d["px_under"], d["px_under"] / 100)
    d["ret_over"], d["ret_under"] = np.where(d["over"] == 1, pay, -1.0), np.where(d["over"] == 0, payu, -1.0)
    return d[d["fair"].between(*learn.MAIN_LINE)].reset_index(drop=True)


def prop_test(d: pd.DataFrame) -> dict:
    """Overs hit compared with what the prices implied, allowing for the same player appearing many times."""
    d = d.dropna(subset=["fair"])
    out = rate_test(int(d["over"].sum()), len(d), float(d["fair"].mean()) if len(d) else 0.5)
    out["p"] = mean_test(d["over"] - d["fair"], d["pid"])["p"]
    out["ret_over"], out["ret_under"] = (float(d[c].mean()) if len(d) else None for c in ("ret_over", "ret_under"))
    out["from"], out["to"] = (d["date"].min(), d["date"].max()) if len(d) else (None, None)
    return out


def return_table(pf: dict, props: pd.DataFrame) -> dict:
    """What happens in the first game back, by length of absence, and what the sportsbook does with the line."""
    back = pf.get("back")
    if back is None or back.empty:
        return {}
    rows = []
    for label, a, b in (("1 game", 1, 1), ("2-3 games", 2, 3), ("4-7 games", 4, 7), ("8-15 games", 8, 15), ("16+ games", 16, 999)):
        x = back[(back["missed"] >= a) & (back["missed"] <= b)]
        if len(x) >= 30:
            rows.append({"label": label, "minutes": float(x["diff_min"].mean()), **mean_test(x["diff"], x["pid"])})
    x = back[back["usual"] >= 20]
    out = {"rows": rows, "stars": {"minutes": float(x["diff_min"].mean()), **mean_test(x["diff"], x["pid"])} if len(x) else None}
    if len(props):
        p = props[props["stat"] == "pts"].merge(pf["regular"][["pid", "eid", "usual", "missed"]], on=["pid", "eid"])
        p["lean"] = p["open"] - p["usual"]
        r = p[p["missed"] >= 1]
        if len(r) >= 50:
            out["line"] = {"n": len(r), "back": float(r["lean"].mean()), "normal": float(p[p["missed"] == 0]["lean"].mean()),
                           "over": prop_test(r)}
    return out


def prop_buckets(props: pd.DataFrame) -> list[dict]:
    """Points overs by size of the line: role players at one end, stars at the other."""
    x, out = props[props["stat"] == "pts"], []
    for label, a, b in (("Under 10", 0, 10), ("10 to 14.5", 10, 15), ("15 to 19.5", 15, 20), ("20 to 24", 20, 24.4), ("24.5 and up", 24.4, 99)):
        g = x[(x["open"] >= a) & (x["open"] < b)]
        if len(g) >= 100:
            out.append({"label": label, **prop_test(g)})
    return out


def prop_periods(props: pd.DataFrame, g: pd.DataFrame) -> list[list[str]]:
    """Runs of months in which most games have player lines, so the page can say plainly what is missing."""
    lines = props.groupby("eid").size()
    covered = set(lines[lines >= 10].index.astype(object))
    share = g["eid"].astype(object).isin(covered).groupby(g["date"].str[:7]).mean()
    runs: list[list[str]] = []
    for mo in sorted(share[share >= 0.5].index):
        if runs and pd.Period(runs[-1][1]) + 1 == pd.Period(mo):
            runs[-1][1] = mo
        else:
            runs.append([mo, mo])
    return runs


def star_months(props: pd.DataFrame) -> list[dict]:
    x = props[(props["stat"] == "pts") & (props["open"] >= 24.5)].dropna(subset=["fair"])
    return [{"month": k, "n": len(g), "rate": float(g["over"].mean())} for k, g in x.groupby(x["date"].str[:7]) if len(g) >= 40]


# ---------- theories ----------

def referees(g: pd.DataFrame, refs: pd.DataFrame, least: int = 150) -> dict | None:
    """Do some referees' games run over more than luck allows? Compared within each season, since scoring changes over the years."""
    d = refs.merge(g.dropna(subset=["tot_close", "points"])[["date", "home", "away", "season", "type", "extra"]], on=["date", "home", "away"])
    d = d[d["extra"] != 0].reset_index(drop=True)
    if d.empty:
        return None
    over = (d["extra"] > 0).astype(float)
    base = over.groupby([d["season"], d["type"]]).transform("mean")
    d["odd"], d["var"], d["pts"] = over - base, base * (1 - base), d["extra"] - d["extra"].groupby([d["season"], d["type"]]).transform("mean")
    lng = d.melt(id_vars=["odd", "var", "pts"], value_vars=["ref1", "ref2", "ref3"], value_name="ref").dropna(subset=["ref"])
    r = lng.groupby("ref").agg(n=("odd", "size"), odd=("odd", "sum"), var=("var", "sum"), pts=("pts", "sum"))
    r = r[r["n"] >= least]
    k = len(r)
    if k < 10:
        return None
    ratio = float((r["odd"] ** 2 / r["var"]).mean())
    z = (ratio ** (1 / 3) - (1 - 2 / (9 * k))) / math.sqrt(2 / (9 * k))
    points = float((r["pts"] ** 2 / r["n"]).mean() / d["pts"].var())
    return {"n": len(d), "refs": k, "ratio": ratio, "lo": None, "hi": None, "p": 0.5 * math.erfc(z / math.sqrt(2)),
            "typical": math.sqrt(max(0.0, points - 1) * d["pts"].var() / r["n"].median()), "from": d["date"].min()}


def overtime(logs: pd.DataFrame) -> set:
    """Games that went past regulation, told by both teams' player minutes adding up to more than 240."""
    t = logs.groupby(["eid", "team"])["min"].sum().groupby("eid").min()
    return set(t[t >= 255].index.astype(object))


def near_misses(g: pd.DataFrame, extra_time: set = frozenset(), least: float = 10) -> tuple[dict, dict]:
    """Big favourites: wins that fell short of the spread against wins that beat it by the same distance (Wolfers' test).
    Overtime games are left out of that count: a tie cannot stand, so they pile up as narrow wins whatever anyone intends."""
    d = g[(g["sp_close"].abs() >= least) & g["margin"].notna()]
    regulation = ~d["eid"].astype(object).isin(extra_time)
    line, won_by = d["sp_close"].abs(), np.where(d["sp_close"] < 0, d["margin"], -d["margin"])
    short, past = regulation & (won_by > 0) & (won_by < line), regulation & (won_by > line) & (won_by < 2 * line)
    dec = won_by != line
    return rate_test(int(short.sum()), int(short.sum() + past.sum())), rate_test(int((won_by > line).sum()), int(dec.sum()))


def facing_elimination(g: pd.DataFrame) -> pd.Series:
    """How far teams one loss from going home finished past the spread. Game 7 is left out: both teams face it."""
    wins: dict[tuple, dict] = {}
    out = []
    for r in g[g["type"] == "post"].itertuples():
        w = wins.setdefault((r.season, *sorted((r.home, r.away))), {r.home: 0, r.away: 0})
        for team, other, side in ((r.home, r.away, 1), (r.away, r.home, -1)):
            if w[other] == 3 and w[team] < 3:
                out.append(side * r.cover)
        if r.margin == r.margin:
            w[r.home if r.margin > 0 else r.away] += 1
    x = pd.Series(out, dtype=float).dropna()
    return x[x != 0]


def theories(m: pd.DataFrame, g: pd.DataFrame, pf: dict, props: pd.DataFrame) -> list[dict]:
    """`m` has the betting splits (since 2023); `g` has every game with a line since 2011."""
    v = public_view(m)
    v = v[v["cover_by"] != 0]
    out = []

    def add(key, group, claim, how, stat, kind="rate", sign=-1, what="", **extra):
        """sign: which direction the theory predicts, -1 lower than expected, +1 higher."""
        out.append({"key": key, "group": group, "claim": claim, "how": how, "kind": kind, "sign": sign, "what": what, **stat, **extra})

    x = v[v["money"] >= 90]
    add("money90", "market", "When 90% of the money is on one team, that team loses the bet",
        "Teams holding 90% or more of the spread money, against the closing spread", rate_test(int((x["cover_by"] > 0).sum()), len(x)),
        what="covered the spread")
    x = v[v["money"] >= 80]
    add("money80", "market", "Same idea with a bigger sample: 80% or more of the money",
        "Teams holding 80% or more of the spread money, against the closing spread", rate_test(int((x["cover_by"] > 0).sum()), len(x)),
        what="covered the spread")
    x = m.dropna(subset=["mlmon_home", "p_home"])
    x = x[(x["mlmon_home"] >= 90) | (x["mlmon_home"] <= 10)]
    h = x["mlmon_home"] >= 90
    won, p = np.where(h, x["margin"] > 0, x["margin"] < 0), np.where(h, x["p_home"], 1 - x["p_home"])
    n, k, e = len(x), int(won.sum()), float(p.sum())
    st = rate_test(k, n, e / n if n else 0.5)
    st["p"] = _norm_p((k - e) / math.sqrt(float((p * (1 - p)).sum()))) if n else 1.0
    add("upset90", "market", "Teams with 90% of the win-bet money get upset more than the odds say",
        "Actual wins compared with the win chance built into the final odds", st, what="won the game")
    side = both_sides(m)
    x = side[(side["tickets"] >= 60) & (side["move"] >= 1)]
    add("reverse", "market", "When the line moves against the crowd, the crowd gets burned",
        "60% or more of bets on a team, yet the line moved a point or more the other way", rate_test(int((x["cover_by"] > 0).sum()), len(x)),
        what="covered the spread")
    x = side[side["money"] - side["tickets"] >= 20]
    add("sharp", "market", "Follow the big money: a few large bets know something",
        "Share of money at least 20 points higher than share of bets", rate_test(int((x["cover_by"] > 0).sum()), len(x)), sign=1,
        what="covered the spread")
    x = v[v["showcase"] & (v["money"] >= 60)]
    add("showcase", "market", "Big TV games everyone is watching go against the public",
        "National TV or the only game that night, 60% or more of the money on one team", rate_test(int((x["cover_by"] > 0).sum()), len(x)),
        what="covered the spread")
    t = m.dropna(subset=["mon_over", "tot_close"])
    t = t[t["points"] != t["tot_close"]]
    x = t[t["mon_over"] >= 80]
    add("overs", "market", "Everybody bets the over, so the over loses",
        "80% or more of the money on the over", rate_test(int((x["points"] > x["tot_close"]).sum()), len(x)), what="went over")

    if len(props):
        x = props[props["stat"] == "pts"]
        add("propall", "player", "Player points overs are set up to lose",
            "Every player points line on record, opening number and price", prop_test(x), what="went over")
        x = x[x["open"] >= 24.5]
        add("propstar", "player", "Star overs lose because everyone bets them",
            "Points lines of 24.5 and up, opening number and price", prop_test(x), what="went over")

    r = referees(g, load(REFS, REF_COLS))
    if r:
        add("refs", "market", "Some referees swing games to the over or the under", f"Every referee with 150 or more games since {r['from'][:4]}, compared with what luck alone produces",
            r, kind="spread", sign=1, note="Referees call games differently, and more fouls mean more free throws. That is a style, not proof of a fix.")
    short, covered = near_misses(g, overtime(pf["logs"]))
    add("easeoff", "market", "Big favorites let up, so they win but miss the spread", "Favorites of 10 or more: wins short of the spread, against wins past it by the same distance. Overtime games are left out, since they always end close",
        short, sign=1, what="fell short of the spread",
        note=f"Resting starters in a blowout would cause this without any fix. These teams still covered {covered['rate']:.0%} of {covered['n']:,} games{', so betting against them does not pay' if 1 - covered['rate'] < learn.BREAK_EVEN else ''}." if covered["n"] else "")
    x = facing_elimination(g)
    add("series", "market", "The league stretches out playoff series", "Teams one loss from going home (before Game 7), against the closing spread",
        rate_test(int((x > 0).sum()), len(x)), sign=1, what="covered the spread")

    for key, frame, claim, how in (
        ("oldteam", pf.get("old_team"), "Players step up against their old team", "Points against a former team, minus the same player's average in every other game that season"),
        ("back", pf.get("back"), "Players get a scoring boost after sitting out", "Points in the first game back, minus the same player's level in the games shortly before sitting out")):
        if frame is not None and len(frame):
            mins = mean_test(frame["diff_min"], frame["pid"])
            add(key, "player", claim, how, mean_test(frame["diff"], frame["pid"]), kind="mean", sign=1, minutes=mins["mean"])

    b2b = schedule_spots(g)
    x = b2b[b2b["tired"] & (b2b["cover_by"] != 0)]
    add("tired", "situation", "Tired teams lose the bet", "Played last night while the opponent rested, against the closing spread",
        rate_test(int((x["cover_by"] > 0).sum()), len(x)), what="covered the spread")
    wx = weather_games(g)
    if len(wx):
        x = wx[(wx["points"] != wx["tot_close"])]
        add("weather", "situation", "Bad weather outside changes the game", "Snow, a cold snap or high wind in the arena's city that day, against the closing total",
            rate_test(int((x["points"] > x["tot_close"]).sum()), len(x)), what="went over")
    holm(out)
    for q in out:
        size = q.get("mean") if q["kind"] == "mean" else (q["rate"] - q["expect"] if q["kind"] == "rate" and q["rate"] is not None else q.get("ratio", 1) - 1)
        right_way = size * q["sign"] > 0
        if q["n"] < 100:
            q["verdict"] = "small"
        elif q["p_adj"] < 0.05:
            q["verdict"] = "opposite" if not right_way else "slight" if abs(size) < {"rate": 0.02, "mean": 0.5}.get(q["kind"], 0) else "yes"
        else:
            q["verdict"] = "no"
    return out


def both_sides(m: pd.DataFrame) -> pd.DataFrame:
    """Each game seen from both teams: share of bets and money, how far the line moved against them, and the bet's result."""
    d = m.dropna(subset=["mon_home", "tix_home", "sp_close"])
    out = [pd.DataFrame({"money": d["mon_home"] if s > 0 else 100 - d["mon_home"], "tickets": d["tix_home"] if s > 0 else 100 - d["tix_home"],
                         "move": s * (d["sp_close"] - d["sp_open"]), "cover_by": s * (d["margin"] + d["sp_close"])}) for s in (1, -1)]
    x = pd.concat(out, ignore_index=True)
    return x[x["cover_by"] != 0]


def schedule_spots(m: pd.DataFrame) -> pd.DataFrame:
    d = m.dropna(subset=["sp_close"])
    a = m[["date", "home", "away"]]
    played = set(zip(a["date"], a["home"])) | set(zip(a["date"], a["away"]))
    day_before = (pd.to_datetime(d["date"]) - pd.Timedelta(days=1)).dt.strftime("%Y-%m-%d")
    hb = [(x, t) in played for x, t in zip(day_before, d["home"])]
    ab = [(x, t) in played for x, t in zip(day_before, d["away"])]
    home = pd.DataFrame({"tired": np.array(hb) & ~np.array(ab), "cover_by": d["margin"] + d["sp_close"]})
    away = pd.DataFrame({"tired": np.array(ab) & ~np.array(hb), "cover_by": -(d["margin"] + d["sp_close"])})
    return pd.concat([home, away])


def is_harsh(snow_in, wind_mph, low_f):
    return (snow_in >= 2) | (wind_mph >= 35) | (low_f <= 5)


def weather_games(m: pd.DataFrame) -> pd.DataFrame:
    if not WEATHER.exists():
        return pd.DataFrame()
    w = pd.read_csv(WEATHER)
    d = m[(m["neutral"] != 1)].dropna(subset=["tot_close"]).merge(w, left_on=["date", "home"], right_on=["date", "team"])
    return d[is_harsh(d["snow_in"], d["wind_mph"], d["low_f"])]


# ---------- machine learning ----------

def study(g: pd.DataFrame, props: pd.DataFrame, logs: pd.DataFrame) -> tuple[dict, dict]:
    """Scores every model on games it had not seen, then fits the final versions for tonight."""
    month, f = g["date"].str[:7], learn.game_inputs(g)
    spread, total = (g["cover"].clip(-25, 25), g["cover"].notna()), (g["extra"].clip(-35, 35), g["extra"].notna())
    guess_s = learn.walk_forward(f[learn.SPREAD_IN], spread[0], month, learn._ridge, "2014-10", spread[1])
    guess_t = learn.walk_forward(f[learn.TOTAL_IN], total[0], month, learn._ridge, "2014-10", total[1])
    c = learn.crowd_inputs(g, f, guess_s)
    known, crowd_in = c["lost"].notna(), c.drop(columns="lost")
    guess_c = learn.walk_forward(crowd_in, c["lost"].fillna(0), month, lambda: learn._logit(0.001), "2024-03", known)
    result = np.where(known, c["lost"] - 0.5, np.nan)
    info = {"exam": learn.EXAM, "break_even": learn.BREAK_EVEN, "games": int(g["cover"].notna().sum()), "since": g["date"].min(),
            "lines": {"spread": learn.line_record(guess_s, g["cover"], g["date"], learn.SPREAD_SD), "total": learn.line_record(guess_t, g["extra"], g["date"], learn.TOTAL_SD),
                      "crowd": learn.line_record(np.where(guess_c > 0.5, guess_c - 0.5, np.nan), result, g["date"], 1 / math.sqrt(2 * math.pi))}}
    fitted = {"total": learn.fit(f.loc[total[1], learn.TOTAL_IN], total[0][total[1]], learn._ridge)}
    if len(props):
        d = learn.prop_inputs(props, learn.player_form(logs), g)
        d = d[d["usable"]].reset_index(drop=True)
        p = learn.walk_forward(d[learn.PROP_IN], d["over"], learn.quarter(d["date"]), learn.Blend, "2023Q4")
        info["props"], info["over_table"] = learn.prop_record(d, p), over_table(d)
    return info, fitted


def over_table(d: pd.DataFrame) -> list[dict]:
    """Where overs fall short of their price the most."""
    rows = []
    for label, keep in (("Points", d["stat"] == "pts"), ("Rebounds", d["stat"] == "reb"), ("Assists", d["stat"] == "ast"),
                        ("Line set above the player's usual", d["vs_long"] >= 0.3), ("Line near the player's usual", d["vs_long"].abs() < 0.3),
                        ("Line set below the player's usual", d["vs_long"] <= -0.3), ("At home", d["at_home"] == 1), ("On the road", d["at_home"] == 0),
                        ("Playoffs", d["playoffs"] == 1)):
        x = d[keep]
        if len(x) >= 300:
            rows.append({"label": label, **prop_test(x)})
    return rows


# ---------- what the page shows ----------

def bucket_table(v: pd.DataFrame) -> list[dict]:
    rows = []
    for a, b in ((50, 60), (60, 70), (70, 80), (80, 90), (90, 101)):
        x = v[(v["money"] >= a) & (v["money"] < b)]
        g = x.dropna(subset=["p_win"])
        rows.append({"label": f"{a}–{min(b, 100) - (0 if b == 101 else 1)}%", **rate_test(int((x["cover_by"] > 0).sum()), len(x)),
                     "lost": float(1 - x["won"].mean()) if len(x) else None, "lost_expected": float(1 - g["p_win"].mean()) if len(g) else None})
    return rows


def lopsided(v: pd.DataFrame) -> dict:
    """Books reported far more lopsided splits in some seasons, so 90% does not mean the same thing every year.
    Says which season dominates the 90% group, and repeats the test on each season's own most lopsided tenth."""
    top = v[v["money"] >= 90]["season"].value_counts()
    x = v[v["money"] >= v.groupby("season")["money"].transform(lambda s: s.quantile(0.9))]
    lost = int((x["cover_by"] < 0).sum())
    return {"season": int(top.index[0]) if len(top) else None, "season_n": int(top.iloc[0]) if len(top) else 0, "all_n": int(top.sum()), **rate_test(lost, len(x))}


def slope(v: pd.DataFrame) -> dict:
    """The most sensitive single test: do results drift against a team as more money piles on it?"""
    x, y = v["money"].to_numpy(float), v["cover_by"].to_numpy(float)
    xc = x - x.mean()
    b = float((xc * y).sum() / (xc ** 2).sum())
    resid = y - y.mean() - b * xc
    se = math.sqrt(float((xc ** 2 * resid ** 2).sum())) / float((xc ** 2).sum())
    return {"per10": b * 10, "lo": (b - 1.96 * se) * 10, "hi": (b + 1.96 * se) * 10, "p": _norm_p(b / se), "n": len(v)}


def strange_games(v: pd.DataFrame, top: int = 15) -> list[dict]:
    """Unsupervised outlier search over how each game was bet, how the line moved and how it finished."""
    from sklearn.ensemble import IsolationForest
    d = v.dropna(subset=["move", "p_win"]).copy()
    gap = (d["money"] - d["tickets"]).abs()
    rank = lambda col: col.groupby(d["season"]).rank(pct=True)     # judged within a season, because splits were reported differently over the years
    X = pd.DataFrame({"money": rank(d["money"]), "gap": rank(gap), "against": d["move"], "miss": -d["cover_by"], "surprise": np.where(d["won"] == 1, 0, d["p_win"])})
    d["odd"] = -IsolationForest(n_estimators=300, random_state=7).fit(X).score_samples(X)
    d = d[(d["cover_by"] < 0) & (d["money"] >= 65)].nlargest(top, "odd")
    return [{"date": r.date, "home": r.home, "away": r.away, "hs": r.hs, "as": getattr(r, "as_pts"), "team": r.pub_team, "money": r.money, "tickets": r.tickets,
             "line": r.line, "opened": r.line - r.move, "missed_by": -r.cover_by, "won": r.won, "odd": r.odd}
            for r in d.rename(columns={"as": "as_pts"}).itertuples()]


def by_season(g: pd.DataFrame) -> list[dict]:
    """Long view back to 2011: a fixed market should leave favourites or overs lopsided."""
    rows = []
    for s, x in g.dropna(subset=["cover", "extra"]).groupby("season"):
        fav = x[(x["sp_close"] != 0) & (x["cover"] != 0)]
        t = x[x["extra"] != 0]
        rows.append({"season": f"{s - 1}-{str(s)[2:]}", "games": len(x), "fav": rate_test(int((np.sign(-fav["sp_close"]) == np.sign(fav["cover"])).sum()), len(fav)),
                     "over": rate_test(int((t["extra"] > 0).sum()), len(t))})
    return rows


def lookup_rows(m: pd.DataFrame) -> dict:
    """Compact history for the in-page calculator."""
    v = public_view(m)
    sides = [[float(l), int(a), int(b), int(w), int(np.sign(c)), None if pd.isna(p) else round(float(p), 3)]
             for l, a, b, w, c, p in zip(v["line"], v["money"], v["tickets"], v["won"], v["cover_by"], v["p_win"])]
    t = m.dropna(subset=["mon_over", "tix_over", "tot_close"])
    totals = [[float(l), int(a), int(b), int(np.sign(p - l))] for l, a, b, p in zip(t["tot_close"], t["mon_over"], t["tix_over"], t["points"])]
    return {"sides": sides, "totals": totals, "from": v["date"].min(), "to": v["date"].max()}


def tonight(up: pd.DataFrame, crews: pd.DataFrame, history: pd.DataFrame, fitted: dict) -> list[dict]:
    """Upcoming games next to what happened in similar past games, with the totals model's read."""
    if up.empty:
        return []
    history = history[~history["eid"].isin(set(up["eid"]))]      # a game can finish while the update runs
    v, h = public_view(prepare(up)), public_view(history)
    g = learn.all_games(pd.concat([history[MARKET_COLS].astype(object), up[MARKET_COLS].astype(object)]))
    model, cols = fitted["total"]
    f = learn.game_inputs(g, one_name_each(pd.concat([load(REFS, REF_COLS), crews], ignore_index=True)).drop_duplicates(["date", "home", "away"], keep="last"))
    pts = pd.Series(learn.guess(model, f[cols]), index=g["eid"].astype(str))
    out = []
    for r in v.itertuples():
        like = h[((h["line"] - r.line).abs() <= 2.5) & ((h["money"] - r.money).abs() <= 7.5)]
        dec = like[like["cover_by"] != 0]
        lean = pts.get(str(r.eid))
        read = None if lean is None or pd.isna(r.tot_close) else {"total": r.tot_close, "over": bool(lean > 0), "chance": float(learn._chance([lean], learn.TOTAL_SD)[0])}
        out.append({"eid": r.eid, "date": r.date, "home": r.home, "away": r.away, "team": r.pub_team, "money": r.money, "tickets": r.tickets,
                    "line": r.line, "move": r.move, "read": read,
                    "like": {"lost": float(1 - like["won"].mean()) if len(like) else None, **rate_test(int((dec["cover_by"] > 0).sum()), len(dec))}})
    return out


def detectable(n: int) -> float:
    """Smallest share of games fixed against the crowd that this sample would very likely reveal."""
    return min(1.0, 2 * 2.8 * 0.5 / math.sqrt(n)) if n else 1.0


def run(bios: dict) -> tuple[dict, dict, dict, pd.DataFrame, dict]:
    m = games()
    g = learn.all_games(m)
    logs = learn.all_logs(load(LOGS, LOG_COLS))
    careers = pd.read_csv(CAREERS, dtype={"pid": "string"}) if CAREERS.exists() else None
    pf = player_frames(g, bios, logs, careers)
    props = prop_results(pf["logs"], learn.all_lines(load(PROPS, PROP_COLS)))
    info, fitted = study(g, props, logs)
    v = public_view(m)
    v = v[v["cover_by"] != 0]
    n80 = int((v["money"] >= 80).sum())
    report = {"games": len(m), "from": m["date"].min(), "to": m["date"].max(), "all_games": info["games"], "all_from": info["since"], "with_splits": len(v), "buckets": bucket_table(v),
              "lopsided": lopsided(v), "slope": slope(v), "theories": theories(m, g, pf, props), "model": info, "strange": strange_games(v), "seasons": by_season(g),
              "returns": return_table(pf, props), "star_months": star_months(props), "prop_buckets": prop_buckets(props), "prop_periods": prop_periods(props, g),
              "n80": n80, "detectable": detectable(n80), "prop_lines": len(props), "player_games": len(logs)}
    return report, lookup_rows(m), fitted, m, pf
