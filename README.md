# Line Check NBA

A website that answers two questions about upcoming NBA games:

1. **What should I know before I bet?** Injuries, players facing an old team, players coming back from sitting out, tired teams, travel and weather, where the money is, and team news.
2. **Is it rigged?** Every common theory about the betting market tested on thousands of past games, a calculator ("if this much money is on a team, how often do they lose?"), and a machine learning model that looks for patterns against the crowd.

**Live site:** https://tonypeonio.github.io/nba-line-check/

It updates itself through the day using GitHub Actions. The schedule offers a run every 15 minutes and refreshes the page when it is more than 40 minutes old. GitHub skips or delays many scheduled runs, so gaps of several hours can happen; the page shows when it was last updated. No server, API keys or manual steps are involved.

## How it works

| Step | File |
|---|---|
| Add finished games to the history | `scraper/history.py`, `scraper/weather.py` |
| Rosters, former teams | `scraper/players.py` |
| Facts for upcoming games | `scraper/facts.py` |
| Theory tests and machine learning | `scraper/model.py` |
| Run everything | `scraper/run.py` |
| The page | `docs/` |
| Schedule and publishing | `.github/workflows/update.yml` |

If one source is down, the page says so and the rest still updates. If the finished data fails the checks in `tests/`, nothing is published and the last good page stays up.

## How the theories are tested

- Game bets are measured against the closing spread, total or odds. Player bets are measured against the opening line and price.
- Each result shows its sample size and 95% range. Verdicts are corrected for the number of theories tried (Holm method).
- The model predicts each month using only games finished before that month started. Its record on the page is entirely from games it had not seen.
- A test in `tests/test_logic.py` plants a fake fix in simulated games and confirms the method finds it.

## Known limits

- Betting splits are what a group of sportsbooks reports. They cover October 2023 onward.
- Reported splits were far more lopsided in 2023-24 than in later seasons, so most games with 90% or more of the money on one side come from that season. The page also tests the most lopsided tenth of every season.
- Opening lines for 2023-24 are the median of the sportsbooks in ESPN's archive. Later seasons use Action Network's opener.
- Player lines are missing for some months; the page lists the months it has.
- Player results cover players on a current NBA roster.
- The data can show patterns. It cannot show who placed a bet or why a player missed a shot.

## Run it yourself

```
pip install -r requirements.txt
python -m scraper.run
python -m http.server --directory docs
```

## Sources

ESPN, Action Network, NBA.com, Open-Meteo, and the 2011-2022 line archive from [flancast90/sportsbookreview-scraper](https://github.com/flancast90/sportsbookreview-scraper) (MIT license). Not affiliated with the NBA or any sportsbook.

For information only. If betting stops being fun, call or text 1-800-GAMBLER (US).
