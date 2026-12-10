// How it works: the strategies in plain words, the research behind them, and the honest caveats.
export function render(view) {
  view.innerHTML = `<div class="page prose">
    <h1>How it works</h1>
    <p class="lede">A team of agents looks for bets priced out of line with the rest of the market. A referee grades every pick after the game. It's paper betting only. Nothing here places a real bet.</p>

    <h2>1. Collect prices</h2>
    <p>A scheduled job records about ten sportsbooks' prices at 11 am, 3 pm and 6 pm Eastern for today's and tomorrow's games, and again just before each start. Player props are recorded once ahead of time (the evening before or that morning) and again 3 hours before the start. Kalshi is recorded every 5 minutes. Opening the app never fetches prices. You see the newest recorded ones, with their age.</p>

    <h2>2. Find a fair chance</h2>
    <p>Every sportsbook builds a cut into its prices. We remove each book's cut and average the books. That's the "fair chance". Pinnacle and the offshore books count here because their prices are often the sharpest. Kalshi never does.</p>

    <h2>3. Six scouts look for an edge</h2>
    <p>Each scout hunts a different kind of mispriced bet. They run side by side on every new set of prices.</p>
    <dl class="scouts">
      <dt>Price scout</dt>
      <dd>One book pays more than the fair chance says it should. This is the best-supported idea: a 10-year backtest and real bets both made a small profit, until the books limited the accounts (<a href="https://arxiv.org/pdf/1710.02824" target="_blank" rel="noopener">Kaunitz and others, 2017</a>).</dd>
      <dt>Market scout</dt>
      <dd>Kalshi lists a ladder of lines for each game ("wins by over 1.5", "over 3.5" and so on). We price the lines the books don't offer with a bell curve around their main line, fee included, and only buy at 50¢ and up. Cheap Kalshi long shots lose most of the money put in (<a href="https://www.ucd.ie/economics/t4media/WP2025_19.pdf" target="_blank" rel="noopener">Bürgi, Deng and Whelan, 2025</a>).</dd>
      <dt>Props scout</dt>
      <dd>The same idea for player ladders ("Jayson Tatum: 25+ points"). A curve for each player is fitted to the books' over/unders and only used between their lines. Kalshi's own settlement grades the picks.</dd>
      <dt>Pick'em scout</dt>
      <dd>A PrizePicks 2-pick pays 3x when both picks hit, so each pick needs a 57.7% chance. The scout prices every pick from the books' lines for the same player and stat, and logs a pair only if it's worth $4 or more per $100. Goblins and demons are priced too, but never logged, because their payouts are set in the app and no data feed has them. In the feed's PrizePicks view you can build your own lineup of 2 to 6 picks and see what it's worth.</dd>
      <dt>Logic scout</dt>
      <dd>Kalshi prices that contradict each other, like "wins by over 5.5" priced above "wins by over 3.5". If the gap beats the fees, buying both sides pays at least $1 for less than $1. Traders took about $40 million this way on Polymarket (<a href="https://arxiv.org/abs/2508.03474" target="_blank" rel="noopener">Saguillo and others, 2025</a>). Ours had found four by Dec 6, all in college games, worth about $1.50 in all.</dd>
      <dt>Forecaster</dt>
      <dd>A language model's own forecast from team stats and injury news, without seeing the odds. The best models about tie the market at best (<a href="https://arxiv.org/html/2510.17638v2" target="_blank" rel="noopener">Prophet Arena, 2025</a>), so it needs a bigger edge, and every forecast is graded against the market.</dd>
    </dl>

    <h2>4. Check the risks</h2>
    <p>A risk manager in plain code keeps a pick only if:</p>
    <ul>
      <li>The edge is $2 to $12 per $100 ($4 for the Forecaster). Bigger usually means bad data.</li>
      <li>At least 4 books set the fair chance, the price is under 30 minutes old, and the game is 30+ minutes away.</li>
      <li>It isn't a long shot (fair chance 10% or more) and it's at a US-regulated book or Kalshi.</li>
      <li>It's the only pick on its Kalshi ladder, since those lines move together.</li>
    </ul>
    <p>The paper stake is a quarter of the Kelly stake, capped at 2% of a $1,000 paper bankroll.</p>

    <h2>5. Log it, then grade it</h2>
    <p>Every pick goes into an append-only ledger before the game, whether or not anyone bets it. Each entry carries a fingerprint of the one before, so changing an old pick would show. After the game the referee (code, not a language model) records the result, the profit and the closing line value: whether we beat the last price before the start. That's the standard early sign of a real edge, but not proof (<a href="https://www.karlwhelan.com/?p=2595" target="_blank" rel="noopener">Whelan</a>).</p>

    <h2>6. Write the card</h2>
    <ul>
      <li>"Past games" on the front is code only. It measures the team's or player's recent games against the card's own line. Player stats come from Kalshi's settlements (NBA) and nflverse (NFL).</li>
      <li>A trend agent writes a database query and a sentence with blanks. Code runs the query, fills the blanks and checks it again. Tap "How we got this" to see it.</li>
      <li>An advocate argues for the bet, a skeptic against it, and an editor trims both. Code drops any point whose numbers aren't in the facts it cites.</li>
    </ul>

    <h2>7. Ask about the record</h2>
    <p>Ask turns a question into one read-only database query over the ledger, the baselines, game results and your own bets, never anyone else's. You see the query, and code checks every number in the answer against its result.</p>

    <h2>Mock bets</h2>
    <p>Any card can be mock-bet with play money at the newest recorded price. If the price changed since you looked, we ask again. The same referee grades your bets.</p>

    <h2>Honest caveats</h2>
    <ul>
      <li>The books' prices are usually efficient, so most cards show a small expected loss. That's their cut.</li>
      <li>A few weeks of picks can't prove an edge. Expect wide error bars.</li>
      <li>Every fair chance is an estimate. Ladder and prop lines come from a bell-curve model, and real stats have longer tails.</li>
      <li>Until Dec 6 the props model saw edges that weren't there. Its 41 earlier picks stay in the ledger, shown apart on the Scoreboard.</li>
      <li>The Forecaster's web search can surface the betting line, so it isn't strictly blind to the market.</li>
      <li>Books limit winning accounts, and PrizePicks' payouts vary by state. A paper edge may not be bettable.</li>
    </ul>

    <h2>Play safe</h2>
    <p>Paper bets only. 21+. If gambling stops being fun, call <a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>.</p>
  </div>`;
}
