// How it works: the strategies in plain words, the research behind them, and the honest caveats.
export function render(view) {
  view.innerHTML = `<div class="page prose">
    <h1>How it works</h1>
    <p class="lede">A team of agents looks for bets where the price looks wrong. A referee grades every pick after the game. It's paper betting only. Nothing here places a real bet.</p>

    <h2>1. Collect prices</h2>
    <p>A scheduled job records prices from about ten sportsbooks at 11 am, 3 pm and 6 pm Eastern, and again just before each game. It records Kalshi prices every 5 minutes. Opening the app never fetches new prices. You see the newest recorded ones, with their age.</p>

    <h2>2. Find a fair chance</h2>
    <p>Every sportsbook builds a cut into its prices. For each book we remove that cut, then average the books. That average is the "fair chance". Pinnacle and the offshore books count here, because their prices are often the sharpest. Kalshi is never in the average.</p>

    <h2>3. Look for outliers</h2>
    <p>The price scout looks for one book whose price pays more than the fair chance says it should. This is the strongest idea in the research. A 10-year backtest of this rule found a small profit, and so did real bets, until the books limited the accounts (<a href="https://arxiv.org/pdf/1710.02824" target="_blank" rel="noopener">Kaunitz and others, 2017</a>).</p>
    <p>On Kalshi we add the exact trading fee to the price first. The fee is highest near 50¢. Research on Kalshi found that very cheap contracts lose most of the money put in (<a href="https://www.ucd.ie/economics/t4media/WP2025_19.pdf" target="_blank" rel="noopener">Bürgi, Deng and Whelan, 2025</a>).</p>

    <h2>4. Check the risks</h2>
    <p>A risk manager written in plain code keeps a pick only if all of these hold:</p>
    <ul>
      <li>The edge is at least $2 per $100, and not so big that it looks like a data error (over $12).</li>
      <li>At least 4 books agree on the fair chance.</li>
      <li>The price is less than 30 minutes old, and the game is at least 30 minutes away.</li>
      <li>The bet isn't a long shot (fair chance at least 10%).</li>
      <li>It's at a US-regulated book or Kalshi, with enough Kalshi contracts on offer.</li>
    </ul>
    <p>The suggested paper stake is a quarter of the Kelly stake, capped at 2% of a $1,000 paper bankroll.</p>

    <h2>5. Lock the pick in the ledger</h2>
    <p>Every pick that passes goes into an append-only ledger before the game starts, whether or not anyone bets it. Each entry carries a fingerprint (a SHA-256 hash) of the one before it. Changing or deleting an old pick would break the chain, so it would show.</p>

    <h2>6. Grade it</h2>
    <p>After the final score, the referee (code, not a language model) grades each pick. It records the result, the profit, and the closing line value: whether the price we took beat the last price before the game. Closing line value is the standard early signal of a real edge, but it isn't proof (<a href="https://www.karlwhelan.com/?p=2595" target="_blank" rel="noopener">Whelan</a>).</p>

    <h2>Mock bets</h2>
    <p>Any card can be mock-bet with play money. We record the newest price at the book you choose. If it changed since you looked, we show the new price and ask again. The same referee grades your bets after the game.</p>

    <h2>Honest caveats</h2>
    <ul>
      <li>Most of the time the books' prices are efficient, so most cards show a small expected loss. That's the books' cut, shown honestly.</li>
      <li>A week of picks is far too few to prove an edge. Expect wide error bars.</li>
      <li>Expected value assumes the fair chance is right. It's an estimate.</li>
      <li>Books limit winning accounts. A paper edge may not be bettable in real life.</li>
    </ul>

    <h2>Play safe</h2>
    <p>Paper bets only. 21+. If gambling stops being fun, call <a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>.</p>
  </div>`;
}
