# Advantage Lab: design doc

A team of agents that hunts for sports bets where one price is out of line with the rest of the market, shows
each as a swipeable card, and grades every pick after the game. Paper trading only.

## 1. User story

> As a sports bettor who wants to know whether a bet really has an edge, I want an agent team to find bets
> where the price is off, explain each one with real numbers, and honestly grade how its past picks did,
> so that I only risk money on edges that hold up, and I can see when they don't.

Plenty of "AI picks" accounts post big win rates. None can prove it. Here the product is the record.

## 2. Design

I started from the research. The edges with real evidence are structural: one book out of line with the
consensus ([Kaunitz](https://arxiv.org/pdf/1710.02824)), Kalshi's longshot bias
([Bürgi](https://www.ucd.ie/economics/t4media/WP2025_19.pdf)), and linked markets that contradict each other
([arXiv](https://arxiv.org/abs/2508.03474)). Out-forecasting the market is the weakest route
([Prophet Arena](https://arxiv.org/html/2510.17638v2)).

So code computes every number: probabilities, edges, fees, stakes, grades. LLMs only write words around
numbers code already checked. The exception is the Forecaster, built to test the weak route, not trust it.

```
Collector (Cloud Run Job, every 5 min)
  -> 6 agents in parallel -> Risk Manager -> ledger
  -> card writers -> Feed, My bets, Scoreboard, Ask
Referee (code) grades each pick after its game
```

**Data.** The collector reads The Odds API (10 books) and Kalshi, and writes snapshots to Cloud Storage.
Firestore holds the ledger, cards, and each user's swipes and mock bets.

**Edge-finding agents (parallel fan-out).**
- Price: one book vs the no-vig average of the others.
- Market: Kalshi ladder rungs no book prices, from a model around the books' line.
- Logic: Kalshi markets that contradict each other after fees.
- Props: Kalshi player props priced from sportsbook prop lines.
- Pick'em: PrizePicks pairs, which need 57.7% per pick. Goblins and demons: the payout a pair needs.
- Forecaster (LLM, reasoning "high"): its own chance from stats and a news search. It never sees the odds.

**Risk Manager (guardrails).** Plain rules: edge between $2 and $12 per $100, at least 4 books, fresh prices,
quarter Kelly stakes capped at 2%. Every rejection is logged with its reason.

**Ledger and referee.** Every pick that passes goes into an append-only ledger before the game. Each entry is
hashed with the one before, so nothing can be edited or quietly dropped. After the game, the referee (code)
records the result, closing line value (CLV) and ROI.

**Card writers (generator/critic).** Code builds a numbered fact sheet. A Trend agent writes SQL and a
sentence with blanks, and code fills them by re-running the query. An Advocate argues for the bet, a Skeptic
argues against it, and an Editor trims. A point with a number missing from its facts gets dropped.

**App.** Swipe right to save, left to pass. Mock bets need a confirm (human in the loop). Ask answers
questions with read-only SQL, and loads no one else's bets.

## 3. Evaluation

Every pick is graded live after its game, next to baselines. As of Dec 10:

- 89 graded picks went 46–43, −$13.27 per $100 (95% range −$34.69 to +$8.15). Average closing line value: +1.0
  point. The retired first props model (41 picks, 25–16, +$0.96) is kept apart.
- Market agent: 30–9, +$1.74 per $100, 87% beat the close. The best signal so far.
- Forecaster: 14–30, −$38.38 per $100. Brier 0.224 vs the market's 0.216 on 28 games. Close, but the
  market wins, as Prophet Arena found near game time.
- Baselines: a random side lost $3.01 per $100, always the favorite $11.70.
- The fair chance is calibrated: Brier 0.234 vs 0.25 for a coin flip.

Six days can't prove a profit. CLV is the early signal.

Offline (details in `evals/README.md`):
- 411 tests with a fake model, including hand-computed gold cases for the odds math.
- Ask: 32 gold questions, 3 runs each on real Gemini: pass@1 0.98, pass@3 1.00, pass^3 0.94.
- Cards: on 23 live cards, 1 point was dropped for an unsupported number. Nothing shown had one.
- Trends: a judge model, calibrated on 12 labeled examples, rated 10 of 11 faithful.

Hill-climbing took seven rounds (`evals/hillclimb.md`). Two examples:
- Ask's number check threw out 16 of 60 good answers. I fixed the check and the prompt. Now 0 of 60.
- The props model missed the books' own prices by 9.3 points for low-count players. Square-root width
  scaling cut that to 1.5.

## 4. Token cost

These agents, risk and grading are code, so they cost nothing. Gemini 3.8 Flash is $0.75 per million input tokens
and $3.75 per million output. Logged costs:
- A card, trend included: about $0.007 (1,003 cost $6.63).
- Forecaster: about $0.013 per game.
- An Ask question: about $0.0025.

The whole week cost about $7. Odds credits are the tighter budget.

## 5. Metrics

- CLV and ROI by agent and sport, plus calibration.
- Cards with an unsupported number.
- Save rates and return visits.
- Signs of chasing losses, like stakes rising after a loss.
- Tokens, credits and collector failures.

## 6. Risks

- **Would any edge survive the fees?** Mostly no. Of 7,260 candidates, 256 passed. The top rejection was an
  edge too big to be real.
- **Can an LLM beat the market?** No. It came close, and its picks lost money.
- **Arbitrage.** 6.4 million pair checks found 10 real arbs, all in college games, worth about $1.50 total.
- **PrizePicks.** 12,459 lines priced, 0 entries. Their lines follow the books.
- **My own bugs.** A props bug logged 41 picks. I retired that model. Its picks stay in the ledger, apart.
- **Cloud Run.** My laptop slept through six hours of data, so the collector moved to a scheduled Job.

Paper only, 21+, with a problem-gambling helpline on every card.
