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
uv run python -m advantagelab.referee               # grade from saved scores (no paid calls)
uv run python -m advantagelab.scoreboard            # rebuild the Scoreboard baselines (no paid calls)
uv run python -m advantagelab.stats --backfill      # load results data for trends (NBA needs BALLDONTLIE_API_KEY)
powershell -ExecutionPolicy Bypass -File scripts\run_collector.ps1   # every 5 minutes
```

Snapshots go to `data/snapshots/` and, if `SNAPSHOT_BUCKET` is set, to Cloud Storage.

In the cloud, the collector runs as a Cloud Run Job (`collector`) that Cloud Scheduler starts every
5 minutes (see Deploy).

## Deploy

All of it runs in Google Cloud, region `us-east1`:

- **Web app:** Cloud Run service `advantagelab-git`. It deploys from GitHub on every push to `main`
  (Developer Connect, buildpacks, entrypoint `uvicorn app:app --host 0.0.0.0 --port $PORT`).
  Identity-Aware Proxy limits it to columbia.edu accounts. Environment variable: `SNAPSHOT_BUCKET`.
- **Collector:** Cloud Run Job `collector`, built from the same image. Its command is
  `launcher python -m advantagelab.collector`. Keys come from Secret Manager (`ODDS_API_KEY`,
  `BALLDONTLIE_API_KEY`). After new prices it also refreshes the results data (once a day) and has the
  card builder write cards with Gemini on Vertex AI (`CARD_BUILDER=off` turns that off).
- **Schedule:** Cloud Scheduler job `collector-every-5-min`, which starts the collector job every
  5 minutes.
- **Shared state:** snapshots and the collector's state file live in the Cloud Storage bucket, so every
  run sees what earlier runs did.

A push updates the web app, but not the collector job. After a push that changes the collector, once
the new build is live, run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\update_collector_job.ps1
```

Useful checks:

```powershell
gcloud run jobs executions list --job=collector --region=us-east1 --limit=5
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="collector"' --freshness=30m --format="value(textPayload)"
gcloud scheduler jobs pause collector-every-5-min --location=us-east1    # stop the schedule (resume to restart)
```

## Project layout

```
app.py                 web app (FastAPI)
advantagelab/config.py      settings from environment variables
advantagelab/oddsmath.py    betting math: odds, no-vig probability, EV, Kelly, Kalshi fees, CLV, Brier
advantagelab/collector.py   what to pull and when, with the credit budget guard
advantagelab/sources/       The Odds API and Kalshi clients, nflverse and balldontlie results
advantagelab/snapshots.py   local + Cloud Storage snapshot files
advantagelab/scouts/        the scouts, run in parallel (price.py: outlier prices across books,
                            market.py: Kalshi ladder lines no sportsbook prices, favorite side only,
                            logic.py: linked Kalshi markets that contradict each other after fees)
advantagelab/logicwatch.py  the Logic Scout's 30-minute sweep of props and more sports, and its tally
advantagelab/ladder.py      the model that prices lines no sportsbook offers, from the books' main line
advantagelab/candidates.py  the candidate format every scout returns (schema-checked)
advantagelab/risk.py        Risk Manager: the rules a candidate must pass to become a pick
advantagelab/ledger.py      append-only, hash-chained ledger of picks and grades (Firestore)
advantagelab/pipeline.py    pull → scouts → Risk Manager → ledger, run by the collector
advantagelab/referee.py     grades picks after the game: result, closing line value, profit
advantagelab/kalshi_venue.py  Kalshi contracts matched to the same games, priced with the fee included
advantagelab/quotes.py      the newest recorded price for any bet at any venue (no paid calls)
advantagelab/mockbets.py    users' mock bets: place (with an "odds changed" check), cancel, grade
advantagelab/scoreboard.py  Scoreboard: agent grades, baselines on the same games, calibration, your record
advantagelab/cardbuilder.py card builder: fact sheet, Trend agent (SQL), Advocate, Skeptic, Editor, number checks
advantagelab/stats.py       results data for trends: the team_games table, read-only SQL (DuckDB), daily refresh
advantagelab/llm.py         Gemini calls on Vertex AI: JSON with a schema, retries, a cap on parallel calls
advantagelab/feed.py        feed cards ("Edge found" picks re-priced at your books, "Best price" cards), Saved status
advantagelab/users.py       per-user settings (books, sports, bet types), swipes, saved cards (Firestore)
static/                the web page: plain HTML, CSS and JavaScript modules, no build step
static/js/feed.js      the swipe feed (scroll-snap reel, drag to save or pass, keys, undo)
scripts/               collector loop for a laptop, collector job update
tests/                 offline tests (recorded API responses, no network)
tests/test_browser.py  phone-size browser tests with Playwright (uses an installed Edge or Chrome, skipped if none)
```
