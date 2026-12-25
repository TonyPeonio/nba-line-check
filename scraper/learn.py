"""The learning side: inputs known before tip-off, honest walk-forward testing, and the models themselves.

Rules that keep the scores honest:
  * every input is built only from games that finished before the one being predicted
  * every prediction comes from a model trained only on earlier months
  * inputs and settings were chosen on games before EXAM; results from EXAM onward are reported separately
"""
from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from .common import HISTORY, TEAMS, miles, wilson
from .history import REF_COLS, REFS, load

EXAM = "2025-10-01"
OLD_GAMES = HISTORY / "oldgames.csv"
BASE = ["eid", "date", "start", "type", "season", "home", "away", "hs", "as", "neutral", "sp_open", "sp_close", "tot_open", "tot_close"]
SPLITS = ["mon_home", "tix_home", "mon_over", "tix_over", "mlmon_home"]
ELO_K, ELO_HOME, ELO_KEEP = 0.06, 2.3, 0.7


def all_games(m: pd.DataFrame) -> pd.DataFrame:
    """Every game with a line since 2011, oldest first. Splits are blank before October 2023."""
    cols = BASE + SPLITS
    old = pd.read_csv(OLD_GAMES, dtype={"eid": "string"}) if OLD_GAMES.exists() else pd.DataFrame(columns=BASE)
    g = pd.concat([old.reindex(columns=cols), m.reindex(columns=cols)], ignore_index=True)
    g["season"] = pd.to_numeric(g["season"]).astype(int)
    for c in cols[7:]:
        g[c] = pd.to_numeric(g[c], errors="coerce")
    g.loc[g["sp_close"].abs() > 30, ["sp_open", "sp_close"]] = np.nan
    for a, b in (("sp_open", "sp_close"), ("tot_open", "tot_close")):
        g.loc[(g[a] - g[b]).abs() > 15, a] = np.nan
    g = g.sort_values(["start", "home"], kind="stable").reset_index(drop=True)
    g.loc[g["date"].between("2020-07-30", "2020-10-15"), "neutral"] = 1      # the bubble: nobody was at home
    g["margin"], g["points"] = g["hs"] - g["as"], g["hs"] + g["as"]
    g["cover"], g["extra"] = g["margin"] + g["sp_close"], g["points"] - g["tot_close"]
    return g


def team_table(g: pd.DataFrame) -> pd.DataFrame:
    """Two rows per game, one per team, with what was known about that team before tip-off."""
    n = len(g)
    t = pd.DataFrame({"game": np.r_[np.arange(n), np.arange(n)], "home": np.r_[np.ones(n), np.zeros(n)].astype(int),
                      "team": np.r_[g["home"], g["away"]], "opp": np.r_[g["away"], g["home"]], "site": np.r_[g["home"], g["home"]],
                      "date": pd.to_datetime(np.r_[g["date"], g["date"]]), "season": np.r_[g["season"], g["season"]],
                      "margin": np.r_[g["margin"], -g["margin"]], "cover": np.r_[g["cover"], -g["cover"]],
                      "extra": np.r_[g["extra"], g["extra"]]}).sort_values(["game", "home"], kind="stable")
    who = t.groupby(["team", "season"], sort=False).ngroup()
    k = t.groupby(who, sort=False)
    prev = k["date"].shift(1)
    t["rest"] = (t["date"] - prev).dt.days.clip(1, 8)
    t["b2b"] = (t["rest"] == 1).astype(float)
    t["busy"] = ((t["date"] - k["date"].shift(2)).dt.days <= 3).astype(float) + ((t["date"] - k["date"].shift(3)).dt.days <= 5).astype(float)
    t["last_cover"], t["last_margin"] = k["cover"].shift(1).clip(-25, 25), k["margin"].shift(1).clip(-30, 30)
    for col, name, half in (("cover", "cover_form", 8), ("extra", "extra_form", 8), ("margin", "form", 5)):
        t[name] = k[col].shift(1).groupby(who, sort=False).ewm(halflife=half, min_periods=4).mean().droplevel(0)
    where = k["site"].shift(1).fillna(t["team"])
    pos = {a: (x["lat"], x["lon"]) for a, x in TEAMS.items()}
    cache: dict[tuple, float] = {}
    t["trip"] = [cache.setdefault((a, b), 0.0 if a == b else miles(*pos[a], *pos[b])) for a, b in zip(where, t["site"])]
    t["revenge"] = t.groupby(["team", "opp", "season"], sort=False)["margin"].shift(1).clip(-30, 30)
    t["played"] = k.cumcount()
    return t


def elo_gap(g: pd.DataFrame) -> np.ndarray:
    """Expected home margin from past scores alone, so the model can see where it disagrees with the line."""
    r, year, out = dict.fromkeys(TEAMS, 0.0), None, np.full(len(g), np.nan)
    for i, (s, h, a, m, nt) in enumerate(zip(g["season"], g["home"], g["away"], g["margin"], g["neutral"])):
        if s != year:
            r, year = {k: v * ELO_KEEP for k, v in r.items()}, s
        out[i] = r[h] - r[a] + (0 if nt == 1 else ELO_HOME)
        if m == m:
            step = ELO_K * (max(-25, min(25, m)) - out[i])
            r[h] += step
            r[a] -= step
    return out


def crew_lean(g: pd.DataFrame, refs: pd.DataFrame) -> pd.DataFrame:
    """How far games run past the total, and the home side past the spread, with tonight's officials before tonight."""
    d = g[["date", "home", "away", "extra", "cover"]].reset_index(names="game").merge(refs, on=["date", "home", "away"], how="inner")
    lng = d.melt(id_vars=["game", "extra", "cover"], value_vars=["ref1", "ref2", "ref3"], value_name="ref").dropna(subset=["ref"]).sort_values("game", kind="stable")
    k = lng.groupby("ref", sort=False)
    seen = k.cumcount()
    for c in ("extra", "cover"):
        now = lng[c].fillna(0)
        past = now.groupby(lng["ref"], sort=False).cumsum() - now
        lng[f"ref_{c}"] = past / (seen + 150)        # shrunk towards zero: a referee needs a long record to count
    return lng.groupby("game")[["ref_extra", "ref_cover"]].mean().reindex(range(len(g)))


def game_inputs(g: pd.DataFrame, refs: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per game. Pairs of team inputs become home-minus-away differences for spreads and sums for totals."""
    t = team_table(g)
    h, a = (t[t["home"] == side].set_index("game").sort_index() for side in (1, 0))
    f = pd.DataFrame(index=range(len(g)))
    f["line"], f["size"], f["move"] = g["sp_close"], g["sp_close"].abs(), g["sp_close"] - g["sp_open"]
    f["total"], f["total_move"] = g["tot_close"], g["tot_close"] - g["tot_open"]
    f["playoffs"], f["neutral"] = (g["type"] == "post").astype(float), g["neutral"].fillna(0).astype(float)
    f["early"] = np.minimum(h["played"], a["played"]).clip(upper=30).to_numpy(float)
    for c in ("rest", "b2b", "busy", "last_cover", "last_margin", "cover_form", "form", "trip"):
        f[f"{c}_gap"] = (h[c] - a[c]).to_numpy(float)
    for c in ("b2b", "busy", "extra_form", "trip"):
        f[f"{c}_both"] = (h[c] + a[c]).to_numpy(float)
    f["revenge"] = h["revenge"].to_numpy(float)
    f["elo_vs_line"] = elo_gap(g) + g["sp_close"].to_numpy(float)
    crew = crew_lean(g, load(REFS, REF_COLS) if refs is None else refs)
    f["ref_extra"], f["ref_cover"] = crew["ref_extra"].to_numpy(), crew["ref_cover"].to_numpy()
    f["money"], f["bets"] = g["mon_home"] - 50, g["tix_home"] - 50
    f["money_gap"] = g["mon_home"] - g["tix_home"]
    f["win_money"] = g["mlmon_home"] - 50
    f["over_money"], f["over_bets"] = g["mon_over"] - 50, g["tix_over"] - 50
    return f


SPREAD_IN = ["line", "size", "move", "total", "total_move", "playoffs", "neutral", "early", "rest_gap", "b2b_gap", "busy_gap", "last_cover_gap",
             "last_margin_gap", "cover_form_gap", "form_gap", "trip_gap", "revenge", "elo_vs_line", "ref_cover"]
TOTAL_IN = ["size", "total", "total_move", "move", "playoffs", "neutral", "early", "b2b_both", "busy_both", "extra_form_both", "trip_both", "ref_extra"]
CROWD_IN = ["money", "bets", "money_gap", "win_money"]


# ---------- player lines ----------

STATS = ("pts", "reb", "ast")
MAIN_LINE = (0.35, 0.65)
OLD_LOGS, OLD_PROPS = HISTORY / "oldlogs.csv.gz", HISTORY / "oldprops.csv.gz"


def player_form(logs: pd.DataFrame) -> pd.DataFrame:
    """Every player-game with that player's record going in: season average, recent form, minutes and rest.
    Games not yet played have blank results."""
    d = logs.sort_values(["pid", "date", "eid"], kind="stable").reset_index(drop=True)
    d[[*STATS, "min"]] = d[[*STATS, "min"]].astype(float)
    k, ks = d.groupby("pid", sort=False), d.groupby(["pid", "season"], sort=False)
    who = d["pid"].astype("category").cat.codes      # rows are already in player order, so grouped results line up

    def fading(col, half, by=who, least=1):          # average that weights recent games more
        return col.groupby(by).ewm(halflife=half, min_periods=least).mean().to_numpy()

    d["n_season"], d["n_career"] = ks.cumcount(), k.cumcount()
    d["off"] = (pd.to_datetime(d["date"]) - pd.to_datetime(k["date"].shift(1))).dt.days.clip(1, 60)
    for c in (*STATS, "min"):
        past = d[c].fillna(0).groupby([d["pid"], d["season"]], sort=False).cumsum() - d[c].fillna(0)
        d[f"{c}_season"] = (past / d["n_season"]).where(d["n_season"] > 0)
        d[f"{c}_last"] = before = k[c].shift(1)
        d[f"{c}_form"], d[f"{c}_long"] = fading(before, 4), fading(before, 25)
        if c != "min":
            d[f"{c}_sd"] = before.groupby(who).rolling(30, min_periods=8).std().to_numpy()
    t = logs.assign(**{c: logs[c].astype(float) for c in STATS}).groupby(["eid", "date", "team", "opp"], as_index=False)[list(STATS)].sum(min_count=1).sort_values(["date", "eid"], kind="stable")
    for c in STATS:      # what tonight's opponent usually gives up
        t[f"{c}_allowed"] = t.groupby("opp", sort=False)[c].transform(lambda s: s.shift(1).ewm(halflife=12, min_periods=5).mean())
    return d.merge(t[["eid", "team", *(f"{c}_allowed" for c in STATS)]], on=["eid", "team"], how="left")


def prop_inputs(lines: pd.DataFrame, form: pd.DataFrame, g: pd.DataFrame) -> pd.DataFrame:
    """One row per player line. `form` needs a row for that player and game (its own result is never used here)."""
    out = []
    for c in STATS:
        keep = ["pid", "eid", "season", "team", "opp", "n_season", "n_career", "off", "min_season", "min_form", "min_long", "min_last"]
        f = form[keep + [f"{c}{x}" for x in ("_season", "_form", "_long", "_last", "_sd", "_allowed")]].rename(columns=lambda x: x.replace(f"{c}_", "own_", 1))
        out.append(lines[lines["stat"] == c].merge(f, on=["pid", "eid"], how="inner"))
    d = pd.concat(out, ignore_index=True)
    s = g[["eid", "home", "sp_open", "tot_open", "sp_close", "tot_close", "type"]].drop_duplicates("eid")
    d = d.merge(s, on="eid", how="left")
    side = np.where(d["team"] == d["home"], 1, -1)
    sp, tot = d["sp_open"].fillna(d["sp_close"]), d["tot_open"].fillna(d["tot_close"])
    d["at_home"], d["spread"], d["total"] = (side == 1).astype(float), side * sp, tot
    d["team_total"] = (tot - d["spread"]) / 2
    d["playoffs"] = (d["type"] == "post").astype(float)
    scale = np.sqrt(d["open"] + 1)
    for x in ("season", "form", "long", "last"):
        d[f"vs_{x}"] = (d["open"] - d[f"own_{x}"]) / scale
    d["wobble"] = d["own_sd"] / scale
    d["min_trend"], d["min_change"] = d["min_form"] - d["min_long"], d["min_last"] - d["min_form"]
    d["is_reb"], d["is_ast"] = (d["stat"] == "reb").astype(float), (d["stat"] == "ast").astype(float)
    d["lean"] = np.log(d["fair"] / (1 - d["fair"]))
    d["allowed"] = d["own_allowed"] / d["stat"].map({"pts": 112.0, "reb": 43.5, "ast": 26.0}) - 1
    # A line miles from the player's norm is a data error. Lopsided prices belong to alternate lines, not the main one.
    d["usable"] = d["fair"].between(*MAIN_LINE) & (d["vs_long"].abs() <= 3) & (d["open"] <= 60)
    return d


PROP_IN = ["lean", "open", "vs_season", "vs_form", "vs_long", "vs_last", "wobble", "min_form", "min_trend", "min_change", "n_season", "off", "at_home", "spread",
           "total", "team_total", "allowed", "playoffs", "is_reb", "is_ast"]


def all_logs(logs: pd.DataFrame) -> pd.DataFrame:
    old = pd.read_csv(OLD_LOGS, dtype={"eid": "string", "pid": "string"}) if OLD_LOGS.exists() else logs.iloc[:0]
    return pd.concat([old, logs], ignore_index=True)


def all_lines(props: pd.DataFrame) -> pd.DataFrame:
    old = pd.read_csv(OLD_PROPS, dtype={"eid": "string", "pid": "string"}) if OLD_PROPS.exists() else props.iloc[:0]
    return pd.concat([old, props], ignore_index=True)


# ---------- models ----------

def _ridge():
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), Ridge(alpha=2000))


def _logit(c: float = 0.01):
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=c, max_iter=1000))


class Blend:
    """The average of a simple weighted sum and small decision trees. Together they beat either one on seasons before the exam."""

    def fit(self, X, y):
        from sklearn.ensemble import HistGradientBoostingClassifier
        self.parts = [_logit(), HistGradientBoostingClassifier(max_iter=100, learning_rate=0.04, max_leaf_nodes=6, min_samples_leaf=500,
                                                               l2_regularization=30, early_stopping=False, random_state=7)]
        self.parts[0].fit(tidy(X), y)
        self.parts[1].fit(X, y)
        return self

    def predict_proba(self, X):
        p = (self.parts[0].predict_proba(tidy(X))[:, 1] + self.parts[1].predict_proba(X)[:, 1]) / 2
        return np.column_stack([1 - p, p])


def tidy(X: pd.DataFrame) -> pd.DataFrame:
    """Reins in extreme values, which would otherwise pull a weighted sum around."""
    X = X.copy()
    for c in X.columns:
        if c.startswith("vs_"):
            X[c] = X[c].clip(-2, 2)
        elif c in ("min_trend", "min_change"):
            X[c] = X[c].clip(-10, 10)
    if "open" in X:
        X["open"], X["off"], X["n_season"] = np.log1p(X["open"]), np.log(X["off"]), X["n_season"].clip(upper=40)
    return X


def walk_forward(X: pd.DataFrame, y, month: pd.Series, make, first: str, known=None, least: int = 500) -> np.ndarray:
    """Predict each period with a model trained only on earlier ones. `known` marks rows whose result can be learned from."""
    y, month = np.asarray(y, float), month.to_numpy()
    known = np.ones(len(X), bool) if known is None else np.asarray(known)
    out = np.full(len(X), np.nan)

    def one(mo):
        train, test = known & (month < mo), known & (month == mo)
        if train.sum() >= least:
            model, cols = fit(X[train], y[train], make)
            out[test] = guess(model, X.loc[test, cols])

    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        list(pool.map(one, sorted(set(month[known & (month >= first)]), reverse=True)))      # biggest first keeps the cores evenly busy
    return out


def fit(X: pd.DataFrame, y, make):
    cols = [c for c in X if X[c].nunique() > 1]      # an input with no history yet cannot teach anything
    return make().fit(X[cols], y), cols


def guess(model, X: pd.DataFrame) -> np.ndarray:
    return model.predict_proba(X)[:, 1] if hasattr(model, "predict_proba") else model.predict(X)


def crowd_inputs(g: pd.DataFrame, f: pd.DataFrame, cover_guess) -> pd.DataFrame:
    """The same game seen from the side holding most of the money, plus what the 16-season model expects for that side."""
    s = np.where(f["money"] >= 0, 1.0, -1.0)
    d = pd.DataFrame({"money": f["money"].abs(), "bets": s * f["bets"], "money_gap": s * f["money_gap"], "win_money": s * f["win_money"], "line": s * f["line"],
                      "move": s * f["move"], "at_home": s, "expected": s * np.asarray(cover_guess), "total": f["total"], "over_money": f["over_money"]}, index=f.index)
    d["lost"] = np.where(g["cover"] == 0, np.nan, (s * g["cover"] < 0).astype(float))
    d.loc[f["money"].isna() | g["cover"].isna(), "lost"] = np.nan
    return d


# ---------- scoring ----------

BREAK_EVEN = 110 / 210      # win rate needed to profit at the usual -110 price
SPREAD_SD, TOTAL_SD = 12.8, 17.8      # how far results usually land from the line


def _chance(points, sd) -> np.ndarray:
    return np.array([0.5 * (1 + math.erf(abs(x) / sd / math.sqrt(2))) if x == x else np.nan for x in points])


def line_record(guess_, result, date: pd.Series, sd: float) -> dict:
    """Win record of siding with the model against the closing line: every game, and only where it saw a big enough edge."""
    guess_, result = np.asarray(guess_, float), np.asarray(result, float)
    ok = ~np.isnan(guess_) & ~np.isnan(result) & (result != 0)
    right, p = (np.sign(guess_) == np.sign(result)), _chance(guess_, sd)

    def tier(keep):
        n, k = int(keep.sum()), int(right[keep].sum())
        lo, hi = wilson(k, n)
        return {"n": n, "k": k, "rate": k / n if n else None, "lo": lo, "hi": hi, "units": k * 100 / 110 - (n - k)}

    late = (date >= EXAM).to_numpy()
    return {"every": tier(ok), "picks": tier(ok & (p >= BREAK_EVEN)), "exam": tier(ok & late), "exam_picks": tier(ok & late & (p >= BREAK_EVEN))}


def payout(odds):
    odds = np.asarray(odds, float)
    return np.where(odds < 0, -100 / odds, odds / 100)


def values(p, over, under) -> tuple[np.ndarray, np.ndarray]:
    """Expected profit per $1 on each side, if the model's chance of the over is right."""
    p = np.asarray(p, float)
    return p * (1 + payout(over)) - 1, (1 - p) * (1 + payout(under)) - 1


def prop_record(d: pd.DataFrame, p) -> dict:
    """Return of taking the model's side whenever it expects a profit at the opening price."""
    e = d.assign(p=p).dropna(subset=["p"])
    o, u = values(e["p"], e["px_over"], e["px_under"])
    e["value"], e["is_over"] = np.maximum(o, u), o > u
    e["ret"] = np.where(o > u, e["ret_over"], e["ret_under"])

    def logloss(q, y):
        return float(-(y * np.log(q) + (1 - y) * np.log(1 - q)).mean()) if len(y) else None

    def part(x):
        if x.empty:
            return {"n": 0}
        day = x.groupby("date")["ret"].agg(["sum", "size"])      # games on one night share their luck, so nights are the unit
        ret = float(x["ret"].mean())
        se = math.sqrt(float(((day["sum"] - day["size"] * ret) ** 2).sum())) / len(x)
        return {"n": len(x), "win": float((x["ret"] > 0).mean()), "overs": float(x["is_over"].mean()), "ret": ret, "lo": ret - 1.96 * se, "hi": ret + 1.96 * se}

    def span(x):
        still = x[(x["last"] - x["open"]).abs() < 0.5]
        return {"lines": len(x), "from": x["date"].min() if len(x) else None, "to": x["date"].max() if len(x) else None,
                "model": logloss(x["p"], x["over"]), "price": logloss(x["fair"], x["over"]),
                "picks": part(x[x["value"] >= 0]), "strong": part(x[x["value"] >= 0.04]), "still": part(still[still["value"] >= 0]),
                "all_overs": float(x["ret_over"].mean()) if len(x) else None, "all_unders": float(x["ret_under"].mean()) if len(x) else None}

    return {"before": span(e[e["date"] < EXAM]), "exam": span(e[e["date"] >= EXAM]), "every": span(e), "late": late_prices(e, part)}


def late_prices(e: pd.DataFrame, part) -> dict:
    """The same bets for someone who arrives late: the number has not moved, but the price is the last one on record.
    "kept" is the opening picks paid at the last price; "picks" chooses again by the last price."""
    if "now_over" not in e:
        return {}
    x = e[(e["last"] == e["open"]) & e["now_over"].notna() & e["now_under"].notna()].copy()
    if x.empty:
        return {}
    won = x["over"] == 1
    over, under = np.where(won, payout(x["now_over"]), -1.0), np.where(won, -1.0, payout(x["now_under"]))
    first = x["value"] >= 0
    kept = part(x.assign(ret=np.where(x["is_over"], over, under))[first])
    o, u = values(x["p"], x["now_over"], x["now_under"])
    again = x.assign(ret=np.where(o > u, over, under), is_over=o > u, value=np.maximum(o, u))
    return {"from": x["date"].min(), "lines": len(x), "opening": part(x[first]), "kept": kept, "picks": part(again[again["value"] >= 0])}


def quarter(date: pd.Series) -> pd.Series:
    return pd.Series(pd.PeriodIndex(date, freq="Q").astype(str), index=date.index)
