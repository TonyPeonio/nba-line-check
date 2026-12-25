"""Confirms which of the two unlabelled prices is the over.

When a book makes one side dearer it expects that side to win more often. If the first price is the over,
lines where the first price is dearer must go over more often than lines where the second is dearer.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scraper import model as M, players as P  # noqa: E402

d = M.prop_results(M.player_frames(M.games(), P.load_bios())["logs"]).dropna(subset=["px_over", "px_under"])
d = d.assign(over=d["actual"] > d["open"], gap=M.implied(d["px_over"]) - M.implied(d["px_under"]))
for book, x in d.groupby("book"):
    a, b = x[x["gap"] > 0.05]["over"], x[x["gap"] < -0.05]["over"]
    print(f"book {book}: over hit {a.mean():.3f} (n={len(a)}) when its price is dearer, {b.mean():.3f} (n={len(b)}) when cheaper")
    assert a.mean() > b.mean(), "price order looks reversed"
