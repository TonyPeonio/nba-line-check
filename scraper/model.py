"""Tests whether NBA betting results look manipulated, and trains a model to look for hidden patterns.

Ground rules, so the page never claims more than the data shows:
  * every theory gets a sample size, a 95% range and a p-value corrected for testing many theories
  * the model is only scored on games played after everything it was trained on
  * "strange" games are called strange, never fixed
"""
from __future__ import annotations

import math
import warnings

import numpy as np
import pandas as pd

from .common import HISTORY, wilson
from .history import LOG_COLS, LOGS, MARKET, MARKET_COLS, PROP_COLS, PROPS, REF_COLS, REFS, load

BREAK_EVEN = 110 / 210  # win rate needed to profit at the usual -110 price
WEATHER = HISTORY / "weather.csv"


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

def player_frames(m: pd.DataFrame, bios: dict) -> dict:
    """How players score against former teams and in the first game after sitting out."""
    logs = load(LOGS, LOG_COLS)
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
    first_seen = logs.groupby(["pid", "team"])["date"].min().to_dict()
    stints = {p: b["stints"] for p, b in bios.items()}

    def former(pid, team, opp, date, season):
        if team == opp:
            return False
        if first_seen.get((pid, opp), "9999") < date:
            return True
        return any(s["team"] == opp and s["start"] < season - 1 for s in stints.get(pid, []))

    logs["former"] = [former(*k) for k in zip(logs["pid"], logs["team"], logs["opp"], logs["date"], logs["season"])]

    # Team games missed between two appearances for the same team in the same season.
    sched: dict[tuple, list] = {}
    for d, s, h, a in zip(m["date"], m["season"], m["home"], m["away"]):
        for t in (h, a):
            sched.setdefault((t, int(s)), []).append(d)
    pos = {k: {d: i for i, d in enumerate(sorted(set(v)))} for k, v in sched.items()}
    prev = logs.groupby(["pid", "season", "team"])["date"].shift(1)
    missed = []
    for t, s, d, p in zip(logs["team"], logs["season"], logs["date"], prev):
        at = pos.get((t, int(s)), {})
        missed.append(at[d] - at[p] - 1 if isinstance(p, str) and d in at and p in at else -1)
    logs["missed"] = missed
    regular = logs[(logs["others"] >= 9) & (logs["usual_min"] >= 15)]
    return {"old_team": regular[regular["former"]], "back": regular[regular["missed"] >= 1], "logs": logs, "regular": regular}


def prop_results(logs: pd.DataFrame) -> pd.DataFrame:
    p = load(PROPS, PROP_COLS)
    if p.empty or logs.empty:
        return pd.DataFrame(columns=["stat", "open", "actual"])
    long = logs.melt(id_vars=["pid", "eid"], value_vars=["pts", "reb", "ast"], var_name="stat", value_name="actual")
    d = p.merge(long, on=["pid", "eid", "stat"], how="inner").dropna(subset=["open", "actual"])
    d = d[d["open"] != d["actual"]].copy()
    d["over"] = (d["actual"] > d["open"]).astype(int)
    a, b = implied(d["px_over"]), implied(d["px_under"])
    d["fair"] = np.where((a + b > 1) & (a + b < 1.2), a / (a + b), np.nan)     # over's chance once the book's cut is removed
    pay = np.where(d["px_over"] < 0, -100 / d["px_over"], d["px_over"] / 100)
    payu = np.where(d["px_under"] < 0, -100 / d["px_under"], d["px_under"] / 100)
    d["ret_over"], d["ret_under"] = np.where(d["over"] == 1, pay, -1.0), np.where(d["over"] == 0, payu, -1.0)
    return d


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


def prop_periods(props: pd.DataFrame) -> list[list[str]]:
    """Runs of months that have player lines, so the page can say plainly what is missing."""
    n = props["date"].str[:7].value_counts()
    runs: list[list[str]] = []
    for mo in sorted(n[n >= 100].index):
        if runs and pd.Period(runs[-1][1]) + 1 == pd.Period(mo):
            runs[-1][1] = mo
        else:
            runs.append([mo, mo])
    return runs


def star_months(props: pd.DataFrame) -> list[dict]:
    x = props[(props["stat"] == "pts") & (props["open"] >= 24.5)].dropna(subset=["fair"])
    return [{"month": k, "n": len(g), "rate": float(g["over"].mean())} for k, g in x.groupby(x["date"].str[:7]) if len(g) >= 40]


# ---------- theories ----------

def theories(m: pd.DataFrame, pf: dict, props: pd.DataFrame) -> list[dict]:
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
    add("upset90", "market", "Teams with 90% of the win bets get upset more than the odds say",
        "Actual wins compared with the win chance built into the final odds", st, what="won the game")
    x = v[(v["tickets"] >= 60) & (v["move"] >= 1)]
    add("reverse", "market", "When the line moves against the crowd, the crowd gets burned",
        "60% or more of bets on a team, yet the line moved a point or more the other way", rate_test(int((x["cover_by"] > 0).sum()), len(x)),
        what="covered the spread")
    x = v[(v["money"] >= 60) & (v["money"] - v["tickets"] >= 20)]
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

    r = load(REFS, REF_COLS).merge(t[["date", "home", "away", "points", "tot_close"]], on=["date", "home", "away"])
    if len(r):
        r["over"] = (r["points"] > r["tot_close"]).astype(int)
        lng = r.melt(id_vars=["over"], value_vars=["ref1", "ref2", "ref3"], value_name="ref").dropna(subset=["ref"])
        g = lng.groupby("ref")["over"].agg(["sum", "size"])
        g = g[g["size"] >= 60]
        base = lng["over"].mean()
        z2 = (g["sum"] - g["size"] * base) ** 2 / (g["size"] * base * (1 - base))
        chi, k = float(z2.sum()), len(g)
        z = ((chi / k) ** (1 / 3) - (1 - 2 / (9 * k))) / math.sqrt(2 / (9 * k)) if k else 0
        add("refs", "market", "Some referees swing games to the over or the under",
            "Spread between referees compared with what luck alone produces", {"n": int(g["size"].sum()), "refs": k, "ratio": chi / k if k else 1,
            "lo": None, "hi": None, "p": 0.5 * math.erfc(z / math.sqrt(2))}, kind="spread", sign=1)

    for key, frame, claim, how in (
        ("oldteam", pf.get("old_team"), "Players step up against their old team", "Points against a former team, minus the same player's average in every other game that season"),
        ("back", pf.get("back"), "Players get a scoring boost after sitting out", "Points in the first game back, minus the same player's average in every other game that season")):
        if frame is not None and len(frame):
            mins = mean_test(frame["diff_min"], frame["pid"])
            add(key, "player", claim, how, mean_test(frame["diff"], frame["pid"]), kind="mean", sign=1, minutes=mins["mean"])

    b2b = schedule_spots(m)
    x = b2b[b2b["tired"] & (b2b["cover_by"] != 0)]
    add("tired", "situation", "Tired teams lose the bet", "Played last night while the opponent rested, against the closing spread",
        rate_test(int((x["cover_by"] > 0).sum()), len(x)), what="covered the spread")
    wx = weather_games(m)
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
            q["verdict"] = "opposite" if not right_way else "slight" if q["kind"] == "rate" and abs(size) < 0.02 else "yes"
        else:
            q["verdict"] = "no"
    return out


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

FEATURES = ["money", "tickets", "gap", "line", "abs_line", "move", "pub_home", "tot_close", "tot_move", "mon_over", "slate",
            "showcase", "playoffs", "ml_money", "edge_ml"]
FEATURE_NAMES = {"money": "Share of money", "tickets": "Share of bets", "gap": "Money minus bets", "line": "Spread of the popular team",
                 "abs_line": "Size of the spread", "move": "Line movement", "pub_home": "Popular team at home", "tot_close": "Total points line",
                 "tot_move": "Total movement", "mon_over": "Money on the over", "slate": "Games that night", "showcase": "National TV",
                 "playoffs": "Playoffs", "ml_money": "Money on them to win", "edge_ml": "Odds vs spread mismatch"}


def features(v: pd.DataFrame) -> pd.DataFrame:
    f = pd.DataFrame(index=v.index)
    f["money"], f["tickets"], f["gap"] = v["money"], v["tickets"], v["money"] - v["tickets"]
    f["line"], f["abs_line"], f["move"] = v["line"], v["line"].abs(), v["move"]
    f["pub_home"], f["tot_close"], f["tot_move"] = v["pub_home"], v["tot_close"], v["tot_close"] - v["tot_open"]
    f["mon_over"], f["slate"], f["showcase"] = v["mon_over"], v["slate"], v["showcase"].astype(int)
    f["playoffs"] = (v["type"] == "post").astype(int)
    f["ml_money"] = np.where(v["pub_home"] == 1, v["mlmon_home"], 100 - v["mlmon_home"])
    f["edge_ml"] = v["p_win"] - 1 / (1 + np.exp(0.148 * v["line"]))   # moneyline win chance minus the chance the spread implies
    return f[FEATURES].astype(float)


def _models():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return {
        "simple": lambda: make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=0.05, max_iter=2000)),
        "trees": lambda: HistGradientBoostingClassifier(max_iter=120, learning_rate=0.04, max_leaf_nodes=8, min_samples_leaf=60,
                                                        l2_regularization=5.0, random_state=7),
    }


def walk_forward(v: pd.DataFrame, make, first_test: str = "2024-10-01") -> pd.Series:
    """Predict each month using only games finished before that month began."""
    X, y, month = features(v), (v["cover_by"] < 0).astype(int), v["date"].str[:7]
    pred = pd.Series(np.nan, index=v.index)
    for mo in sorted(month[v["date"] >= first_test].unique()):
        train, test = month < mo, month == mo
        if train.sum() < 500:
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            cols = [c for c in FEATURES if X.loc[train, c].nunique() > 1]   # skip inputs with no history yet
            pred[test] = make().fit(X.loc[train, cols], y[train]).predict_proba(X.loc[test, cols])[:, 1]
    return pred


def score(pred: pd.Series, v: pd.DataFrame) -> dict:
    """Out-of-sample record of betting whichever side the model preferred, by confidence."""
    from sklearn.metrics import log_loss, roc_auc_score
    ok = pred.notna()
    p, y = pred[ok].to_numpy(), (v.loc[ok, "cover_by"] < 0).astype(int).to_numpy()
    rng = np.random.default_rng(7)
    auc = roc_auc_score(y, p)
    shuffled = [roc_auc_score(rng.permutation(y), p) for _ in range(400)]
    out = {"n": int(ok.sum()), "from": v.loc[ok, "date"].min(), "to": v.loc[ok, "date"].max(), "auc": auc,
           "auc_p": (1 + sum(s >= auc for s in shuffled)) / 401, "logloss": log_loss(y, p), "coin": math.log(2), "tiers": []}
    for label, cut in (("Every game", 0.0), ("Leaning (52.4%+)", BREAK_EVEN - 0.5), ("Confident (55%+)", 0.05)):
        pick = np.abs(p - 0.5) >= cut
        right = ((p >= 0.5).astype(int) == y)[pick]
        n, k = int(pick.sum()), int(right.sum())
        lo, hi = wilson(k, n)
        out["tiers"].append({"label": label, "n": n, "k": k, "rate": k / n if n else None, "lo": lo, "hi": hi,
                             "units": (k * 100 / 110 - (n - k)) if n else 0})
    return out


def train_and_score(m: pd.DataFrame):
    from sklearn.inspection import permutation_importance
    v = public_view(m)
    v = v[v["cover_by"] != 0]
    scores, preds = {}, {}
    for name, make in _models().items():
        preds[name] = walk_forward(v, make)
        scores[name] = score(preds[name], v)
    best = min(scores, key=lambda k: scores[k]["logloss"])
    X, y = features(v), (v["cover_by"] < 0).astype(int)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        final = _models()[best]().fit(X, y)
        cut = sorted(v["date"])[int(len(v) * 0.75)]
        probe = _models()["trees"]().fit(X[v["date"] < cut], y[v["date"] < cut])
        imp = permutation_importance(probe, X[v["date"] >= cut], y[v["date"] >= cut], n_repeats=8, random_state=7, scoring="neg_log_loss")
    s = scores[best]
    proven = bool(s["logloss"] < s["coin"] and s["auc_p"] < 0.05 and s["tiers"][1]["lo"] > BREAK_EVEN)
    rank = sorted(zip(FEATURES, imp.importances_mean, imp.importances_std), key=lambda t: -t[1])
    info = {"best": best, "scores": scores, "proven": proven, "trained_on": int(len(v)), "break_even": BREAK_EVEN,
            "importance": [{"name": FEATURE_NAMES[a], "value": b, "sd": c} for a, b, c in rank]}
    return final, info, v, preds[best]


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


def by_season(m: pd.DataFrame) -> list[dict]:
    """Long view back to 2011: a fixed market should leave favourites or overs lopsided."""
    f = HISTORY / "archive_2011_2022.csv"
    cols = ["date", "home", "away", "hs", "as", "sp_open", "sp_close", "tot_open", "tot_close"]
    d = pd.concat([pd.read_csv(f)[cols], m[cols]]) if f.exists() else m[cols]
    d = d.dropna(subset=["sp_close", "tot_close"]).copy()
    y = pd.to_datetime(d["date"])
    d["season"] = y.dt.year + (y.dt.month >= 8)
    d.loc[(d["date"] >= "2020-08-01") & (d["date"] <= "2020-10-15"), "season"] = 2020   # the bubble finished the 2019-20 season
    d["cov"] = d["hs"] - d["as"] + d["sp_close"]
    rows = []
    for s, x in d.groupby("season"):
        fav = x[(x["sp_close"] != 0) & (x["cov"] != 0)]
        k = int((np.sign(-fav["sp_close"]) == np.sign(fav["cov"])).sum())
        t = x[x["hs"] + x["as"] != x["tot_close"]]
        o = int((t["hs"] + t["as"] > t["tot_close"]).sum())
        rows.append({"season": f"{s - 1}-{str(s)[2:]}", "games": len(x), "fav": rate_test(k, len(fav)), "over": rate_test(o, len(t))})
    return rows


def lookup_rows(m: pd.DataFrame) -> dict:
    """Compact history for the in-page calculator."""
    v = public_view(m)
    sides = [[float(l), int(a), int(b), int(w), int(np.sign(c)), None if pd.isna(p) else round(float(p), 3)]
             for l, a, b, w, c, p in zip(v["line"], v["money"], v["tickets"], v["won"], v["cover_by"], v["p_win"])]
    t = m.dropna(subset=["mon_over", "tix_over", "tot_close"])
    totals = [[float(l), int(a), int(b), int(np.sign(p - l))] for l, a, b, p in zip(t["tot_close"], t["mon_over"], t["tix_over"], t["points"])]
    return {"sides": sides, "totals": totals, "from": v["date"].min(), "to": v["date"].max()}


def tonight(up: pd.DataFrame, history: pd.DataFrame, final) -> list[dict]:
    """The model's read on upcoming games, next to what happened in similar past games."""
    if up.empty:
        return []
    v, h = public_view(prepare(up)), public_view(history)
    if v.empty:
        return []
    p = final.predict_proba(features(v))[:, 1]
    out = []
    for r, q in zip(v.itertuples(), p):
        like = h[((h["line"] - r.line).abs() <= 2.5) & ((h["money"] - r.money).abs() <= 7.5)]
        dec = like[like["cover_by"] != 0]
        out.append({"eid": r.eid, "date": r.date, "home": r.home, "away": r.away, "team": r.pub_team, "money": r.money, "tickets": r.tickets,
                    "line": r.line, "move": r.move, "p_fail": float(q),
                    "like": {"lost": float(1 - like["won"].mean()) if len(like) else None, **rate_test(int((dec["cover_by"] > 0).sum()), len(dec))}})
    return out


def detectable(n: int) -> float:
    """Smallest share of games fixed against the crowd that this sample would very likely reveal."""
    return min(1.0, 2 * 2.8 * 0.5 / math.sqrt(n)) if n else 1.0


def run(bios: dict) -> tuple[dict, dict, object, pd.DataFrame, dict]:
    m = games()
    pf = player_frames(m, bios)
    props = prop_results(pf["logs"])
    final, info, v, pred = train_and_score(m)
    n80 = int((v["money"] >= 80).sum())
    report = {"games": len(m), "from": m["date"].min(), "to": m["date"].max(), "with_splits": len(v), "buckets": bucket_table(v), "lopsided": lopsided(v), "slope": slope(v),
              "theories": theories(m, pf, props), "model": info, "strange": strange_games(v), "seasons": by_season(m),
              "returns": return_table(pf, props), "star_months": star_months(props), "prop_buckets": prop_buckets(props), "prop_periods": prop_periods(props), "n80": n80, "detectable": detectable(n80), "prop_lines": len(props)}
    return report, lookup_rows(m), final, m, pf
