# Advantage Lab: design doc

## 1. User story

Sports betting is an industry that is growing increasingly popular in the United States, with sportsbooks and prediction markets becoming readily accessible to consumers via mobile applications. However, despite the advent of AI, those who participate in sports betting often find themselves struggling to decide on what to bet on exactly or even what matters. Sportsbooks offer a multitude of lines, props, and outcomes for even one game, so beginners especially can be easily overwhelmed. Also, given the nature of sports betting, sportsbooks are naturally poised to make money, so the typical user is already fighting against the odds.

Whether one is new to sports betting, just curious and wants to try it without risking real money, or experienced and wants to dig into the nuances themselves, Advantage Lab offers an all-in-one destination to learn and attempt to balance the odds. As a sports bettor, I want an agent team to find bets that may have a real edge, explain each one with real numbers, and honestly grade its past picks, so that I can make my own educated decisions.

## 2. Design

Advantage Lab utilizes multiple agents to search and present potentially mispriced bets. At a high level, a team of agents hunts for bets where one price is out of line with the rest of the market. These bets are then presented to the user in an Instagram Reels-like format where each bet is a card that can be viewed via scrolling. For each card, users can swipe left to pass on the bet, swipe right to save the bet, or place a mock bet right within the card.

A Collector runs as a scheduled Cloud Run Job. The Odds API is used to pull sportsbook odds at 11AM and 6PM ET and again before each game. Firestore stores the ledger, cards, swipes, and mock bets. Four agents read each pull in parallel while two more run the player-prop pulls. The Price Agent compares each sportsbook with the average of others. The Market Agent prices Kalshi ladder rungs that don’t have exact matching sportsbook lines. The Logic Agent finds contradictions between Kalshi markets after fees. The Props Agent prices Kalshi player props from sportsbook prop lines. The Pick'em Agent evaluates PrizePicks pairs against the 57.7% hit rate (mathematical threshold to break even). Lastly, the Forecaster Agent estimates probabilities from statistics and news without seeing any odds.

Candidates go to a deterministic Risk Manager. An opportunity needs an edge between $2 and $12 per $100 on fresh prices in order to pass. Stakes are sized at quarter-Kelly (recommended bet size given a certain bankroll, capped at 2%) and logs rejection reasons. Approved picks are entered into a ledger where each entry is hashed with the one before, so edits are detectable. A code-based Referee records results, closing line values (CLV), and return on investment (ROI).

LLM agents take this verified data to then churn human-readable cards. The Trend Agent writes SQL and sentences with blanks which code fills with actual values from rerunning the query. The Advocate argues for, the Skeptic against, and the Editor trims. Users swipe left to pass, right to save, and each mock bets require confirmation. The Feed, My Bets, and Scoreboard tabs display picks and results while the Ask pane is readily accessible for any questions the user may have.


## 3. Evaluation

These agents work together to deliver on the user story by answering the question of which bets to focus on and additional context made available at their fingertips. As of December 13, 2026, the agents’ 189 graded picks went 104–85, −$8.52 per $100 (95% range −$21.91 to +$4.87) and the CLV was +0.9 point and 63% beat the close. Interestingly, the Market Agent went 62–32 (93% beat the close) but was −$9.00 per $100. For our baselines, the random side recorded −$1.67 per $100 and always selecting the favorite came in at −$13.77 per $100. Obviously, a couple weeks of data can’t prove a profit but it would be exciting to see how these results hold up over a longer run.

## 4. Token cost

The Price, Market, Logic, Props and Pick'em Agents and the Risk Manager and Referee are code so they use no tokens. Gemini 3.8 Flash is $0.75 per million input tokens and $3.75 per million output. Each card we generate with the trend data included costs about $0.006. The Forecaster Agent uses about $0.013 per game and each Ask question costs about $0.0025 per question. The total token cost from 12/4 to 12/13 is about $16.

## 5. Metrics

When scaling this project to many users, the Odds API credits is a limitation as they are behind a paywall. We will also need to monitor tokens and ensure the data is fresh and check any collector failures. Up-to-date information is of high priority considering the nature of shifting lines and the number of games. It will be important to note the number of candidates each agent contributes and see whether agents can be fine-tuned or if other models should be incorporated into the platform. At scale, we would need to continue to track CLV, ROI, and product metrics (number of passed, saved, and mock bets) to better understand our users and usage. Finally, preserving the integrity of the information displayed and ensuring no unsupported claims make it through to the card will be key.

## 6. Risks

What I was least sure about was what edges would be identified and ultimately surfaced considering our agents’ scrutiny and sportsbooks fees. As of December 13, 2026, of almost 20,000 candidates, only 736 made it past our checks. Before going into this project, we questioned whether an LLM can compete with the market as well, captured by the Forecaster Agent. The result was that it was slightly less accurate and its picks lost money, but a larger sample size is necessary for more definitive results.
