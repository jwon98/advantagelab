# Advantage Lab: design doc

Version 2, Dec 5, 2026 (version 1: Dec 4). Written before the build and updated as the design changes. Results and
outcomes are as of Dec 5.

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
   **Forecaster** (built Dec 5 as a measured experiment).
5. **How to measure.** Closing line value (CLV) is the standard signal, but positive-CLV groups of bets
   can still lose money. So we report CLV, ROI with a confidence interval, and Brier score against the
   market, and compare against random betting. https://www.karlwhelan.com/?p=2595

Practitioner claims that player props and early lines are "softer" are not well supported. Advantage Lab
treats them as unverified, and the Props Scout (added Dec 5) is there to test the props claim rather than
assume it.

One more structural price comes from pick'em apps like PrizePicks. They pay a fixed multiple whatever the
player and the line (a 2-pick entry pays 3x), so there is no price to read, only a line. If that line lags
the sportsbooks' lines for the same player, one side is worth more than the fixed payout assumes. That's
strategy 1 again (compare one venue with the consensus), with a payout table in place of odds → **Pick'em
Scout** (added Dec 5).

### Pipeline
```
 Collector (scheduled) ── READ: The Odds API (sportsbooks), Kalshi public market data
        │                  WRITE: raw + normalized snapshots → Cloud Storage
        ▼
 Scouts, in parallel (fan-out) ── each returns candidate edges as schema-checked JSON
   Price Scout   (code)  no-vig consensus across books, outlier-price rule. Each book is compared
                         with the average of the OTHER books (leave-one-out), on the same line only.
                         Kalshi is one more venue, with its exact fee taken out.
   Market Scout  (code)  Kalshi ladder rungs no sportsbook prices, priced with a model of the books'
                         main line, favorite side (50¢+) only. One pick per ladder.
   Logic Scout   (code)  linked Kalshi markets that contradict each other by more than the fees
                         (a line vs a harder line, "wins" vs "wins by more", the two teams). Also
                         swept every 30 min over 27 series: player props, NHL, college (free data).
   Forecaster    (LLM)   its own chance for each game from team stats and injury news (a grounded web
                         search), without the odds. Logged in the ledger before the game, graded
                         against the market. Must clear +$4 per $100, not +$2. Below.
   Props Scout   (code)  on each prop pull (one game, ~3 h before the start): Kalshi's player-prop
                         ladders priced from the sportsbooks' prop lines, players matched by name.
                         Kalshi only, 50¢+ side only, one pick per player and stat. Below.
   Pick'em Scout (code)  on the same prop pull: every PrizePicks line priced with the sportsbooks'
                         prop lines, the best 2-pick entries from different games, logged as one
                         ledger entry each. Own guardrails: each pick 55–75%, 3+ books, line under
                         60 min old, gradeable, entry worth +$4 per $100. Below.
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
   My bets     three lists: Saved (live status of saved cards, with a "Mock bet" button), Open (mock
               bets waiting for their games) and Settled (graded mock bets, with the user's record).
               Any item can be removed and any list cleared. Removing hides, it doesn't rewrite
               history: saves and bets stay on record for the Scoreboard, and only open bets whose
               games haven't started are cancelled.
   Scoreboard  the referee's grades by scout and sport, next to baselines on the same games, a
               calibration check of the fair chance, the user's saves vs passes and mock bets, and a
               live check of the ledger's hash chain
   Ask         plain-English questions about the ledger, baselines, results and your own bets,
               answered with one read-only SQL query that's shown, a chart, and a checked answer
   How it works
   READ/WRITE: Firestore (user settings, saves, swipes, mock bets). READ: snapshots, ledger, cards.
```

**Who decides what.** Every number is computed by plain code: probabilities, edge, stake, fees and
grades. The LLMs only write words around numbers that code already checked. This is deliberate. The
research says the edges are structural, not "the AI knows who wins". The one exception is the
Forecaster, whose chance is a model's own estimate. It's labeled that way everywhere, asked for a bigger
edge, and graded against the market.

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

Later result (through 3 pm ET Dec 6, 97 checks: 82 sweeps and 15 pick pulls): 4 contradictions survived
the fees and went into the ledger, all of one kind, all in college games (three college football, one
college basketball). Each one bought "Team wins" plus NO on "Team wins by over 1.5" (or 2.5). Whatever the
score, that pair pays at least $1, and a 1-point win pays both. They cost $0.982 to $0.998, so the locked-in
paper profit was 0.2¢ to 1.8¢ per $1, on 2 to 146 contracts at the asks: about $1.50 in all. The NBA and NFL
markets never crossed after fees. So the arbitrage exists, but only in thinner college markets, and it is
far too small to matter. It is a paper result: the asks were recorded, and nothing was filled.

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

**Props Scout: player props (added Dec 5).** Kalshi lists a ladder for each player and stat ("Jayson
Tatum: 25+ points", "30+", ...; YES = Over 24.5). The Odds API sells sportsbook prop prices one game per
call, at 1 credit per prop type, so the collector makes one prop pull per game about 3 hours before the
start (NBA points, rebounds, assists; NFL rushing and receiving yards), and a second just before the start
only for games that got a prop pick (for CLV). Since Dec 7 there is also a morning pull (the first run
after 11 am ET on the game's day) so the feed and the PrizePicks tab have prop lines most of the day. It
is display only: no scout picks from it, and the Pick'em Scout skips it. It is skipped when it would leave
too little of the day's props cap for the 3-hour pulls. Props have their own daily cap and a reserve, so they never
use the credits the game lines need. A test pull (Dec 5, 5 credits) found 9 of our 10 books pricing props,
Pinnacle included, and Bovada listing a ladder of 5 to 9 lines per player.

The model (`advantagelab/props.py`) is the Market Scout's idea applied per player. Each player's stat is a
normal curve. Its width is fitted to a sportsbook ladder (one book with 3+ lines: the line against the
probit of its no-vig chance is a straight line whose slope is the width). Players without a ladder borrow
the width of the players that have one, scaled by the square root of their center, the way counts spread
(hill-climbing round 6). If one or two books price a rung's exact line and the model disagrees with them by
more than 5 points, the rung gets no fair chance. Its center averages every book's main
line, so each book counts once. When 3+ books price a rung's exact line, their no-vig average is used
instead. The model only prices lines near the ones the books offer (hill-climbing round 5).

Players are matched across venues by code (named entity matching): accents, punctuation and suffixes like
"Jr." removed, then a unique last name with the same first initial. A name that doesn't match is counted
and skipped, never guessed. On the test pull, 53 of 54 Kalshi players matched; the one miss (a quarterback's
rushing yards) had no sportsbook line at all.

Picks are on Kalshi only, for grading reasons: we have no free box scores for every game, but Kalshi
settles each contract itself, and the referee grades a prop pick from that settlement (`settle_prop`). Its
CLV has two parts: Kalshi's own last price for the contract before the start (`clv_price`) and the props
model on the sportsbooks' closing prop pull (`clv_prob`). A mock bet on a prop at a sportsbook settles from
Kalshi's rung for the same line. Prop cards get no Advocate/Skeptic words: we have no player stats to
build a fact sheet from, so the back of a prop card shows every book's line and the model instead.

**Pick'em Scout: PrizePicks 2-pick entries (added Dec 5).** PrizePicks has no odds. Every standard pick
pays the same: a 2-pick Power Play pays 3x if both picks hit. So the entry is worth 3 × p1 × p2 − 1 per
dollar, each pick needs a 57.7% chance to break even (the square root of 1/3), and two 50/50 picks lose $25
of every $100. A Flex play (2x for both, 0.5x for one) needs 61.8% per pick and is worth less than Power
whenever both picks are over 50%, so the scout only builds Power entries and shows Flex for comparison.
The Odds API lists PrizePicks' lines as one more bookmaker (`prizepicks`, standard lines only, with a
placeholder price), so it replaced LowVig in the props pull and costs no extra credits.

`advantagelab/pickem.py` prices every PrizePicks line with the props model's fair chance for that player,
stat and line (`props.fairs`, sportsbooks only: PrizePicks and Kalshi never count toward the consensus).
Whole-number lines need care: the player can land on the line exactly, and PrizePicks then pays half (a
hit plus a tie pays 1.5x). So a tie counts as half a win, which is the model's value at the whole number,
and the exact-line consensus is never used there. Picks must be in different games, so their chances
multiply (an assumption, close to true). The scout pairs the best picks greedily, with no player twice,
and logs an entry only when both picks clear its guardrails and the pair is worth at least +$4 per $100.
Each logged entry is one ledger entry (kind "entry"), refused if either game has started or a pick was
already used. Games with an entry get a closing prop pull, for closing value.

Grading needs each player's final stat at any line, and we have no free box scores. Kalshi's settled
player markets carry it: `expiration_value` is the player's final number (checked on settled KXNBAPTS,
KXNBAREB and KXNFLRSHYDS markets), so one settled rung grades every PrizePicks line for that player and
stat. Rules, from PrizePicks' help center (checked Dec 5): a player who doesn't play refunds the entry, a
hit plus a tie pays 1.5x, a miss plus a tie loses. Two ties are graded as a refund (our assumption). Closing
value is the entry re-priced with the books' closing prop lines. A pick Kalshi doesn't list can't be graded,
so the scout skips it. Each run's tally (lines seen, priced, over 55%, best pick, best pair) is saved to
`derived/pickem.json`, so the Scoreboard shows a null result instead of an empty box.

In the app, PrizePicks has its own tab (moved out of the feed on Dec 7, where entry cards were easy to
miss). It lists every PrizePicks line with the side the books favor and its fair chance against the 57.7%
mark, the agent's logged entries (re-priced), the best 12 pairs from different games right now (built by
the same pairing code, even when the best pair loses money), and a builder: tap two lines to price your own
pair, with warnings for the same game or the same player. When no lines are up, it says when the next prop
pull is due. A mock entry takes both picks at the lines the user saw and is refused if either line moved
(`advantagelab/pickemboard.py`, `static/js/pickem.js`).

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
| The Odds API v4 (free plan, 500 credits/month) | READ, API key in Secret Manager | Sportsbook odds: moneyline, spread, total. 10 books including Pinnacle. Player props one game per call (1 credit per prop type), with PrizePicks' lines as one of the 10 books. |
| Kalshi public market data | READ, no login | Prices, closing prices, settlement (results, including player props). A settled player market's `expiration_value` is the player's final stat, which grades PrizePicks picks. Prop ladders for games today and tomorrow every 5 min. The Logic Scout's sweep of 27 series every 30 min. |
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
the price, and the back of the card says why. "How we got this" shows the trend's SQL and the row it
returned.

**The feed (updated Dec 7).** Order: the agents' live picks, then best prices above the user's minimum
edge (default $1 per $100, separate from the Risk Manager's $2 for logged picks; anything over 12% is
flagged as a likely stale price instead), then picks whose edge is gone, then every other best price by
value. Player props get best-price cards too, one per player and stat at the line most of the user's books
offer (up to 10 per game). Tapping a card flips it. The back is gathered by code when it's first opened
(`advantagelab/cardinfo.py`, no model call): the price against the fair chance and break-even, the agent's
pick and the Forecaster's view, all the pros and cons with their facts, both teams' form this season (record,
home or road record, margin rank, last five, rest, head-to-head, and for the NFL against-the-spread and
over/under records), the injury news the Forecaster found, the price at each of the user's books, and the
line's history against the fair chance. A prop card's back shows every sportsbook's line for that player
on one chart with the model's curve, Kalshi's ladder and PrizePicks' line. "Bring back passed cards" in the
settings stores a reset time: passes before it stop hiding cards, but they stay on record for "your saves
vs your passes".

### Forecaster: the one LLM scout, run as a measured experiment

`advantagelab/forecaster.py`. The research (Prophet Arena) says frontier models about tie the market at
best and lose close to the start. So this scout exists to measure that claim on live games, next to the
code-only scouts, not because I expect it to win.

```
 game in the next 26 h, no forecast yet
   ├─ fact sheet (code)        record, home or road record, last 5, rest days, head to head,
   │                           league context, how widely results spread (team_games, before the game)
   ├─ news search (LLM, low)   Google-Search-grounded call: injuries and lineup news, with sources
   └─ Forecaster (LLM, high)   home win chance, expected margin and total, 2-4 reasons citing facts.
        It never sees the odds.
   checks (code)               numbers in range; chance consistent with the margin (within 15 points,
                               or it makes no picks); every number in a reason is in a cited F fact
                               (news can name players, not supply numbers); banned words refused
   market view (code)          the books' no-vig home chance and the centers of the main spread and
                               total, stored next to the forecast
   ledger                      kind "forecast", before the start, once per game (no re-rolls)
 every pull: price the main lines with the forecast → candidates → Risk Manager (needs +$4 per $100
 for this scout, not +$2) → picks tagged "Model" in the feed
```

- **Dynamic reasoning effort.** The Forecaster runs at "high", the hardest judgment in the app. The news
  search and the card writers run at "low", the Trend agent and the judge at "medium", and Ask goes from
  "low" to "medium" only when its query fails.
- **Grading.** The Scoreboard compares every finished forecast with the market at the same moment:
  Brier score on who wins, and the average miss on the margin and the total, with how often the
  Forecaster was closer. Its picks are graded like any other scout's (result, CLV, ROI).
- **No leakage.** These are live games after the model's training data ends, logged before the start.
  One honest caveat: the news search can surface an article that quotes the betting line, so the
  Forecaster isn't strictly blind. The prompt says to ignore any line.
- **Google's grounding terms.** Wherever the app shows the news, it also shows Google's "Search
  suggestions" chip, in a sandboxed frame, as the terms require.
- **First real forecast (Dec 4, laptop, nothing logged):** Mavericks vs Spurs. Forecaster 36% for the
  home Mavericks, the books 26%. Its 3 reasons all passed the number check. 23 s, 1,320 input, 335 output
  and 2,191 thinking tokens, 2 search queries. That disagreement would be a 35% "edge", which the Risk
  Manager rejects as too big to trust (over $12 per $100). Expect most of its disagreements to end the
  same way.

### Tracing: OpenTelemetry to Cloud Trace

`advantagelab/tracing.py`, on when `TRACING=on`. Each collector run and each Ask question is one trace:

```
collector.run
├─ pipeline (sport, credits)
│  ├─ scouts.fan_out
│  │  ├─ scout.price  ├─ scout.market  ├─ scout.logic     ← side by side: the parallel fan-out
│  │  └─ scout.forecaster
│  │     └─ forecaster.game ×N ─ agent.news_search ─ gemini.grounded_search
│  │                         └─ agent.forecaster ─ gemini.generate_json (reasoning high, tokens)
│  └─ risk_manager.review (passed, rejected)
├─ referee.scores_and_grades
├─ cards.build ─ card ×N ─ agent.trend ─ agent.advocate ─ agent.skeptic ─ agent.editor
└─ scout.logic_sweep
ask.question ─ ask.load_data ─ agent.sql_writer (low) ─ guardrail.read_only_query
             ─ [agent.sql_writer (medium) ─ guardrail.read_only_query]  ← only after a refusal
             ─ agent.answer_writer ─ guardrail.number_check
```

Every Gemini span carries its model, reasoning level and input, output and thinking tokens, so cost and
latency can be read per agent. Thread pools carry the parent span across threads, and the streamed Ask
response starts its spans with an explicit parent, so the tree stays whole. The collector prints the
trace id of each run, and the Ask page shows it under "How we got this". Tested offline with an
in-memory exporter (the tree shape across threads and the stream). A real export from the laptop
succeeded, but the project's trace storage bucket had to be switched on once in the console before
traces could be read back.

### Ask: questions about the record (Text2SQL with permissions)

The Ask tab answers plain-English questions about the agents' record, the baselines, game results and
the user's own bets (`advantagelab/ask.py`, page `static/js/ask.js`).

```
 question ─► SQL writer (LLM, thinking "low") ─► checks (code) ─► DuckDB ─► answer writer (LLM) ─► number check (code)
                 ▲                                   │ refused or failed
                 └── one retry, thinking "medium" ◄──┘
```

- **A database per question, holding only what this person may see.** Each question gets a fresh
  in-memory DuckDB with the shared tables (`picks`, `baseline_bets`, `forecasts`, `logic_checks`, `team_games`) and
  the signed-in person's own `my_mock_bets` and `my_swipes`, picked by the Identity-Aware Proxy email.
  Nobody else's rows are ever loaded, so no query can reach them. File and network access are off.
  The same keyword check as the Trend agent allows one `SELECT`, with a 5 s limit and at most 50 rows.
- **Dynamic instructions.** The prompt carries notes computed from the data at that moment: how many
  picks are open or graded, which scouts have picks, the date range of the baselines, the seasons in
  `team_games`. With those notes the model can say "nothing has finished yet" instead of guessing.
- **Dynamic reasoning effort.** The SQL writer runs at "low". If the query is refused or fails, it gets
  the error back and one more try at "medium". The page shows the reasoning level for each step.
- **Guardrails on the answer.** Predictions, betting advice and other people's data are out of scope:
  the model declines without writing SQL. Every number in the written answer must be in the result
  (or the notes or the question), or the sentence is dropped and the table is shown on its own.
- **What the user sees.** The steps stream in as they really happen (newline-delimited JSON): loading,
  writing the query, the read-only check, rows returned, the answer, the number check. Then a chart
  (a bar or line chart, kept only if it fits the result), the table, and "How we got this" with the SQL,
  any refused first attempt, the time and the tokens. The same question on the same data is answered
  from a 10-minute cache, per person.
- Latency, measured on a laptop against the real data: about 6 s warm, and up to 28 s cold (first data
  load plus the first model call). Each model call has a 20 s timeout and is retried, after one cold
  call took 55 s.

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

The evals live in `evals/` (how to run each one: `evals/README.md`). Results are saved as JSON in
`evals/results/`. The offline tests (`tests/`, 345 of them) need no keys and no network: they use a
scripted fake model and recorded API responses.

| What | How | Kind |
|---|---|---|
| Odds math | Hand-computed gold cases: odds conversion, no-vig probability, EV, Kelly, Kalshi fee, CLV, Brier. Exact checks. | Offline, gold, deterministic |
| Collector | Recorded API responses → normalized rows. The scheduler logic tested with a fake clock, including the credit guard. | Offline, deterministic |
| Ask tab (Text2SQL) | `evals/ask_eval.py`: 29 gold questions with hand-written SQL over a seeded synthetic record (`evals/fixture.py`, real game results plus made-up picks and bets). Each question runs k = 3 times with real Gemini. The agent's result must match the gold result (as a set, the top row, a single value, or containing the gold values). 3 questions must be declined (a prediction, betting advice, another person's bets). | Offline, gold, pass@1 / pass@k / pass^k |
| Card faithfulness | Every number in every point is checked against the cited facts when the card is written. Failing points are dropped and logged with the reason. `evals/card_faithfulness.py` reads every stored card, counts drops per agent, and re-checks every point that was shown, independently. The checks themselves are tested offline with a fake model that makes each kind of mistake. | Every live card + offline |
| Trend faithfulness | Code proves the numbers come from the query but can't tell whether the sentence describes the query ("home games" with no home filter). `evals/judge_trends.py`: a judge model with a written rubric, calibrated first on 12 hand-labeled golden examples (6 faithful, 6 with a planted mistake). | Model as judge |
| Logic Scout | Hand-built ladders, wins-vs-spread and team pairs with exact fee math: a consistent ladder, a 1¢ crossing the fees eat, a real arbitrage (cost $0.9315, profit $0.0685), player ladders kept apart, no team-pair check where ties happen. Linked markets come from Kalshi's tickers, so linking needs no labels. | Offline, gold, deterministic |
| Logic Scout, live | Every sweep's tally (markets, pairs, crossings before and after fees, closest gap) on the Scoreboard. | Online |
| Event matching across venues | Kalshi tickers matched to Odds API games by ET date and team pair, checked on real snapshots. | Offline, real data |
| Live forward test, Dec 4–9 | Every agent pick is graded after the game: result, CLV, ROI with a 95% CI, Brier of the fair chance vs the picked price. Baselines on the same games: random side, always the favorite, best price card side. Calibration of the fair chance. All shown on the Scoreboard. | Online eval |
| Forecaster vs the market | Every forecast is logged before its game, next to the books' view at that moment. After the game, code scores both: Brier on who wins, average miss on margin and total, how often the Forecaster was closer. Its picks are graded like any scout's. Offline tests cover the fact sheet, every code check, the market view, pricing, the ledger rules and grading, with a fake model. | Online eval, against a baseline |
| Tracing | An in-memory exporter checks the span tree: the four scouts under the fan-out across threads, the Forecaster's agents under each game, one Ask question as one trace through the stream. | Offline |
| Pick'em math and grading | Hand-computed Power and Flex values and break-evens, whole-number lines priced with ties as half a win, pairing rules (different games, no player twice), grading by PrizePicks' rules (DNP refund, hit plus tie 1.5x) from Kalshi settlement rows (`tests/test_pickem.py`, 26 tests). | Offline, gold, deterministic |
| Pick'em Scout, live | Every scout run's tally (PrizePicks lines priced, how many clear 55%, best pick, best pair) on the Scoreboard. Logged entries graded after both games, with closing value. | Online |
| Ladder model calibration | `evals/ladder_calibration.py`: every settled Kalshi ladder rung gives an outcome for the model's fair chance at the last pull before the start. Brier score of the model vs Kalshi's own mid price, calibration bins, and the Market Scout rule replayed. | Offline, historical |

### Results (Dec 4, real Gemini `gemini-3.8-flash`)

| Eval | Result |
|---|---|
| Ask, 23 standard questions × 3 runs | pass@1 1.00, pass@3 1.00, pass^3 1.00. Median 9.0 s per question. 0 of 60 written answers dropped by the number check. |
| Ask, 6 harder questions × 3 runs | pass@1 1.00, pass^3 1.00 (joins, date filters, a per-user table, "nothing yet" cases). Median 11.1 s. |
| Ask re-run after the Dec 5 prompt changes (all 29 × 3, `ask_v3`) | pass@1, pass@3 and pass^3 still 1.00. 0 of 78 written answers dropped. Median 5.4 s. |
| Card faithfulness, 23 live cards (22 best price, 1 edge) | 50 pros, 64 cons and 23 summaries shown. 1 point dropped before it was shown (an Advocate number not in its facts). Independent re-check of everything shown: 0 problems. 0 Editor fallbacks. |
| Trends on those 4 games | 14 shown, all 14 matched when re-run. 2 dropped for a sample under 6 games. |
| Judge calibration | 12 of 12 golden examples right (6 of 6 mistakes caught, 0 of 6 false alarms). |
| Judge on trends, previous prompt (live) | 11 of 14 faithful. The 3 flagged ones all said "the spread margin" or "the projected line" without the number the query used. |
| Judge on trends, current prompt (card v2) | 10 of 11 faithful. The 1 flag is borderline: "won 0 of their last 6 games against the Spurs", where the query has no season filter and the sentence doesn't say one. |
| Forecaster vs the market | Built Dec 5. Forecasts start with the first pick window after deploy. No graded games yet. |
| Pick'em Scout, first check (Dec 5, two NBA games) | 116 PrizePicks lines, 102 priced from the books (the rest had no sportsbook line for that player or sat outside the model's range). Kalshi player names matched: 80 of 80. No pick reached 57.7%: the best was 56.3%, and the best pair was worth −$5.56 per $100. 0 entries. PrizePicks' lines sat on or within a point of the books' main lines. |
| Ladder calibration | No settled rungs with a matching pull yet (the first games settled the night of Dec 4). To be re-run on Dec 8. |
| Live forward test | Running. Pick #1 (Spurs +3.5 at Kalshi, estimated +$2.98 per $100) was logged at 00:00 UTC Dec 5. The Scoreboard shows the live state. |

How far to trust these: the Ask gold set is 29 questions on one synthetic record, so 100% means the
agent handles these kinds of questions, not every question. The judge is itself a model: across repeat
runs its verdict on the same trends moved by 1 (live 10 → 11 of 14, prompt v1 4 → 6 → 5 of 11). The card
sample is one day of cards.

### Hill-climbing (six rounds, measured before and after)

**1. The Ask answer check (v1 → v2).** The first full run passed every SQL check, but the code check
dropped 16 of 60 written answers. I read all 16. None was a wrong number. They were false alarms: a
percent written as 62.5% when the result held 0.625, "under 30 picks" (the small-sample threshold from
the instructions), and totals the model added up from the rows. Changes: the check now accepts a value
as a percent, column totals, the row count and the two constants the instructions use, and the prompt
says to copy numbers as they are (rounded, or a fraction as a percent). Result: 0 of 60 dropped, SQL
still 100%. The median time was 14.4 s in v1 and 9.0 s in v2, but model latency varies from run to run,
so I don't credit that to the change. Files: `evals/results/ask_v1_2026-12-04.json`, `ask_v2_2026-12-04.json`. A scoring bug
in the eval itself was found on the way (0.625 was rounded to 0.62 before the percent comparison) and the
v1 run was re-scored.

**2. The Trend agent (prompt v1 → v2 + a new code check).** The judge flagged 5 of 11 prompt-v1 trends
and 3 of 14 live ones. Most said "the line", "the projected line" or "this spread" while the SQL compared
against a specific number, so a reader can't tell what was measured. Changes: the prompt makes the agent
return the number as a `line` column and say it with a blank, and bans those phrases. New code check
(`cardbuilder.verify_trend`): if the query compares a score column against a number, the sentence must
state that number, or the trend is dropped. Result on fresh trends with the new prompt: 10 of 11 faithful,
and none of the old "projected line" mistakes. CARD_VERSION went to 2, so live cards are rewritten.

**3. The judge rubric (v1 → v2).** On its first run the judge called "won 6 of 10 home games this
season" unfaithful because the query had `game_date < today`. That filter only limits the sample to games
already played. The rubric now says so, and a golden example covers it. Calibration stayed at 100% (now
12 examples), and that false alarm is gone.

**4. Which trend a card uses, and which way it points (card v2 → v3, Dec 5).** Found by reading every live
card on Dec 5. Of the 15 stored cards for the next two games, 4 showed a trend about another bet type (a
totals trend on a spread or moneyline card), because a card fell back to any trend for the game. Two pros
pointed the wrong way: "Celtics games finished under 206.5 in 9 of 22" was offered as a reason to bet the
Under, but 9 of 22 is 41%, so it favors the Over. 8 of the 15 cards were also left over from card v1: the
collector only rewrites the bets it currently targets, so a line that moved away kept its old words and
an old trend ("within the spread margin"). Changes: a card only uses trends for its own bet type (or
general ones) and shows none otherwise. Each trend fact now states its rate ("That is 33% of the games").
The prompts say a pro must support this exact bet. For game totals, code works out which side a trend
favors and drops a pro that rests on a trend for the other side, or a con that rests on one for this bet
(`cardbuilder.trend_favors`, `wrong_way`). The feed ignores words from an older card version. The collector
rewrites all cards once after a version change. Result, real Gemini on the 7 cards due at the time: 7 of 7
trends match their bet type, both Under cards use the "went under in only 33% / 36%" trends as cons, and
no point was dropped. That's one small batch, not a full re-run of the card faithfulness eval.

**5. The props model's reach (Dec 5).** The first run of the Props Scout on real prices (one NBA game,
one NFL game, 1,140 sportsbook prop rows, 556 Kalshi rows) gave 108 candidates and 11 picks, and the
picks were mostly far tails: "Isaac TeSlaa under 50 receiving yards" at a fair chance of 1.000, "Kevin
Huerter under 6 assists" at 0.99. Those are the model stretching a bell curve far past the lines any book
priced, which is where it is least trustworthy (receiving yards have a long right tail: one long catch).
Change: the model only prices lines within the range the books offer, plus a quarter of a width on each
side (`PropFit.covers`). Result on the same data: 8 candidates, 0 picks (rejected for thin Kalshi books,
the minimum edge or `max_edge`). Inside the books' range the model tracks Kalshi closely: Jahmyr Gibbs 100+
rushing yards, Kalshi 55¢ vs fair 55.5%; Amon-Ra St. Brown 80+ receiving yards, 47¢ vs 47.2%. After
Kalshi's fee those are small expected losses, so finding nothing there is the right answer.

**6. Borrowed widths for low-count players (Dec 5, first live prop pull).** The first scheduled prop pull
(Celtics at Pistons, 4:40 pm ET) logged pick #41: Kevin Huerter under 3.5 assists at Kalshi, −218, an
estimated +$10.51 per $100. Bovada priced that exact line itself at a 65% chance of under. The model said
76%. Huerter had no ladder of lines, so his width was borrowed: the typical width-to-center ratio of the
three players with an assists ladder. Those players average more assists, and a ratio shrinks the width in
proportion for a player averaging 2.7, while counts spread more like the square root of the average. On
that pull, every line that one or two books priced exactly and the model also priced with a borrowed width
gave a held-out check (11 lines): the ratio missed the books by 9.3 points on average (22 at worst, 8 of 11
by more than 5). Square-root scaling missed by 1.5 on average (4 at worst, 0 over 5). Change: borrowed widths
scale with the square root of the center, and a rung gets no fair chance when a book that prices its exact
line disagrees with the model by more than 5 points. Result on the same pull: 4 candidates and 0 picks
instead of 1, and the Pick'em Scout's legs didn't change (their widths were fitted, not borrowed). Pick #41
stays in the ledger, because the ledger is append-only, and it will be graded like any other pick. It's the
honest record of what the scout did before the fix. One pull is a small check, so the guardrail stays on
whatever the scaling.

The fix wasn't deployed until Dec 6, and the scout kept logging in the meantime: 41 prop picks on Dec 5–6,
33 of them on a borrowed width. Re-priced with the fixed model on the same pulls they came from, 31 of the
41 fall below the +$2 minimum, and 10 would still be picks. Those 41 stay in the ledger and are graded. The
props results before the fix mostly measure the bug, not the idea, so read them that way.

The Scoreboard now keeps them apart (`advantagelab/propsfix.py`). The main chart shows the Props Scout as
two rows, "first model (to Dec 6)" and the fixed scout, split at the first collector run on the fixed model
(4:10 pm ET Dec 6). A "before and after the fix" section re-prices every earlier pick with the fixed model,
on the stored pull the pick came from and at the same Kalshi price, once, and saves the verdicts to
`derived/props_refit.json`. With 40 of the 41 graded (Dec 6, evening): the 10 picks the fix keeps went 7–3,
+$17.83 per $100 (95% range −$34.04 to +$69.70). The 30 graded picks it drops went 18–12, −$1.29 per $100
(−$30.87 to +$28.29). That's the direction a real fix should show, but the ranges overlap heavily, so it
doesn't prove anything by itself. The evidence for the fix is the price check above (miss 9.3 → 1.5 points).
No props pick has been logged since the fix through Dec 6 (8 pm ET). Ask can split them too: the picks table
has a `props_model` column ('first' or 'fixed').

**What to expect, honestly.** Six days is far too few bets to prove a profit. CLV and calibration are
the early signals, and ROI will have a wide confidence interval. Either result is fine if it's measured
and reported.

---

## 4. Token cost

Code does all the scouting, risk and grading, so those steps cost no tokens. Tokens are spent only on
cards, on the Ask tab, and on running the evals.

Price used: `gemini-3.8-flash` on Vertex AI (global endpoint), $0.75 per 1M input tokens and $3.75 per
1M output tokens, with thinking tokens billed as output. This is a promotional rate through Dec 31,
2026 ([Vertex AI pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing)).

Measured on Dec 4 from the token counts each card stores (`usage`) and the Ask eval logs:

| Step | Runs | Input tokens | Output tokens | Thinking tokens | Cost |
|---|---|---|---|---|---|
| Advocate + Skeptic + Editor (thinking low) | per card | ~2,740 | ~715 | 0 | ~$0.0047 |
| Trend agent (thinking medium) | per game, reused by its cards | ~960 | ~525 | ~2,540 | ~$0.012 |
| Ask question (SQL + answer, thinking low) | per question | ~2,540 | ~155 | 0 | ~$0.0025 |
| News search + Forecaster (thinking low, then high) | per game, once | ~1,320 | ~335 | ~2,190 | ~$0.011, plus 2 searches (5,000 a month free) |
| Judge (thinking medium) | per trend judged | ~890 | ~50 | ~305 | ~$0.002 |

**A real batch:** the collector run at 00:00 UTC on Dec 5 wrote 11 cards for 4 games: 34,464 input,
10,100 output and 10,701 thinking tokens, about **$0.10**.

**Per day:** cards are rewritten only after a newer sportsbook pull changes their facts (3 pick windows a
day), and trends once per game. A full NBA night (about 8 games, 3 cards each, up to 3 rewrites) is
about 72 card writes ($0.34) plus 8 trend runs ($0.10), so roughly **$0.45 a day**, and about double on
a Sunday with NFL. The Forecaster adds about $0.011 per game, once (about $0.09 on an 8-game NBA night).
Its web searches are free up to 5,000 a month, and we use a few hundred. Ask adds $0.0025 per question,
and repeated questions are cached for 10 minutes.

**Evals:** one full Ask eval (69 runs) costs about $0.17. The judge eval with fresh trends (about 48 judge calls
plus 6 trend runs) costs about $0.17.

**A real batch after the Dec 5 card update:** the first job run on card v3 rewrote all 7 cards for the
next two games: 22,050 input, 5,933 output and 4,218 thinking tokens, about **$0.055** (about $0.008 a
card, trends included).

**Player props cost no tokens** (the Props Scout and its model are code, and prop cards get no LLM
words). They cost odds-data credits instead: 1 credit per game per prop type, so about 3 credits per NBA
game and 2 per NFL game, plus the same again for a closing pull on games with a prop pick. A Sunday with
11 NFL and 6 NBA games is about 40 credits, under the props cap (60 a day by default, 75 on the collector job since Dec 6). The morning pull (Dec 7)
adds the same again per game when the cap allows: about 3 credits per NBA game. The Pick'em Scout costs
nothing extra: PrizePicks took LowVig's place in the same props pull, and the scout is code.

The odds data is the scarcer budget: the free Odds API plan has 500 credits a month (section 2).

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
- **Props.** The props model's calibration on settled Kalshi rungs (fair chance vs how often they hit),
  CLV of prop picks against Kalshi's close, and the name-matching rate between Kalshi and the books.
- **Pick'em.** How often logged picks hit vs their fair chance (calibration at the 55–75% range), the
  entries' value at the close, the share of picks that beat the close, and how often PrizePicks' lines
  lag the books by a point or more. Users' mock entries vs the agent's.
- **Forecaster.** Brier score against the market over a rolling window, by sport and by how far ahead
  the forecast was made, and the share of forecasts whose chance and margin disagree.
- **Cost and reliability.** Tokens and dollars per card, odds-data credits per day, collector run
  failures, missing closing snapshots, and feed load time.

---

## 6. Risks

What I was least sure would work, and how it turned out (as of Dec 6):

| Risk | Plan | Outcome |
|---|---|---|
| Does any edge survive fees and vig in a 6-day window? | Measure, don't assume. Report CLV first. | Mostly no, so far. The first paid pull (NBA, 10 books) gave 0 candidates: the closest edge was −0.09%, and the books' cut was 3.1% (Pinnacle) to 4.5%. The Price Scout has found nothing on main lines yet. The Market Scout found 1 pick on Kalshi ladder rungs on Dec 4. That's why the feed also shows "best price" cards with their honest, usually negative EV. Graded results are on the Scoreboard. |
| The free plan's 500 credits | Pick windows + closing pulls + budget guard | Working. About 484 credits were left on the evening of Dec 4, after the first pick windows and score pulls. The daily cap was raised to 60 for the Sunday NFL + NBA slate. Estimated use through Dec 10: about 200–250. |
| Matching the same game across venues | Team-code tables + start time, tested on labeled pairs | Working. Kalshi tickers carry the ET date and both team codes, so matching is exact. Both NBA games in the first real snapshot matched their Odds API games (242 Kalshi rows). Kalshi's occurrence time is not the start time, so the Odds API's start time is used. |
| Stale Pinnacle prices creating fake edges | Skip quotes older than a cutoff. Require 2+ books on the consensus. | Built as Risk Manager rules (fresh price within 30 min, at least 4 books). In the first pulls every price was under 2 minutes old, so this hasn't been tested by a real stale price yet. |
| Tiny sample sizes | Lead with CLV and calibration, show wide intervals | As expected, the sample is tiny. The Scoreboard shows the 95% interval on ROI and says "too few to tell" under 30 picks, and Ask answers do the same. |
| LLM leakage in backtests | Only code-based strategies are backtested. The Forecaster is tested on new games only. | Avoided by design. The Forecaster was never backtested. Every forecast is logged in the ledger before its game starts and graded afterwards, so the model can't have seen the result. |
| Swipe feel on phones | Playwright tests at phone width, reduced-motion support | Tested in Playwright at 390×844 and 360×640 (swipe, undo, keys, sheets, no sideways overflow), with reduced motion. Not yet tried on a real phone by other people. |
| Does a language model beat the market? (the Forecaster) | Measure it live against the books, before each game, with a bigger edge required for its picks | Built Dec 5. First real forecast: 36% vs the books' 26% on one game, a gap the Risk Manager rejects as too big to trust. Graded results on the Scoreboard as games finish. |
| Collector runs overlapping | Forecasts make some runs longer. If a run is still going when the next one starts (every 5 min), the next one read the old state and could buy the same odds pull again. | Found while adding the Forecaster. Fixed: the state is saved right after each paid pull, before the slow steps, with a test. Forecasts have a 120 s budget per pull, and the rest wait for the next pull. |
| Traces from Cloud Run | OpenTelemetry to Cloud Trace | The export worked, but the project's trace storage (the `_Trace` bucket) isn't created automatically for Cloud Run, so it had to be switched on once in the console. |
| Cloud Run only runs CPU during a request | Collector as a Cloud Run Job on Cloud Scheduler | Working since 10:05 am ET Dec 4. The job runs every 5 minutes, takes about 5 s, and up to about 75 s when it writes cards. Catch: the job doesn't update itself on a push, so `scripts/update_collector_job.ps1` must be run after each collector change. I forgot once. |
| Can a language model write card text without inventing numbers? | It never writes numbers on its own. It cites facts, and code checks every number against them, or fills blanks from re-run SQL. | Working. On 23 live cards, 1 point was dropped for a number not in its facts, and an independent re-check of all 137 points shown found 0 problems. The checks are proven on deliberate mistakes in offline tests. |
| A trend sentence that misdescribes its SQL | Code can't see this. Planned judge eval on a sample. | It happened. The judge flagged 5 of 11 trends from the first prompt and 3 of 14 live ones, mostly "the projected line" without the number. A new prompt plus a code check (the sentence must state the query's threshold) brought it to 10 of 11 (section 3, hill-climbing round 2). |
| NBA results data from a cloud server | stats.nba.com was the plan | stats.nba.com, nba.com and the NBA CDN return 403 even from a laptop. Switched to the balldontlie API (free key, 5 requests a minute, incremental daily refresh). |
| The ladder model's tails | Normal tails may be wrong far from the main line. Buy only the 50¢+ side, cap edges at 12%, check calibration on settled rungs. NBA width assumed until measured. | Not measured yet. The calibration eval is built but had no settled rungs on Dec 4. To be re-run on Dec 8. |
| Are player props "softer"? (the Props Scout) | Price Kalshi's prop ladders from the sportsbooks' prop lines, only near lines the books offer, grade from Kalshi's settlement | Built Dec 5. On the first real data (one NBA and one NFL game), the model tracked Kalshi within 1–2¢ inside the books' range, and found 0 picks after fees. Before the model's reach was limited, it "found" 11 picks that were all tail artifacts (section 3, round 5). Then a real flaw: widths borrowed from other players were too narrow for small stats, and the scout logged 41 picks on Dec 5–6 before the fix went live (round 6). They stay in the ledger. Re-priced with the fixed model, only 10 of the 41 would still be picks. Those 10 went 7–3 and the 31 it drops went 18–12 (30 graded), a gap too small to call. The Scoreboard shows the two models apart. No props pick since the fix. |
| Can a fixed-payout app be beaten with the books' own lines? (the Pick'em Scout) | Price every PrizePicks line from the sportsbooks, pair the best from different games, grade from Kalshi's settled final stats | Built Dec 5. First check: no pick reached the 57.7% break-even (best 56.3%), so 0 entries. PrizePicks seems to move its lines with the books. My guess, untested: gaps open only in the minutes after news (an injury, a lineup), which a pull 3 hours before the start can miss. Graded results on the Scoreboard if entries appear. |
| Pick'em assumptions | Picks in different games treated as independent. Standard 3x payout. Two ties graded as a refund. | Not measured. Two games share no players and no score, so the link should be weak, but it isn't zero. Payouts differ by state and promotion, so the app always says "standard 3x". The two-ties rule is our reading, not a quoted rule. |
| Whole-number pick'em lines | A tie pays half, so "over 25" is not "over 24.5" | Caught in design before shipping: an exact-line consensus at a whole number would have priced a tie as a loss. Whole lines now use the model with a tie as half a win, with a test. |
| Matching players across venues | Code matching on normalized names, never a guess | 53 of 54 Kalshi players matched on the first pull. The one miss had no sportsbook line. Unmatched names are logged on every prop pull. |
| Ask answers that invent a number | The SQL result is the only source. Code checks every number in the answer. | Working, after one fix. The first check dropped 16 of 60 good answers (false alarms on percents and totals). After the fix: 0 of 60, with SQL right on all 29 gold questions, 3 runs each (section 3, round 1). |
| Ask being slow or hanging | Stream each step as it happens, cache repeats | One real model call took 55 s. Each call now has a 20 s timeout and is retried. About 6 s warm, up to about 28 s cold. |
| Rewriting cards every 5 minutes as Kalshi prices move | Rewrite only after a newer sportsbook pull. The feed hides words written for another price. | Working in the collector job since Dec 5. Cards are rewritten after sportsbook pulls and card-version changes, not on Kalshi-only moves. When the price moved, the feed shows the trend but not the pros and cons. |
| Does logical arbitrage exist on Kalshi sports? | Check every linked pair after fees, on every pull and every 30 min | Yes, but tiny. The first sweep (46,131 pairs) found 0 after fees. Through Dec 6, 4 were logged, all in college games ("wins" vs "wins by over 1.5"), worth 0.2¢ to 1.8¢ per $1 and about $1.50 in all at the sizes on offer. NBA and NFL never crossed after fees. The scout is a monitor, not a source of picks. |
| Kalshi fee details | Taker 0.07 × C × P × (1−P). Maker rate looks like 0.25× taker for sports (`quadratic_with_maker_fees`). Rounding to be confirmed against Kalshi's fee schedule. | Checked Dec 6 against Kalshi's help pages and fee schedule: taker 0.07 and maker 0.0175 (a quarter of the taker rate), rounded up to the next cent. That's what `oddsmath.kalshi_fee` does by default. Kalshi's API docs describe a finer rounding for fills, which charges a little less, so cent rounding is the cautious choice. Some markets use a fee multiplier. The sports series we use all show multiplier 1. |

**Legal and safety context.** Kalshi's sports contracts are being fought in court in New York. Advantage Lab is
paper only, so it doesn't place or route any bets. Every card shows the chance of losing and the expected
loss. There's a 21+ notice and a problem-gambling helpline link, and no betting, deposit or affiliate
links.
