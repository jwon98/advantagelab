# Hill-climbing: eight rounds, measured before and after

Moved here from DESIGN.md (which has a 1,000-word limit). Each round names what was wrong, the change, and the
result on the same data.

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

**5. The props model's reach (Dec 5).** The first run of the Props agent on real prices (one NBA game,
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
instead of 1, and the Pick'em agent's legs didn't change (their widths were fitted, not borrowed). Pick #41
stays in the ledger, because the ledger is append-only, and it will be graded like any other pick. It's the
honest record of what the agent did before the fix. One pull is a small check, so the guardrail stays on
whatever the scaling.

The fix wasn't deployed until Dec 6, and the agent kept logging in the meantime: 41 prop picks on Dec 5–6,
33 of them on a borrowed width. Re-priced with the fixed model on the same pulls they came from, 31 of the
41 fall below the +$2 minimum, and 10 would still be picks. Those 41 stay in the ledger and are graded. The
props results before the fix mostly measure the bug, not the idea, so read them that way.

The Scoreboard now keeps them apart (`advantagelab/propsfix.py`). The main chart shows the Props agent as
two rows, "first model (to Dec 6)" and the fixed agent, split at the first collector run on the fixed model
(4:10 pm ET Dec 6). A "before and after the fix" section re-prices every earlier pick with the fixed model,
on the stored pull the pick came from and at the same Kalshi price, once, and saves the verdicts to
`derived/props_refit.json`. With 40 of the 41 graded (Dec 6, evening): the 10 picks the fix keeps went 7–3,
+$17.83 per $100 (95% range −$34.04 to +$69.70). The 30 graded picks it drops went 18–12, −$1.29 per $100
(−$30.87 to +$28.29). That's the direction a real fix should show, but the ranges overlap heavily, so it
doesn't prove anything by itself. The evidence for the fix is the price check above (miss 9.3 → 1.5 points).
No props pick has been logged since the fix through Dec 6 (8 pm ET). Ask can split them too: the picks table
has a `props_model` column ('first' or 'fixed').


On Dec 10 the first props model was retired. Its 41 picks stay in the ledger (it can't be edited) and in
their own Scoreboard section, but they no longer count toward the agents' record: they came from a known bug,
not from the strategy. They went 25–16, +$0.96 per $100, about even, so leaving them out makes the record
look worse, not better (−$8.78 → −$13.27 per $100 on the Dec 10 data). `scoreboard.RETIRED` lists retired
models.

**7. Shorter card words (Dec 10).** The pros and cons on the back of a card ran up to 30 words each and
repeated the price and the break-even chance, so they were slow to skim. Change: the Editor keeps each point
to one sentence of at most 14 words with one idea, the summary to 20, and doesn't repeat a number another
point gives (CARD_VERSION 4, so every card was rewritten). Result on 4 live cards with real Gemini: every
point 14 words or fewer (mean 11.9), 0 points dropped by the number check, about the same tokens per card.
The card also stopped listing each point's cited facts under it. They're one tap away under "The facts
behind these".

**8. Ask: who played (Dec 10).** "How have the Lakers done without Luka this season?" got "we don't track
player participation". New table `player_games` (`advantagelab/participation.py`): NBA from Kalshi's settled
player markets (a stat line = played, "Confirmed DNP" = sat, no market for a player after his first game for
the team = 'not listed', likely out), NFL from nflverse snap counts. Three gold questions on made-up players
(p1–p3). First run: 1 of 3 passed. The model declined p1 without a query ("we have no record of Tomas Rios"),
because the notes told it to say so when a player isn't in the table, and it guessed instead of looking.
Change: the notes say it can't know who is in the table without querying, so a named player always gets a
query. p2's answers were right ("missed 2 games, played in 10") but its query broke the count down by status,
and the gold check wanted one number in the first row, so p2 moved to the "contains" check (re-scored, no new
model calls). Second run: pass@1, pass@3 and pass^3 all 1.00 on the 3 (`results/ask_players_2026-12-10.json`).
On real data: Lakers 16–5 with Dončić, 2–0 in the 2 games Kalshi confirmed he sat. Then all 32 gold questions
ran on the new prompt, 3 times each (`results/ask_v4_2026-12-10.json`): pass@1 0.98, pass@3 1.00,
pass^3 0.94, 0 of 86 written answers dropped. The 2 failed runs were a Gemini timeout (q05) and a right answer
in a shape the scorer doesn't accept (q13).
