# Line Check NBA

A website that answers two questions about upcoming NBA games:

1. **What should I know before I bet?** Injuries, players facing an old team, players coming back from sitting out, tired teams, travel and weather, where the money is, and team news.
2. **Is it rigged?** Every common theory about the betting market tested on up to 19,000 games since 2011, a calculator ("if this much money is on a team, how often do they lose?"), and machine learning models that look for mistakes in spreads, totals and player lines, and for patterns against the crowd.

**Live site:** https://tonypeonio.github.io/nba-line-check/

It updates itself through the day using GitHub Actions. The schedule offers a run every 15 minutes and refreshes the page when it is more than 40 minutes old. GitHub skips or delays many scheduled runs, so gaps of several hours can happen; the page shows when it was last updated. No server, API keys or manual steps are involved.

## How it works

| Step | File |
|---|---|
| Add finished games to the history | `scraper/history.py`, `scraper/weather.py` |
| Rosters, former teams | `scraper/players.py` |
| Facts for upcoming games | `scraper/facts.py` |
| Theory tests and the page's numbers | `scraper/model.py` |
| Machine learning: inputs, models, scoring | `scraper/learn.py` |
| One-time import of earlier seasons (needs `pyarrow`) | `scripts/backfill_old.py` |
| Run everything | `scraper/run.py` |
| The page | `docs/` |
| Schedule and publishing | `.github/workflows/update.yml` |

If one source is down, the page says so and the rest still updates. If the finished data fails the checks in `tests/`, nothing is published and the last good page stays up.

## How the theories are tested

- Game bets are measured against the closing spread, total or odds. Player bets are measured against the opening line and price.
- Each result shows its sample size and 95% range. Verdicts are corrected for the number of theories tried (Holm method).
- Models predict each month (each quarter for player lines) using only earlier games. Their record on the page is entirely from games they had not seen.
- Inputs and settings were chosen on games before October 2025. Results from then on are listed separately as the true test.
- Tests in `tests/test_logic.py` change later results and confirm that earlier inputs do not move.
- A test in `tests/test_logic.py` plants a fake fix in simulated games and confirms the method finds it.

## Known limits

- Betting splits are what a group of sportsbooks reports. They cover October 2023 onward.
- Reported splits were far more lopsided in 2023-24 than in later seasons, so most games with 90% or more of the money on one side come from that season. The page also tests the most lopsided tenth of every season.
- Opening lines for 2023-24 are the median of the sportsbooks in ESPN's archive. Later seasons use Action Network's opener.
- Closing lines go back to December 2011; about 1% of older games lack one. About 7% of games before 2022-23 lack an opening line, and 2022-23 has none. Referees are on record since December 2015.
- Older closing lines come from an archive. Where ESPN has sportsbooks on file (2013-14 on), the two agree within a point on about 99% of spreads and within two points on about 99% of totals; the few large gaps were settled with a third source or dropped. For 2012-13 only spreads could be checked, against projections, and 2011-12 could not be checked.
- Player lines start in October 2022 and are missing for some months; the page lists the months it has. They come from one sportsbook at a time. The last price before a game is on record only since October 2025.
- The player-line model shows a small profit at opening prices and none at the last price on record, so the page lists no player picks.
- Player lines at long odds (an implied chance outside 35% to 65%) are treated as alternate lines and left out.
- The data can show patterns. It cannot show who placed a bet or why a player missed a shot.

## Run it yourself

```
pip install -r requirements.txt
python -m scraper.run
python -m http.server --directory docs
```

## Sources

ESPN, Action Network, NBA.com and Open-Meteo. Lines for 2011 to 2022 come from [flancast90/sportsbookreview-scraper](https://github.com/flancast90/sportsbookreview-scraper) (MIT license). Schedules and player box scores for earlier seasons come from [sportsdataverse](https://github.com/sportsdataverse/sportsdataverse-data) (CC BY 4.0), reformatted. Not affiliated with the NBA or any sportsbook.

For information only. If betting stops being fun, call or text 1-800-GAMBLER (US).
