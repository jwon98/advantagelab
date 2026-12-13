# Advantage Lab

Every AI picks service claims a high win rate, and none of them can prove it. Advantage Lab is a team of
agents that looks for sports bets where one price is out of line with the rest of the market, at
sportsbooks and on Kalshi. It shows each one as a card in a swipe feed, explains it with checked
numbers, and grades every pick after the game against prices recorded before it started.
**Paper and mock bets only. 21+.** Nothing here places a real bet or links to a betting site.

**Deployed app: https://advantagelab-git-1083514079301.us-east1.run.app** (sign in with a Columbia
account). The design doc, with the eval results and costs, is [DESIGN.md](DESIGN.md).

How it works in one breath: a collector job records odds every 5 minutes. Four agents run in parallel
on each new pull: three in plain code, plus a Forecaster that makes its own forecast with a language
model, without seeing the odds. A fifth, the Props agent, prices Kalshi's player-prop ladders from the
sportsbooks' prop lines, one game at a time, about 3 hours before each start. On the same prop pull, the
Pick'em agent prices every PrizePicks pick from the sportsbooks' lines and looks for 2-pick entries worth
more than PrizePicks' fixed 3x payout assumes. The feed's **PrizePicks** view shows every PrizePicks line priced
that way and the best 2-pick pairs right now, plus PrizePicks' goblins and demons (easier and harder lines
with their own payouts) with the payout a pair of them needs to break even. A Risk Manager keeps only bets with a positive expected value after fees,
and logs them in a hash-chained ledger. Language-model agents write each card (a Trend agent with SQL,
an Advocate, a Skeptic and an Editor), and code checks every number they write. After the game a
referee (code, not a model) grades every pick and compares it with simple baselines on the same games.

## Three tasks for the grader

The app is built for a phone but works on a desktop. One server is kept running during grading, so the
app opens without a cold start. The first load of a tab can still take a few seconds while it reads the
newest data. Each task takes about 2 minutes.

### 1. Pick your sportsbooks, swipe, save, and see the live status

1. Open the app. You land on the home page. Tap **Open the feed** (or swipe up, or press ↓).
   - To come back home later: tap **Advantage Lab** at the top left, or pull down on the first card.
2. Tap the sliders button at the top right (**Feed settings**). Under **Sportsbooks**, turn on exactly
   two books, for example **DraftKings** and **FanDuel**. Tap **Save**.
   - You should see: the feed reloads. Every card now shows a price at one of those two books
     ("Knicks win, at FanDuel, +120").
3. Scroll down through five cards (scroll, swipe up, or press ↓). On each card, read the big number,
   **Estimated edge**: the expected profit or loss per $100 at the best of your books. Under it, three cells: the sportsbooks' fair
   chance, what a $100 bet wins, and when the odds were checked. (On a Forecaster pick the big number still uses
   the sportsbooks' chance, and the line under the cells gives the Forecaster's own.) Then a headline and bars show
   how this exact bet would have done lately, measured against the card's own line: for a player prop,
   the player's last 10 games with the line drawn across ("Barlow has had 6+ rebounds in 4 straight games"), plus
   the season average, the last 5 and the season's hit count. For a spread or moneyline, the team's
   margins. For a total, each team's game totals above or below the line. The chart grows or shrinks to
   the room the screen has (a row of squares on small phones). Tap **Feed** or **Sportsbooks** again to
   go back to the first card.
   - "Edge found" cards are the agents' picks. "Above your minimum" cards are best prices worth more
     than your minimum edge ($1 per $100 unless you change it). "Best price" cards cover every other
     upcoming game and player prop and usually show a small negative value, which is the books' cut.
     That is the honest normal case. Bets that are nearly the same (one team at two lines, say) fold into one
     card, and its back lists the others.
4. Save two cards: swipe a card to the right, or tap **Save** (or press →). Pass one card: swipe left,
   tap **Pass**, or press ←. Tap **Undo** in the message at the bottom to take back the last swipe.
5. Tap a card (or **More**) to flip it. The back shows everything about that one bet: first the price
   against the fair chance, then **Past games**: a chart and the game log against this card's line, with
   **Last 10**, **Last 20** and **Season** buttons (and a button per team for totals), then the season
   summary. Then what the agents think (the agent's pick if there is one, the Forecaster's view, short
   pros and cons, and the facts behind them), both teams' form, the latest injury news the Forecaster
   found, the price at each of your books, and how the line moved. Player prop cards also show every
   sportsbook's line for that player on one chart, with the props model's curve. Tap **Back** to
   flip it again (or tap anywhere on the back). Tap **How we got this** under a trend to see its SQL and
   the result row. A small **?** next to a betting term (moneyline, spread, American odds, the books' cut,
   and more) explains it in plain words.
6. Optional: tap **Mock bet**, pick an amount, and tap **Place mock bet**. The card leaves the feed and
   appears in **My bets** under **Open**, and under **Settled** after the game.
7. Open the **My bets** tab. It opens on **Saved**.
   - You should see: your two saved cards, each with a countdown to the start, the price you saved,
     and "Best at your books now" with today's price and value. If the price moved, a note says so.
     After the game, the card shows the final score and what $100 would have made or lost.
   - Tap a saved card (or **Details**) to open the back of the card as a popup, with the same details
     as in the feed and a **Mock bet** button.
   - Each list has **Clear all**, after a confirm, and each item under **Saved** and **Open** has a small
     **×** in its top right corner to remove just that one. A removed save still counts on the Scoreboard.
     A removed mock bet leaves your record too, so the record on **Settled** always matches the bets listed
     there. An open mock bet whose game hasn't started is cancelled (after a confirm).
   - Switch to another tab and back: each tab comes back where you left it, without reloading.

Close the tab and open the app again: your books, saves and swipes are still there (they're stored per
signed-in account). To see passed cards again, open **Feed settings** and tap **Bring back passed cards**
(it works any time, not only when the feed is empty).
The passes stay on record for the Scoreboard's "your saves vs your passes".

Optional: in the feed, tap **PrizePicks** in the switch at the top (the Feed tab then reopens on it). A menu at the
top jumps to each section: **Best pairs**, **Goblins and demons**, **All lines** and **How it works**. The 8 best
2-pick pairs from different games are cards: swipe sideways through them, and tap **Show 8 more pairs** for more
(**Show fewer** folds them again). With a sport chosen, the pairs are that sport's own. When a sport has only
one game (a Thursday night NFL slate), the pairs are players from opposite teams, marked as an estimate. Each pick shows the chance the sportsbooks
give it against the 57.7% each pick needs, and squares for the player's last 10 games against that line. Tap a pick
for its popup: its chance and where it comes from, bars for his last games against the line, and his other lines.
Tap **Save** on a card and it appears in **My bets** under **Saved**. Tap **+** on any line (or **Add to my lineup**
on a pair) to build a lineup of 2 to 6 picks. The slip at the bottom shows the chance all of them hit, PrizePicks'
standard payout for that many picks (3x for 2 up to 37.5x for 6) and what the lineup is worth. Each pick has an
**×** to take it out. Picks from one game are fine when the players are on different teams. Under **Goblins and
demons**, each goblin and demon (NBA and NFL) has its chance from the sportsbooks' alternate lines, 10 at a time
(**Show 10 more goblins**, **Show 10 more demons**), and each pair says
"Worth playing only if PrizePicks pays more than 1.44x". Put one in your lineup and type the payout the app shows.
PrizePicks sets those payouts in its app and no data feed has them, so the app never guesses one. Lines
arrive with the evening-before or morning prop pull and the pull 3 hours before each game. Before that the
view says when the next lines are due.

### 2. Check the agents' record on the Scoreboard

1. Open the **Scoreboard** tab.
   - You should see, from the top:
     - **If you'd bet $100 on every agent pick**: the average profit or loss on each $100 bet, the record,
       the total, a random side for comparison, and one plain sentence on whether it's more than luck.
     - **Agent by agent**: a chart with one row per agent (blue, under **Agents**) next to simple ways of
       betting the same games (gray, under **For comparison**): **Best price card side**, **Always the
       favorite**, **Random side**. The dot is the average profit or loss on a $100 bet and the bar is the
       95% range. **Show as a table** adds closing line value and how often each beat the closing price.
2. Tap a row, for example **Market agent**.
   - You should see a popup: what the agent is, how it picks, the research behind it, how it did in plain
     words, and its latest picks.
3. Below: **How your swipes did** (your saves vs your passes), and **Every pick, by game day**.
   Under **Go deeper**, each section opens with a tap:
     - **Can these grades be trusted?**: **Ledger check passed**, the number of entries and picks, and that
       every fingerprint (hash) matches. This re-checks the whole hash chain each time the page loads.
     - **Is the fair chance right?**: a calibration plot and Brier score.
     - **The retired props model**: on Dec 6 a flaw in the props model was fixed and the first model was
       retired. Its picks stay in the ledger (it can't be edited) but don't count in the agents' record.
       The section shows all of them, the ones the fixed model would also have made, the ones it drops,
       and the picks since the fix. The list of dropped picks shows each one's edge under both models.
     - **Forecaster vs the market**: the model's own forecasts, logged before each game, scored against
       the sportsbooks' view of the same games (Brier score, how far off the margin and total were).
       Until games finish it lists the latest forecasts and says no games are graded yet.
     - **Logic agent**: how many Kalshi price pairs were checked for contradictions, how many crossed
       before and after fees, and the closest one.
     - **PrizePicks agent**: logged entries and how they did, or, until there are any, how many PrizePicks
       picks were priced, the best one, and the 57.7% break-even. This section shows under **All** only.
4. Tap **NBA** or **NFL** at the top to filter. Tap any **?** for a plain explanation.

The sample is small (the forward test started Dec 4 and keeps running), so expect wide ranges that cross zero. The page
says so rather than claiming a result.

### 3. Ask a question about the record in plain English

1. Open the **Ask** tab. On a phone it's a full page. On a computer screen 1,100 px or wider it opens as a pane on
   the right, next to the tab you're on, so you can keep using the feed or the Scoreboard while you ask. Close it
   with **»** or Esc, and open it again with the **Ask** tab or the **Ask** handle on the right edge. Tap the example
   **Which agent has the best average closing line value so far?** (or type it and press **Ask**).
   - You should see, within about 5 to 30 seconds: the steps appear as they happen (loading the
     data, writing the query, the read-only check, rows returned, writing the answer). Then a short
     answer with "✓ Every number above was checked against the query result.", a table, and a bar
     chart when there are two or more agents to compare. Tap **How we got this** to see the exact SQL, the rows, the time and the tokens used.
   - If no picks have been graded yet, the answer says so plainly instead of making something up.
2. Ask **How have the Lakers done without Luka Dončić this season?**
   - You should see: the Lakers' record and average margin with him and without him, and how the games without
     him are known (Kalshi settled his markets "Confirmed DNP", or listed no market for him). On Dec 10 that was
     16–5 with him and 2–0 in the 2 games Kalshi confirmed he sat. Who played comes from Kalshi's settled player
     markets for NBA (players Kalshi lists props for) and nflverse snap counts for NFL.
3. Ask **How are my mock bets doing so far?** This reads only your own rows. Each question gets a fresh
   database that holds only the signed-in person's bets and swipes.
4. Ask **Who wins the Knicks game tonight?**
   - You should see: a polite refusal and no SQL. The agent describes the past and doesn't predict games.

## Concepts used, and where they live

| Group | Concept | Where to see it | File |
|---|---|---|---|
| Multi-agent | Parallel fan-out | The Price, Market, Logic and Forecaster agents run in parallel on each pull, and the Props agent on each prop pull. Each card shows which agent found it ("Outlier price", "Longshot bias", "Forecaster", "Player prop"). The collector logs each agent's candidates, and the trace shows the four side by side. | [advantagelab/scouts/\_\_init\_\_.py](advantagelab/scouts/__init__.py), [advantagelab/forecaster.py](advantagelab/forecaster.py), [advantagelab/scouts/props.py](advantagelab/scouts/props.py) |
| Multi-agent | Generator/critic | The Advocate writes pros, the Skeptic writes cons and critiques the pros, and the Editor writes the card. Shown on the back of a card (tap it to flip). | [advantagelab/cardbuilder.py](advantagelab/cardbuilder.py) |
| Text2SQL | Named entity matching | Kalshi spells players its own way ("Michael Porter Jr.") and the sportsbooks theirs. Code matches the two by normalized name (accents, punctuation and suffixes removed), then by a unique last name with the same first initial, and never guesses. Unmatched names are counted in each collector run ("players matched to Kalshi"). Teams are matched the same way from Kalshi's ticker codes. On the first real pull, 53 of 54 Kalshi players matched. The one miss had no sportsbook line. | [advantagelab/props.py](advantagelab/props.py), [advantagelab/kalshi_venue.py](advantagelab/kalshi_venue.py) |
| Tools and harnesses | Human-in-the-loop approval | Nothing is bet without the user: swipe to save or pass (with undo), and a mock bet needs a confirm step. If the price changed since the user saw it, they must confirm the new price. | [static/js/feed.js](static/js/feed.js), [static/js/mockbet.js](static/js/mockbet.js), [advantagelab/mockbets.py](advantagelab/mockbets.py) |
| Tools and harnesses | Guardrails | The Risk Manager's rules (rejections are logged with reasons). The Pick'em agent's own rules: each pick 55–75%, 3+ books, a fresh line, gradeable, different games, no player twice, and the entry worth +$4 per $100. No number on a card unless code verified it against the cited facts or a re-run query. For game totals, no pro that rests on a trend pointing the other way. Read-only SQL with no file or network access. Banned words ("lock", "guaranteed"). Paper bets only. | [advantagelab/risk.py](advantagelab/risk.py), [advantagelab/pickem.py](advantagelab/pickem.py), [advantagelab/cardbuilder.py](advantagelab/cardbuilder.py), [advantagelab/stats.py](advantagelab/stats.py) |
| Memory and context | Memory across sessions | Your books, filters, saves, swipes and mock bets are kept per signed-in account (Identity-Aware Proxy email → Firestore). | [advantagelab/users.py](advantagelab/users.py) |
| Text2SQL | Text2SQL with permissions on data access, and charts | The Ask tab (a side pane on wide screens). A fresh in-memory database per question holds the shared tables, including who played each game (`player_games`), plus only your own `my_mock_bets` and `my_swipes`. The SQL, the result and a chart are shown. | [advantagelab/ask.py](advantagelab/ask.py), [advantagelab/participation.py](advantagelab/participation.py), [static/js/ask.js](static/js/ask.js), [static/js/askpane.js](static/js/askpane.js) |
| Reasoning | Dynamic reasoning effort | Ask writes SQL at "low" reasoning, and a refused or failed query is retried once at "medium" (shown in the steps). Card writers run at "low", the Trend agent and the judge at "medium". The Forecaster runs its news search at "low" and its forecast at "high", the one step where reasoning is the product. Each span in the trace records its level. | [advantagelab/ask.py](advantagelab/ask.py), [advantagelab/cardbuilder.py](advantagelab/cardbuilder.py), [advantagelab/forecaster.py](advantagelab/forecaster.py) |
| Evaluation | Offline eval suite with a gold dataset, pass@k and pass^k | 32 gold questions with hand-written SQL, each run 3 times: pass@1, pass@3, pass^3. Exact gold tests for all the betting math. | [evals/ask_eval.py](evals/ask_eval.py), [evals/ask_gold.json](evals/ask_gold.json), [tests/test_oddsmath.py](tests/test_oddsmath.py) |
| Evaluation | Model-as-a-judge with a rubric and golden examples | Does each trend sentence say what its SQL computed? The judge is calibrated on 12 labeled examples first. | [evals/judge_trends.py](evals/judge_trends.py) |
| Evaluation | Online evals and a hill-climbing write-up | Every pick is graded live against baselines on the Scoreboard, and every forecast against the market. Eight before-and-after rounds are written up in evals/hillclimb.md. | [advantagelab/referee.py](advantagelab/referee.py), [advantagelab/scoreboard.py](advantagelab/scoreboard.py), [evals/hillclimb.md](evals/hillclimb.md) |
| Observability | Tracing with OpenTelemetry, exported to Cloud Trace | Each collector run is one trace: the edge-finding agents fan out side by side, then the Risk Manager, the referee, and each card's Trend agent, Advocate, Skeptic and Editor, with tokens and reasoning level on each model call. Each Ask question is one trace too, and the Ask tab shows its trace id under "How we got this". Open Trace Explorer in the Google Cloud console to see them. | [advantagelab/tracing.py](advantagelab/tracing.py) |

Structured output (every model call returns JSON checked against a schema) is used throughout but isn't
counted as a headline concept.

## Evals

The evals call real Gemini and read real data, so they need Google Cloud credentials. The offline tests
don't. How to run each eval and what it measures: [evals/README.md](evals/README.md). Latest results
(details in [evals/hillclimb.md](evals/hillclimb.md) and DESIGN.md section 3):

| Eval | Result |
|---|---|
| Ask, 32 gold questions × 3 runs (Dec 10) | pass@1 0.98, pass@3 1.00, pass^3 0.94. Of the 2 failed runs, one was a Gemini timeout and one a right answer in a shape the scorer doesn't accept. 0 of 86 written answers dropped by the number check. |
| Card faithfulness, 536 live cards (Dec 11) | 38 of about 3,100 points dropped before they were shown (34 had a number not in their facts). 0 problems when everything shown was re-checked. 354 trends verified, and all 354 matched when re-run. |
| Trend judge | Calibration 12 of 12. Current prompt: 10 of 11 trends faithful (was 11 of 14 before the fix). |
| Ladder calibration, 2,431 settled Kalshi lines in 44 games (Dec 11) | Our model's fair chance scored a Brier of 0.160, the same as Kalshi's own price (0.160). Buying every line the Market agent's price rule allows would have lost 3.0% per dollar. The Market agent's logged picks (one per ladder, after every Risk Manager rule) were 45–11 on the same date. |

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

```powershell
uv sync
Copy-Item .env.example .env     # then fill in ODDS_API_KEY and the other values
uv run pytest -q                 # 415 offline tests, no keys or network needed
uv run app.py                    # http://localhost:8080
```

## The collector

Records Kalshi prices (free, every run) and sportsbook odds from The Odds API. Sportsbook pulls happen
only in a few daily "pick windows" and just before games start, to stay inside the free plan's 500
credits a month. Each pull covers the rest of today and all of tomorrow (US Eastern). When neither has a game in
any sport, it reaches to the next day that does. If none of the games ahead has a price yet (say, late at night
after the last game started), one "fill" pull goes ahead at any hour, so the feed is never empty. One pull costs the same however many
games it returns. Player props cost 1 credit per game per prop type, so each game gets one prop pull
about 3 hours before it starts, an earlier one for the feed and the PrizePicks tab (around 6 pm ET the evening
before while 150+ credits are left, `PROPS_NEXT_DAY=off` to stop it, otherwise around 11 am ET that day. No
agent runs on it, and it's skipped if it would crowd out the 3-hour pull), and a pull just before the
start only if it got a prop pick, with
their own daily cap (`PROPS_DAILY_CAP`) and a reserve (`PROPS_RESERVE`) so they never use the credits
the game lines need. `PROPS=off` turns them off. PrizePicks' lines come in the same prop pull (it's one of
the 10 books), so the Pick'em agent costs no extra credits. `PICKEM=off` turns it off. The morning and 3-hour
pulls also ask for the alternate markets: NBA points, rebounds and assists (3 more credits per game per pull),
NFL rushing and receiving yards (2 more). They hold PrizePicks' goblins and demons and every book's alternate ladder, and are
saved apart (`altprops_*` files) so only the PrizePicks tab reads them. `PROPS_ALT=off` turns them off.

```powershell
uv run python -m advantagelab.collector --dry-run   # free calls only, shows what would be paid for
uv run python -m advantagelab.collector             # one real run
uv run python -m advantagelab.referee               # grade from saved scores (no paid calls)
uv run python -m advantagelab.scoreboard            # rebuild the Scoreboard baselines (no paid calls)
uv run python -m advantagelab.propsfix              # re-price the pre-fix props picks with the fixed model (no paid calls)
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
  Identity-Aware Proxy limits it to columbia.edu accounts. Environment variables: `SNAPSHOT_BUCKET`,
  and `TRACING=on` to send traces to Cloud Trace (off by default, and off in tests).
- **Collector:** Cloud Run Job `collector`, built from the same image. Its command is
  `launcher python -m advantagelab.collector`. Keys come from Secret Manager (`ODDS_API_KEY`,
  `BALLDONTLIE_API_KEY`). After new prices it also refreshes the results data (once a day) and has the
  card builder write cards with Gemini on Vertex AI (`CARD_BUILDER=off` turns that off). The Forecaster
  runs in the pick windows, once per game (`FORECASTER=off` turns it off). Once an hour it adds new
  player game logs for the cards' "Past games" (`PLAYER_LOGS=off` turns that off). `TRACING=on` here too.
- **Schedule:** Cloud Scheduler job `collector-every-5-min`, which starts the collector job every
  5 minutes.
- **Shared state:** snapshots and the collector's state file live in the Cloud Storage bucket, so every
  run sees what earlier runs did.
- **Settings during grading (from Dec 13):** the web app keeps one instance running (`min-instances` 1),
  so no grader waits for a cold start. The collector job spreads a fresh 500-credit key over about a week:
  game-line pick pulls at 11 am and 6 pm ET (`PICK_WINDOWS_ET=11,18`), games starting within 45 minutes of
  each other share one closing pull (`CLUSTER_MINUTES=45`), at most 35 credits a day on game-line pick pulls
  and 35 on props (`ODDS_DAILY_CAP`, `PROPS_DAILY_CAP`), and no evening props pull for the next day
  (`PROPS_NEXT_DAY=off`). On busy nights fewer games get player props, and the ones that do get them about
  3 hours before the start.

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
advantagelab/timeutil.py    UTC and US Eastern time helpers
advantagelab/scouts/        the edge-finding agents ("scouts" in the code), run in parallel (price.py: outlier prices across books,
                            market.py: Kalshi ladder lines no sportsbook prices, favorite side only,
                            logic.py: linked Kalshi markets that contradict each other after fees,
                            props.py: Kalshi player-prop ladders against the sportsbooks' prop lines,
                            the Forecaster's candidates come from forecaster.py)
advantagelab/props.py       the player-prop model (a curve per player fitted to the books' lines) and name matching
advantagelab/pickem.py      the Pick'em agent: PrizePicks picks priced from the books, best 2-pick entries, grading
                            by PrizePicks' rules from Kalshi's settled final stats, the Scoreboard section
advantagelab/forecaster.py  the Forecaster: its own forecast per game from team stats and a news search,
                            without the odds, checked by code, logged before the game, graded vs the market
advantagelab/tracing.py     OpenTelemetry spans (off unless TRACING=on), exported to Cloud Trace
advantagelab/logicwatch.py  the Logic agent's 30-minute sweep of props and more sports, and its tally
advantagelab/ladder.py      the model that prices lines no sportsbook offers, from the books' main line
advantagelab/candidates.py  the candidate format every edge-finding agent returns (schema-checked)
advantagelab/risk.py        Risk Manager: the rules a candidate must pass to become a pick
advantagelab/ledger.py      append-only, hash-chained ledger of picks and grades (Firestore)
advantagelab/pipeline.py    pull → agents → Risk Manager → ledger, run by the collector
advantagelab/referee.py     grades picks after the game: result, closing line value, profit
advantagelab/kalshi_venue.py  Kalshi contracts matched to the same games, priced with the fee included
advantagelab/quotes.py      the newest recorded price for any bet at any venue (no paid calls)
advantagelab/mockbets.py    users' mock bets: place (with an "odds changed" check), cancel, grade
advantagelab/scoreboard.py  Scoreboard: agent grades, baselines on the same games, calibration, your record
advantagelab/propsfix.py    props picks before and after the Dec 6 model fix, earlier picks re-priced by the fixed model
advantagelab/cardbuilder.py card builder: fact sheet, Trend agent (SQL), Advocate, Skeptic, Editor, number checks
advantagelab/stats.py       results data for trends: the team_games table, read-only SQL (DuckDB), daily refresh
advantagelab/llm.py         Gemini calls on Vertex AI: JSON with a schema, retries, a cap on parallel calls
advantagelab/feed.py        feed cards ("Edge found" picks re-priced at your books, "Above your minimum" and
                            "Best price" cards, incl. player props), saved cards' live status
advantagelab/snapshot.py    "Past games" on a card: each team's or player's recent games measured against the card's line (code only)
advantagelab/playerlogs.py  player game logs for that: NBA from Kalshi's settled player stats, NFL from nflverse,
                            topped up hourly by the collector
advantagelab/cardinfo.py    the back of a card: team form, every line for a player, the Forecaster's view (code only)
advantagelab/pickemboard.py the feed's PrizePicks view: every line priced from the books, best 2-pick pairs, next lines due
advantagelab/pickalt.py     PrizePicks goblins and demons: fair chances from the books' alternate ladders, the
                            payout a pair needs to break even
advantagelab/users.py       per-user settings (books, sports, bet types, minimum edge), swipes, saved cards,
                            bringing back passed cards (Firestore)
advantagelab/ask.py         Ask tab: per-user read-only database, SQL writer, answer writer, number and chart checks
advantagelab/participation.py  who played each game (Ask's player_games): Kalshi DNPs, NFL snap counts
static/                the web page: plain HTML, CSS and JavaScript modules, no build step
static/js/home.js      the home page (pull down on the first card or tap the name to get there)
static/js/feed.js      the swipe feed (scroll-snap reel, drag to save or pass, keys, undo, flip a card)
static/js/feedswitch.js the switch between the feed's sportsbook cards and its PrizePicks view
static/js/pickem.js    the feed's PrizePicks view (section menu, pair cards, goblins and demons, line popups, a 2-6 pick lineup, mock entries)
static/js/bets.js      My bets: Saved, Open and Settled lists, card details popup, remove one bet or clear a list
static/js/ask.js       the Ask tab (streamed steps, answer, chart, "How we got this")
static/js/askpane.js   Ask as a side pane on wide screens
evals/                 evals that use real Gemini and real data, their gold sets and saved results
scripts/               collector loop for a laptop, collector job update
tests/                 offline tests (recorded API responses, no network)
tests/test_browser.py  phone-size browser tests with Playwright (uses an installed Edge or Chrome, skipped if none)
```
