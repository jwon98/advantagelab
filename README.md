# Advantage Lab

A team of agents that looks for sports bets where one price looks wrong compared with the rest of the
market, at sportsbooks and on Kalshi. It shows each one as a card in a swipe feed, and it grades every
pick after the game against prices recorded before it started. **Paper bets only. 21+.** Nothing here
places a real bet.

> Work in progress (Dec 4, 2026). What works so far: the price collector, the betting math, and the app
> shell. The feed, saved bets, scoreboard and ask tabs are next. The design is in [DESIGN.md](DESIGN.md).

Deployed app: https://advantagelab-git-1083514079301.us-east1.run.app (sign in with a Columbia account)

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

```powershell
uv sync
Copy-Item .env.example .env     # then fill in ODDS_API_KEY and the other values
uv run pytest -q                 # offline tests, no keys needed
uv run app.py                    # http://localhost:8080
```

## The collector

Records Kalshi prices (free, every run) and sportsbook odds from The Odds API. Sportsbook pulls happen
only in a few daily "pick windows" and just before games start, to stay inside the free plan's 500
credits a month.

```powershell
uv run python -m advantagelab.collector --dry-run   # free calls only, shows what would be paid for
uv run python -m advantagelab.collector             # one real run
powershell -ExecutionPolicy Bypass -File scripts\run_collector.ps1   # every 5 minutes
```

Snapshots go to `data/snapshots/` and, if `SNAPSHOT_BUCKET` is set, to Cloud Storage.

## Project layout

```
app.py                 web app (FastAPI)
advantagelab/config.py      settings from environment variables
advantagelab/oddsmath.py    betting math: odds, no-vig probability, EV, Kelly, Kalshi fees, CLV, Brier
advantagelab/collector.py   what to pull and when, with the credit budget guard
advantagelab/sources/       The Odds API and Kalshi clients
advantagelab/snapshots.py   local + Cloud Storage snapshot files
tests/                 offline tests (recorded API responses, no network)
```
