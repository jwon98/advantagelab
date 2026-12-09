// How it works: the strategies in plain words, the research behind them, and the honest caveats.
export function render(view) {
  view.innerHTML = `<div class="page prose">
    <h1>How it works</h1>
    <p class="lede">A team of agents looks for bets where the price looks wrong. A referee grades every pick after the game. It's paper betting only. Nothing here places a real bet.</p>

    <h2>1. Collect prices</h2>
    <p>A scheduled job records prices from about ten sportsbooks at 11 am, 3 pm and 6 pm Eastern, and again just before each game. Player prop prices are recorded about 3 hours before each start, plus a morning pull around 11 am Eastern that only fills the feed and the PrizePicks tab. No scout picks from the morning pull. It records Kalshi prices every 5 minutes. Opening the app never fetches new prices. You see the newest recorded ones, with their age.</p>

    <h2>2. Find a fair chance</h2>
    <p>Every sportsbook builds a cut into its prices. For each book we remove that cut, then average the books. That average is the "fair chance". Pinnacle and the offshore books count here, because their prices are often the sharpest. Kalshi is never in the average.</p>

    <h2>3. Look for outliers</h2>
    <p>The price scout looks for one book whose price pays more than the fair chance says it should. This is the strongest idea in the research. A 10-year backtest of this rule found a small profit, and so did real bets, until the books limited the accounts (<a href="https://arxiv.org/pdf/1710.02824" target="_blank" rel="noopener">Kaunitz and others, 2017</a>).</p>
    <p>On Kalshi we add the exact trading fee to the price first. The fee is highest near 50¢. Research on Kalshi found that very cheap contracts lose most of the money put in, while contracts bought at 50¢ and up did slightly better than break-even (<a href="https://www.ucd.ie/economics/t4media/WP2025_19.pdf" target="_blank" rel="noopener">Bürgi, Deng and Whelan, 2025</a>).</p>
    <p>The market scout uses that. Kalshi lists a whole ladder of lines for each game, like "wins by over 1.5", "over 3.5" and so on. Sportsbooks only price the main line, so we estimate the rest with a simple model: the final margin is spread out around the books' main line in a bell curve. For the NFL we measured how wide that curve is from past games. For the NBA we use a typical value for now. The scout only buys the expensive side of a rung, never the cheap long shot.</p>
    <p>The props scout does the same for players. Kalshi lists a ladder for each player, like "Jayson Tatum: 25+ points", "30+" and so on. The sportsbooks list an over/under for the same player, and one book lists a ladder of its own. From those lines we fit a bell curve for each player's stat and read off a fair chance for each Kalshi line. The curve only fills in between the lines the books offer. Far outside them a bell curve is a guess, because one long catch or a blowout can swing a stat. People often say props are priced less carefully than game lines. That's an untested claim, so the props scout is here to test it. Its picks are on Kalshi only, and Kalshi's own settlement grades them. Names are matched across Kalshi and the sportsbooks by code, and a name that doesn't match is skipped, never guessed.</p>
    <p>The pick'em scout looks at PrizePicks. PrizePicks has no odds. Every standard pick pays the same: a 2-pick entry pays 3x if both picks hit. So each pick needs a 57.7% chance (3 × 57.7% × 57.7% = 1), and two 50/50 picks lose $25 of every $100. The scout prices every PrizePicks pick with the sportsbooks' own over/under lines for the same player, stat and line. It pairs picks from different games, so their chances multiply, and logs an entry only when both clear 55% and the pair is worth at least $4 per $100. Kalshi's settled player markets report each player's final stat, so the referee grades every pick exactly, by PrizePicks' rules: a player who doesn't play refunds the entry, and a hit plus a tie pays 1.5x. In a first check on Dec 5 (two NBA games, 102 picks), PrizePicks' lines sat on or within a point of the books' main lines, and no pick reached 57.7%. The best was 56.3%. The PrizePicks tab shows every line priced this way and the best pairs right now, even when none clears the bar.</p>
    <p>PrizePicks also offers goblins and demons: lines away from the standard one, "More" only. A goblin is easier and pays less, a demon is harder and pays more, and PrizePicks sets each payout in its app. No data feed has those payouts, so we don't guess them. For NBA games we also record the sportsbooks' alternate lines (for example 15+, 20+ and 25+ points), price each goblin and demon from at least two books, and show what a pair needs to pay to break even: 1 divided by the chance both hit. Type the payout the app shows into the builder and it tells you what the pair is worth. These aren't scouted or logged, because the payout isn't known.</p>
    <p>The logic scout looks for Kalshi prices that contradict each other. "Wins by over 5.5" can never be worth more than "wins by over 3.5", because the first can't happen without the second. If the prices say otherwise by more than the fees, buying both sides pays at least $1 for less than $1. A study found traders took about $40 million this way on Polymarket (<a href="https://arxiv.org/abs/2508.03474" target="_blank" rel="noopener">Saguillo and others, 2025</a>). Every 30 minutes it checks tens of thousands of linked pairs, including player props, NHL and college games. The first sweep, on Dec 4, found none after fees. By Dec 6 it had found four, all in college games, where "Team wins" plus "not by more than 1.5" cost a little under $1. A 1-point win pays both. Each was worth under 2 cents per dollar, about $1.50 in all. NBA and NFL prices never crossed after the fees. The Scoreboard shows the running tally.</p>
    <p>The Forecaster is the one scout that asks a language model who wins. Code gives it a sheet of team stats, a web search adds injury news, and it never sees the odds. It writes down the home team's chance, the expected margin and total, and its reasons. Each forecast goes into the ledger before the game. Research found that the best models about tie the market at best, and lose close to the start, when markets react to news faster (<a href="https://arxiv.org/html/2510.17638v2" target="_blank" rel="noopener">Prophet Arena, 2025</a>). So we treat it as an experiment, ask it for a bigger edge than the other scouts, and grade every forecast against the market on the Scoreboard.</p>

    <h2>4. Check the risks</h2>
    <p>A risk manager written in plain code keeps a pick only if all of these hold:</p>
    <ul>
      <li>The edge is at least $2 per $100 ($4 for the Forecaster), and not so big that it looks like a data error (over $12).</li>
      <li>At least 4 books agree on the fair chance.</li>
      <li>The price is less than 30 minutes old, and the game is at least 30 minutes away.</li>
      <li>The bet isn't a long shot (fair chance at least 10%).</li>
      <li>It's at a US-regulated book or Kalshi, with enough Kalshi contracts on offer.</li>
      <li>Only one line per Kalshi ladder (one per game and bet type, or per player and stat), since the lines of one ladder rise and fall together.</li>
    </ul>
    <p>The suggested paper stake is a quarter of the Kelly stake, capped at 2% of a $1,000 paper bankroll.</p>

    <h2>5. Log the pick in the ledger</h2>
    <p>Every pick that passes goes into an append-only ledger before the game starts, whether or not anyone bets it. Each entry carries a fingerprint (a SHA-256 hash) of the one before it. Changing or deleting an old pick would break the chain, so it would show.</p>

    <h2>6. Grade it</h2>
    <p>After the final score, the referee (code, not a language model) grades each pick. It records the result, the profit, and the closing line value: whether the price we took beat the last price before the game. Closing line value is the standard early signal of a real edge, but it isn't proof (<a href="https://www.karlwhelan.com/?p=2595" target="_blank" rel="noopener">Whelan</a>).</p>

    <h2>7. Write the card</h2>
    <p>Language-model agents write the words on each card. They never write numbers on their own.</p>
    <ul>
      <li>A trend agent writes a database query over past results and a sentence with blanks. Code runs the query, fills the blanks and runs it again to check. Tap "How we got this" to see the query.</li>
      <li>An advocate argues for the bet, a skeptic argues against it, and an editor trims both. Each point has to cite facts that code computed.</li>
      <li>Code drops any point with a number that isn't in the facts it cites, and any point that calls a bet a sure thing.</li>
      <li>"Past games" on the front of a card is code only, no language model. It measures the team's or player's recent games against the card's own line. Player games come from Kalshi's settled player stats (NBA) and nflverse (NFL). It's context, not a prediction.</li>
      <li>A card only shows trends for its own bet type. For game totals, code checks which way a trend points, so "went under in 7 of 21 games" can't be offered as a reason to bet the Under.</li>
    </ul>

    <h2>8. Ask about the record</h2>
    <p>The Ask tab turns a plain-English question into one database query over the ledger, the baselines, past game results and your own bets. Code checks that the query only reads, runs it on a database that holds your bets and nobody else's, and shows you the query. A short answer is written from the result, and code checks every number in it against the result.</p>

    <h2>Mock bets</h2>
    <p>Any card can be mock-bet with play money. We record the newest price at the book you choose. If it changed since you looked, we show the new price and ask again. The same referee grades your bets after the game. A 2-pick card becomes a mock entry, placed only if both picks are still at the same line.</p>

    <h2>Honest caveats</h2>
    <ul>
      <li>Most of the time the books' prices are efficient, so most cards show a small expected loss. That's the books' cut, shown honestly.</li>
      <li>A week of picks is far too few to prove an edge. Expect wide error bars.</li>
      <li>Expected value assumes the fair chance is right. It's an estimate. For Kalshi's ladder lines it comes from a model, and for the NBA that model's width is a typical value, not yet measured on our own games.</li>
      <li>The Forecaster's web search may turn up an article that mentions the betting line, so it isn't strictly blind to the market.</li>
      <li>Player prop fair chances come from a bell-curve model fitted to the sportsbooks' lines. Real stats have long tails, so the model is only used near the books' own lines.</li>
      <li>The props model had a flaw until Dec 6. For players with only one or two lines, it guessed a spread that was too narrow, so it saw edges that weren't there. The 41 picks it made before the fix stay in the ledger. The Scoreboard shows them apart from the fixed model's picks, in its own section.</li>
      <li>Books limit winning accounts. A paper edge may not be bettable in real life.</li>
      <li>Pick'em math treats picks in different games as independent. That's close to true, but not exact. PrizePicks' payouts can also differ by state and promotion. We always use the standard 3x.</li>
    </ul>

    <h2>Play safe</h2>
    <p>Paper bets only. 21+. If gambling stops being fun, call <a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>.</p>
  </div>`;
}
