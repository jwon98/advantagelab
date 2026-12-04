# Advantage Lab: design doc

Version 1, Dec 4, 2026. Written before the build and updated as the design changes. Anything marked
"to be measured" doesn't have a number yet.

Advantage Lab is a team of agents that looks for sports bets where one price looks wrong compared with
the rest of the market. It covers sportsbooks and Kalshi. It shows each candidate as a card in a swipe
feed and grades every pick it makes. A referee that is plain code, not an LLM, does the grading against
prices recorded before the game started. **Paper trading only.** The app never places bets and never
links to a betting or deposit page.

---

## 1. User story

> As a sports bettor who wants to know whether a bet really has an edge, I want an agent team to find
> bets where the price looks wrong, explain each one with real numbers, and honestly grade how its past
> picks did, so that I only risk money on edges that hold up, and I can see when they don't.

Many "AI picks" services claim high win rates and can't show a verifiable record. The point of Advantage Lab
is the record. Every pick is logged with a timestamp before the game starts, in a hash-chained ledger
that shows tampering. Each pick is then graded with the standard measures: closing line value, return
on investment, and calibration. They are compared with simple baselines.

---

## 2. Design

### What the research says, and what we built on it
Strategies are ranked by strength of evidence. Advantage Lab leans on the structural ones.

1. **Bet the outlier price, not an opinion.** Average the odds across many books to get a consensus
   probability with the bookmaker margin removed. Bet only where one book's price beats that consensus
   by a margin. Kaunitz, Zhong & Kreiner's 10-year backtest returned +3.5% over 56,435 bets, and real
   money returned +8.5% over 265 bets. Then the books limited the authors' accounts.
   https://arxiv.org/pdf/1710.02824 → **Price Scout**.
2. **Longshot bias on Kalshi.** Contracts priced at 10¢ or less lost over 60% of the money put in.
   Contracts above 70¢ earned small positive returns after fees. Makers (people posting limit orders)
   did much better than takers. The bias looks weaker in 2025 data.
   Bürgi, Deng & Whelan, https://www.ucd.ie/economics/t4media/WP2025_19.pdf → **Market Scout** (Kalshi's
   ladder lines, favorite side only, see below).
3. **Logical arbitrage between linked markets.** For example, "wins the game" priced below "wins by
   6.5+". https://arxiv.org/abs/2508.03474 → **Logic Scout**.
4. **Out-forecasting the market is the weakest route.** On Prophet Arena, frontier LLMs about tie the
   market on Brier score, and they lose close to resolution. https://arxiv.org/html/2510.17638v2 →
   **Forecaster** (stretch goal, may be cut).
5. **How to measure.** Closing line value (CLV) is the standard signal, but positive-CLV groups of bets
   can still lose money. So we report CLV, ROI with a confidence interval, and Brier score against the
   market, and compare against random betting. https://www.karlwhelan.com/?p=2595

Practitioner claims that player props and early lines are "softer" are not well supported. Advantage Lab
treats them as unverified.

### Pipeline
```
 Collector (scheduled) ── READ: The Odds API (sportsbooks), Kalshi public market data
        │                  WRITE: raw + normalized snapshots → Cloud Storage
        ▼
 Scouts, in parallel (fan-out) ── each returns candidate edges as schema-checked JSON
   Price Scout   (code)  no-vig consensus across books, outlier-price rule. Each book is compared
                         with the average of the OTHER books (leave-one-out), on the same line only.
                         Kalshi is one more venue, with its exact fee taken out (next step).
   Market Scout  (code)  Kalshi ladder rungs no sportsbook prices, priced with a model of the books'
                         main line, favorite side (50¢+) only. One pick per ladder.
   Logic Scout   (code)  linked Kalshi markets that contradict each other by more than the fees
                         (a line vs a harder line, "wins" vs "wins by more", the two teams). Also
                         swept every 30 min over 27 series: player props, NHL, college (free data).
   Forecaster    (LLM)   stretch goal only
        ▼
 Risk Manager (code) ── keeps positive expected value after fees and vig, stale-price and
        │               min-book checks, capped fractional Kelly stake. Logs every rejection and why.
        │               Rules (defaults in config.py): US-regulated book only, edge between +$2 and
        │               +$12 per $100, at least 4 other books, price under 30 min old, 30+ min before
        │               the start, fair chance at least 10%, best price only, one line per Kalshi
        │               ladder, at least 100 Kalshi contracts on offer. Stake: quarter Kelly,
        │               at most 2% of a $1,000 paper bankroll.
        ▼
 Referee (code) ── WRITE: append-only, hash-chained ledger in Firestore. Every candidate that passes
        │          the Risk Manager is an agent pick, logged once when it's generated, at the best price
        │          across all tracked venues. After the game: result, CLV, ROI, Brier.
        │          Results come from The Odds API /scores (2 credits per sport per check, only once a
        │          priced game should be over). The closing line is our last snapshot before the
        │          earlier of the scheduled and the reported start. If the pick's line is gone at close,
        │          CLV is left empty and the grade says the line moved. It is never estimated.
        │          Grades are appended to the same chain. A grading fix re-grades with new entries.
        ▼
 Card builder (LLM team, run by the collector after new prices, within a time budget)
        │   Fact sheet (code)   F1..F12: the bet, best price, fair chance, chance of losing, break-even,
        │                       EV, prices by book, Pinnacle, price movement, the other side, the pick
        │   Trend agent         writes SQL + a sentence with {blanks}. Code fills the blanks (T1..T3).
        │   Advocate → Skeptic  pros, then cons plus critiques of the pros. Each point cites fact ids.
        │   Editor              summary, trims both lists. Falls back to the checked points if it fails.
        │   Checks (code)       every number must be in the cited facts, banned words refused
        ▼
 Web app (FastAPI on Cloud Run, behind IAP)
   Feed        swipe right to save, left to pass. Filtered by the user's chosen sportsbooks.
               Two card types: "Edge found" (agent picks, first) and "Best price" (every upcoming
               game and market at the user's books, with its honest expected value, usually a small
               loss: the books' cut). Every card can be mock-bet, so the feed is never empty.
   Saved       live status of saved cards, with a "Mock bet" button there too
   My bets     the user's mock bets: open ones with live status, settled ones with result and profit
   Scoreboard  the referee's grades by scout and sport, next to baselines on the same games, a
               calibration check of the fair chance, the user's saves vs passes and mock bets, and a
               live check of the ledger's hash chain
   Ask         plain-English questions about the ledger, answered with read-only SQL (stretch)
   How it works
   READ/WRITE: Firestore (user settings, saves, swipes, mock bets). READ: snapshots, ledger, cards.
```

**Who decides what.** Every number is computed by plain code: probabilities, edge, stake, fees and
grades. The LLMs only write words around numbers that code already checked. This is deliberate. The
research says the edges are structural, not "the AI knows who wins".

**Why the Logic Scout is code, not an LLM.** The LLM part of the linked-markets paper is spotting which
markets are linked. Kalshi's game, spread and total markets for one game are already linked by their
ticker (for example `KXNBAGAME-26DEC03WASMIA` and `KXNBASPREAD-26DEC03WASMIA`). So for game markets the
check is a rule, and an LLM would add cost and errors without adding value. Matching the same game across
venues uses team-code tables and start times.

**Logic Scout: what it checks, and what it found.** Three checks, each with Kalshi's taker fee on both
contracts (`advantagelab/scouts/logic.py`):
- Ladder: "over 5.5" can't cost more than "over 3.5" on the same game, team or player. Buy YES on the
  easier line and NO on the harder one. It pays $1, or $2 if the result lands between the lines.
- Wins vs wins by more: "T wins" can't cost less than "T wins by over x". YES on the first, NO on the
  second.
- The two teams: in sports with no ties (NBA, NHL, college basketball), YES + YES and NO + NO must each
  cost about $1.

It runs inside the scout fan-out on every sportsbook pull. The collector also sweeps 27 Kalshi series
every 30 minutes (`advantagelab/logicwatch.py`): NBA and NFL games, spreads, totals and player props
(points, rebounds, assists, threes, yards, receptions, touchdowns), plus NHL, college football and
college basketball. Kalshi's data is free, so the sweep costs no credits. A contradiction that survives
the fees is written to the ledger (kind `arb`) before the markets close, with its locked-in paper
profit. The Scoreboard shows the running tally, the closest near-miss, and anything logged.

Result of the first real sweep (Dec 4, 2026, 8.9 s): 9,916 open markets in 1,341 ladders, 46,131
linked pairs checked (43,563 ladder, 2,090 wins vs wins by more, 478 team pairs). Four team pairs
crossed before fees. None paid after fees. The closest was 0.42¢ short of a free dollar. Kalshi's
sports prices are consistent to within the fee, so the paper's $40M on Polymarket doesn't carry over
here, at least not at this moment. The scout stays on as a monitor, and its result is reported as is.

**Market Scout: Kalshi's ladders.** The first plan was a maker strategy: post a limit order at the bid
+ 1¢ and pay the lower maker fee. On real data (Dec 4) that didn't work. Only 16 of 372 Kalshi contracts
had a sportsbook price for the same line, liquid markets had a 1¢ spread (so bid + 1¢ = the ask), and the
best maker trade was worth +$0.82 per $100, under the minimum edge. The other 356 contracts are Kalshi's
ladder: "wins by over 1.5", "over 3.5", ... "over 25.5", and the same for totals. No sportsbook prices those.

So the Market Scout prices every rung with a model (`advantagelab/ladder.py`): the final margin (or total)
is normally distributed around a center fitted to the sportsbook consensus at the main line. At the main
line the model returns the consensus exactly. The width is how far results land from the closing line:
for the NFL, measured on 1,873 nflverse games since 2020 (12.6 points for the margin, 13.1 for the total).
For the NBA we have no historical closing lines yet, so it uses typical published values (12 and 18),
and the app says so on every card that uses it.

The longshot result decides which side to buy. The scout only buys contracts at 50¢ or more, the side
opposite the longshot, where the paper found the positive returns. In a dry run on the Dec 4 NBA slate,
the model put the cheapest rungs (4–7¢) at a 1–2% fair chance, so buying them would lose about 70% on
average, as the paper says. The far tails are also where the model is weakest, so `max_edge` (12%) refuses
"huge" model edges. Rungs of one ladder move together, so the Risk Manager keeps one rung per game and bet
type (`one_per_ladder`). The same dry run found 42 candidates and 1 pick (76ers +4.5 at Kalshi, −183,
+$5.38 per $100). The referee grades CLV for these picks with the same model on the books' closing line.

**Mock bets (human in the loop).** A user can mock-bet the bet on any feed card to see how it would
turn out, without real money. "Mock bet" opens an amount picker (any stake, no bankroll), shows what
it would pay, the chance it loses, and the expected profit, and asks the user to confirm. The price is
the latest recorded price for that bet at the user's chosen book, at the moment of confirming, and is
labeled with how old it is. Mock bets are refused once the game starts and can be cancelled until then.
The referee grades them with the same code as the agent picks. They live in Firestore per user, apart
from the agents' ledger. Swiping stays save (right) and pass (left), so a swipe never places a bet.

**Agent picks vs user picks.** The ledger records every candidate that passes the Risk Manager, whether
or not anyone sees it. Users only change a separate table of saves, passes and mock bets. This avoids
selection bias: the scoreboard can't look better because only the winners got shown. It also allows
"your saves vs your passes" as a comparison.

**The Scoreboard (online eval).** It answers "did the agents do better than simple ways of betting the
same games?", and it has data from the first finished game, even if the agents make no picks.
- Agents: every ledger pick with its latest grade, by scout and sport. Return per $100 with a 95% range
  (normal approximation, said so in the app), closing line value, the share that beat the close, and a
  Brier check: was the consensus fair chance a better forecast than the picked book's own price? That
  is the outlier-price idea tested directly.
- Baselines, from every finished game we recorded: the main line at the last scheduled price check
  before the start, the best price at the US sportsbooks we track, and the consensus fair chance.
  "Random side" averages both sides (a coin flip). "Always the favorite" takes the moneyline side with
  the higher fair chance. "Best price card side" takes the side with the better expected value, which is
  what the feed's Best price cards show.
- Calibration: the fair chance in bins against how often those bets won, and the Brier score (each
  game and bet type counted once). Every card's expected value rests on this number, so it is checked
  in the open.
- You: saves vs passes graded at the card's price as flat $100 bets, and mock-bet results.
- Ledger check: the app recomputes every hash on each load and says so, or says where the chain broke.
- Closing line value needs a price recorded after the pick and before the start. If the pick's own pull
  is the last one, CLV is left empty. It would otherwise just repeat our own estimate.
- Logic scout: the latest sweep (markets, linked pairs, crossings before and after fees), the running
  tally, the closest near-miss, and any contradiction in the ledger.
- The baselines read every odds file and final score, so the collector job rebuilds them after new final
  scores (`derived/benchmark.json`, about 4 s), and the app only reads the result.

**Data and environment.**
| Source | Access | Used for |
|---|---|---|
| The Odds API v4 (free plan, 500 credits/month) | READ, API key in Secret Manager | Sportsbook odds: moneyline, spread, total. 10 books including Pinnacle. |
| Kalshi public market data | READ, no login | Prices, closing prices, settlement (results). The Logic Scout's sweep of 27 series every 30 min. |
| nflverse `games.csv` (public GitHub file) | READ, once a day | NFL results with closing spread and total lines, for trends |
| balldontlie API (free key) | READ, once a day, 5 requests a minute | NBA results for trends. stats.nba.com and nba.com block scripted requests (403), even from a laptop. |
| Cloud Storage | WRITE (collector), READ (app) | Snapshots, raw and normalized |
| Firestore | READ/WRITE | Ledger, cards, user settings, saves, swipes, mock bets |
| Gemini on Vertex AI | READ | Card writing (Trend, Advocate, Skeptic, Editor), Ask tab |

### Card builder: how the words stay honest

The agents write words, never numbers. A language model is good at choosing what's worth saying and at
arguing both sides. It's bad at copying numbers exactly. So the numbers always come from code, and every
number a model writes is checked.

1. **Fact sheet (code).** For each card, code writes numbered facts from the recorded prices: F1 the bet,
   F2 the best price, F3 the fair chance, F4 the chance it loses, F5 the break-even chance, F6 the expected
   value, F7 prices by book, F8 Pinnacle, F9 how the price moved, F10 the other side, F11 the agent's pick,
   F12 "edge gone". The model sees only these facts.
2. **Trend agent (Text2SQL, thinking "medium").** It sees the game and the schema of one table,
   `team_games` (one row per team per finished game, with the result against the spread and the total
   for NFL). It writes 3 to 5 candidates. Each is one SQL query and one sentence with `{column}` blanks
   and no digits. Code then:
   - refuses anything but a single `SELECT` (keyword check), on a DuckDB connection with file and
     network access turned off (`enable_external_access = false`), with a 5-second timeout
   - runs it, requires exactly one row, a column `n` of at least 6 games and `0 ≤ hits ≤ n`
   - fills the blanks from that row, then runs the query again and requires the same answer
   - refuses sentences with predictive words ("will", "likely", "due") or banned words ("lock")
   The kept trends are ranked by how far the rate is from 50%, scaled by √n, and the card gets the most
   notable one for its bet type. Trends are built once per game and reused until the results data changes.
3. **Advocate → Skeptic → Editor (generator/critic, thinking "low").** The Advocate writes 2 to 3 points
   for the bet. The Skeptic sees them and writes points against it, plus a critique of each Advocate point.
   The Editor writes a one-line summary and trims both lists. Every point must list the fact ids it uses.
4. **Checks (code), on every point and the summary.** Each number in the text (after removing team names,
   so "49ers" isn't a number) must appear in the cited facts, to the precision written ("45%" matches
   45.2, "45.6%" doesn't). Points that cite unknown facts, use banned wording or run too long are dropped,
   and the reason is stored with the card. If the Editor's output fails, the card uses the checked
   Advocate and Skeptic points instead.

**When cards are written.** The collector job writes cards after a sportsbook pull or a results refresh,
within a time budget (120 s, at most 40 cards, 4 at a time), agent picks first and then by start time.
Leftovers wait for the next run. A card is rewritten only when it has no words yet, the results data
changed, or its facts changed after a newer sportsbook pull. Kalshi prices change every 5 minutes, so
a Kalshi-only change waits for the next sportsbook pull, and games starting within 15 minutes keep their
words.

**What the feed shows.** Words are written once per bet for all US books. A user with fewer books can see a
different best price for the same bet, so the feed shows the agents' pros and cons only when the card's
book and price match what the agents saw. Otherwise it shows only the game's trend, which doesn't depend on
the price, and Details says why. "How we got this" shows the trend's SQL and the row it returned.

**The credit budget.** The free Odds API plan has 500 credits a month. One pull of 3 markets from up to
10 books costs 3 credits per sport, and costs nothing if no games are returned. So the collector:
- pulls Kalshi every 5 minutes (free)
- pulls sportsbooks a few times a day in "pick windows", plus one closing pull just before each group
  of games starts
- has a budget guard that stops paid pulls below a reserve and above a daily cap

Expected use for Dec 4–10 is about 170 credits. The cost: sportsbook prices on a card can be a few
hours old, and the card says so.

**Scheduling on Cloud Run.** CPU is only allocated while a request is open, so the collector runs as a
Cloud Run Job triggered by Cloud Scheduler. For the first day it runs as a loop on a laptop so data
starts accruing right away. The web app only reads precomputed cards and snapshots, so the feed opens
fast.

---

## 3. Evaluation

| What | How | Kind |
|---|---|---|
| Odds math | Hand-computed gold cases: odds conversion, no-vig probability, EV, Kelly, Kalshi fee, CLV, Brier. Exact checks. | Offline, gold, deterministic |
| Collector | Recorded API responses → normalized rows. The scheduler logic tested with a fake clock, including the credit guard. | Offline, deterministic |
| Card faithfulness | Every number in every point is checked against the cited facts when the card is written. Failing points are dropped and logged with the reason, so the drop rate per agent is measurable on every live card. The checks themselves are tested offline with a scripted fake model that makes each kind of mistake (an invented number, a banned word, an unknown fact, a trend with a literal number, SQL that reads a file, a sample that's too small). | Every live card + offline |
| Trend faithfulness | Code can check that the numbers come from the query, but not that the sentence describes the query (for example "home games" without a home filter). Planned: an LLM judge with a rubric on a sample of trends. | Model as judge |
| Pros and cons quality | LLM judge with a written rubric on a sample of cards, plus a golden example. | Model as judge |
| Consistency | Same inputs run k times: does the card keep the same claims? Report pass^k. | pass^k |
| Logic Scout | Hand-built ladders, wins-vs-spread and team pairs with exact fee math: a consistent ladder, a 1¢ crossing the fees eat, a real arbitrage (cost $0.9315, profit $0.0685), player ladders kept apart, no team-pair check where ties happen. Linked markets come from Kalshi's tickers, so linking needs no labels. | Offline, gold, deterministic |
| Logic Scout, live | Every sweep's tally (markets, pairs, crossings before and after fees, closest gap) on the Scoreboard. | Online |
| Event matching across venues | Kalshi tickers matched to Odds API games by ET date and team pair, checked on real snapshots. | Offline, real data |
| Live forward test, Dec 4–9 | Every agent pick is graded after the game: result, CLV, ROI with a 95% CI, Brier of the fair chance vs the picked price. Baselines on the same games: random side, always the favorite, best price card side. Calibration of the fair chance. All shown on the Scoreboard. | Online eval |
| Ladder model calibration | Every settled Kalshi ladder rung (we record settlements) gives an outcome for a model fair chance. Brier score and calibration of the model vs Kalshi's own prices, and the NBA width fitted on our games instead of assumed. | Offline, historical |

**What to expect, honestly.** Six days is far too few bets to prove a profit. CLV and calibration are
the early signals, and ROI will have a wide confidence interval. Either result is fine if it's measured
and reported.

Hill-climbing: one round, written up here (for example, tightening the outlier margin or the Skeptic
prompt, then re-running the evals). *To be done Dec 8.*

Results: *to be measured.*

---

## 4. Token cost

Code does all the scouting, risk and grading, so those steps cost no tokens. Tokens are spent only on
cards and on the Ask tab.

Measured on Dec 4 with `gemini-3.8-flash` on Vertex AI, on 4 real NBA cards and 2 real NFL games (a small
smoke test, run on a laptop):

| Step | Runs | Input tokens | Output tokens | Thinking tokens | Seconds |
|---|---|---|---|---|---|
| Advocate (thinking low) | per card | ~620 | ~125 | 0 | ~6 |
| Skeptic (thinking low) | per card | ~860 | ~290 | 0 | ~3 |
| Editor (thinking low) | per card | ~1,080 | ~300 | 0 | ~3 |
| **Per card** | | **~2,560** | **~715** | **0** | **~13** |
| Trend agent (thinking medium) | per game, reused by its cards | ~920 | ~500 | ~2,000 | ~17–23 |

Every card stores its own token counts (`usage`), and each collector run logs the batch total, so the
real daily cost can be read from the logs. A day's volume is about one write per card per sportsbook pull
(3 pick windows, plus closing pulls for cards whose facts changed). *Dollar cost per card and per day: to
be filled in with the current Vertex AI price for the model.*

---

## 5. Metrics (if scaled to many users)

- **Is the agent any good?** CLV and ROI with confidence intervals by scout, sport and bet type, over
  time. Brier score against the market. Share of picks that beat the closing line.
- **Honesty.** Share of cards with zero unsupported numbers. Share of cards shown after the edge was
  already gone. Ledger hash-chain check passing.
- **Users.** Save rate, mock-bet rate, and how users' saved picks and mock bets do vs their passes. Return visits.
  Time to first card.
- **Safety.** How often users hit the stake caps. Requests for the helpline link. Any sign of chasing
  losses, like stakes rising after losses.
- **Cost and reliability.** Tokens and dollars per card, odds-data credits per day, collector run
  failures, missing closing snapshots, and feed load time.

---

## 6. Risks

What I was least sure would work, and how it turned out (outcomes filled in as the build goes):

| Risk | Plan | Outcome |
|---|---|---|
| Does any edge survive fees and vig in a 6-day window? | Measure, don't assume. Report CLV first. | *To be measured* |
| The free plan's 500 credits | Pick windows + closing pulls + budget guard | *To be measured* |
| Matching the same game across venues | Team-code tables + start time, tested on labeled pairs | *To be measured* |
| Stale Pinnacle prices creating fake edges | Skip quotes older than a cutoff. Require 2+ books on the consensus. | *To be measured* |
| Tiny sample sizes | Lead with CLV and calibration, show wide intervals | *To be measured* |
| LLM leakage in backtests | Only code-based strategies are backtested. The Forecaster is a stretch goal and would be tested on new games only. | — |
| Swipe feel on phones | Playwright tests at phone width, reduced-motion support | *To be measured* |
| Cloud Run only runs CPU during a request | Collector as a Cloud Run Job on Cloud Scheduler | *To be measured* |
| Can a language model write card text without inventing numbers? | It never writes numbers on its own. It cites facts, and code checks every number against them, or fills blanks from re-run SQL. | Working. In the first real-model test (4 cards, 2 NFL games) no point was dropped, and all 8 trend candidates passed. The checks are proven on deliberate mistakes in offline tests. Larger sample on Dec 8. |
| A trend sentence that misdescribes its SQL | Code can't see this. Planned judge eval on a sample. | *To be measured* |
| NBA results data from a cloud server | stats.nba.com was the plan | stats.nba.com, nba.com and the NBA CDN return 403 even from a laptop. Switched to the balldontlie API (free key, 5 requests a minute, incremental daily refresh). |
| The ladder model's tails | Normal tails may be wrong far from the main line. Buy only the 50¢+ side, cap edges at 12%, check calibration on settled rungs. NBA width assumed until measured. | *To be measured* |
| Rewriting cards every 5 minutes as Kalshi prices move | Rewrite only after a newer sportsbook pull. The feed hides words written for another price. | Built and tested offline |
| Does logical arbitrage exist on Kalshi sports? | Check every linked pair after fees, on every pull and every 30 min | Not so far. The first sweep checked 46,131 pairs: 4 crossed before fees, 0 after. Closest: 0.42¢ short per $1. The scout is a monitor, not a source of picks. |
| Kalshi fee details | Taker 0.07 × C × P × (1−P). Maker rate looks like 0.25× taker for sports (`quadratic_with_maker_fees`). Rounding to be confirmed against Kalshi's fee schedule. | *To be confirmed* |

**Legal and safety context.** Kalshi's sports contracts are being fought in court in New York. Advantage Lab is
paper only, so it doesn't place or route any bets. Every card shows the chance of losing and the expected
loss. There's a 21+ notice and a problem-gambling helpline link, and no betting, deposit or affiliate
links.
