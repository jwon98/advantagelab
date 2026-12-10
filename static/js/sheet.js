// Bottom sheets, toast, and the "?" explanations. Sheets stack: an explanation opened from inside a sheet sits on
// top of it, and closing it goes back to the sheet below. Esc or a tap on the backdrop closes the top sheet.
const stack = [];

function onKey(e) { if (e.key === "Escape" && stack.length) { e.stopPropagation(); closeSheet(); } }

export function openSheet(html, { label = "Dialog", onClose, stacked = false, wide = false } = {}) {
  if (!stacked) closeAllSheets();
  const root = document.getElementById("sheet-root");
  const back = document.createElement("div");
  back.className = "sheet-backdrop";
  back.innerHTML = `<div class="sheet${wide ? " wide" : ""}" role="dialog" aria-modal="true" aria-label="${label}"><div class="grab" aria-hidden="true"></div>${html}</div>`;
  const opener = document.activeElement;
  const sheet = back.firstElementChild;
  sheet.tabIndex = -1;
  back.addEventListener("click", (e) => { if (e.target === back) closeSheet(); });
  if (!stack.length) document.addEventListener("keydown", onKey, true);
  root.appendChild(back);
  stack.push({ back, onClose, opener });
  const first = sheet.querySelector("input, button:not(.q), [href]");
  (first || sheet).focus({ preventScroll: true });
  return sheet;
}

// Close the top sheet.
export function closeSheet() {
  const top = stack.pop();
  if (!top) return;
  if (!stack.length) document.removeEventListener("keydown", onKey, true);
  top.back.remove();
  if (top.opener && top.opener.focus && document.contains(top.opener)) top.opener.focus({ preventScroll: true });
  if (top.onClose) top.onClose();
}

export function closeAllSheets() {
  while (stack.length) closeSheet();
}

export const sheetOpen = () => stack.length > 0;

let toastTimer = null;
export function toast(message, action) {
  const el = document.getElementById("toast");
  el.innerHTML = "";
  const span = document.createElement("span");
  span.textContent = message;
  el.appendChild(span);
  if (action) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = action.label;
    b.addEventListener("click", () => { el.hidden = true; action.run(); });
    el.appendChild(b);
  }
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, action ? 6000 : 3500);
}

const GLOSSARY = {
  ev: ["Expected value", "What a bet makes or loses on average, per $100, if the fair chance is right. +$4 per $100 means that over many bets like this you'd expect to make about $4 for every $100 bet. It's an average, not a promise. Any single bet still wins or loses."],
  fair: ["Fair chance", "Our estimate of the real chance. Each sportsbook builds a cut into its prices, so we remove each book's cut and average the books. Pinnacle and the offshore books count here too. Kalshi is never part of this average."],
  implied: ["Chance the price implies", "The chance you'd need for this price to break even. If it's higher than the fair chance, the bet loses money on average."],
  best: ["Best price card", "No agent found an edge on this game. This card shows the best price at your books, and what it's worth on average. That's usually a small loss: the books' cut. You can still mock-bet it to see how it would turn out."],
  props: ["Player prop", "Kalshi lists a ladder for each player, like \"25+ points\". The sportsbooks list an over/under for the same player. The props scout turns the books' lines into a fair chance for each Kalshi line, and flags Kalshi prices that pay more than that. Kalshi settles the contract after the game, and the referee grades the pick from that."],
  abovemin: ["Above your minimum", "No agent logged this bet, but its best price at your books is worth at least the minimum edge you set, by the same fair chance every card uses. The agents only log a pick at $2 or more per $100, and only after more checks: enough books behind the fair chance, a fresh price, time before the start. So treat this as a lead, not a pick. Edges over $12 per $100 never get this label, because they're almost always a stale price or news the books already know."],
  edgecard: ["Edge found", "An agent found a price that pays more than the fair chance says it should. The pick was logged with a timestamp before the game started. It will be graded after the game whether or not anyone bets it."],
  ledger: ["Ledger check", "Every pick goes into a ledger before its game starts. Each entry stores a fingerprint (a SHA-256 hash) of its own contents plus the fingerprint of the entry before it. This page recomputes every fingerprint each time it loads. If anyone changed or deleted an old pick, or added one after the fact, the chain would break here."],
  range: ["95% range", "With few bets, luck moves the average a lot. The range shows where the true average plausibly sits: if we could repeat this many times, about 95 of 100 ranges built this way would contain it. It's a normal approximation, so treat it as rough when there are only a few bets."],
  clv: ["Closing line value", "How the price we took compares with the fair chance just before the game started, per $100. Prices move toward the truth as game time nears, so beating the closing line is the standard early sign of a real edge. It isn't proof: research has found bettors with positive closing line value who still lost money."],
  brier: ["Brier score", "A score for probability forecasts: the average of (chance given − what happened)², where what happened is 1 or 0. Saying 50% every time scores 0.250. Lower is better."],
  logic: ["Logic scout", "Some Kalshi markets are tied together. If a team wins by over 5.5 points, it also wins by over 3.5, so \"over 5.5\" can never be worth more. If the prices say otherwise, buying YES on the easier line and NO on the harder one pays at least $1 whatever happens. This scout checks three kinds of links: a line and a harder line (spreads, totals and player props), \"wins\" against \"wins by more\", and the two teams' \"wins\" markets in sports without ties. It counts Kalshi's fee on both contracts. Any pair that still pays more than it costs goes into the ledger before the markets close. It's code, not a language model."],
  forecaster: ["The Forecaster", "The one scout that asks a language model who wins. Code gives it a sheet of team stats, and a web search adds injury news. It never sees the odds, so its chance is its own. It writes down the home team's chance, the expected margin and total, and its reasons, and code checks every number in them. Each forecast goes into the ledger before the game, next to the sportsbooks' view at that moment. Research says models about tie the market at best, so it has to beat the price by more ($4 per $100) before it becomes a pick. The Scoreboard grades every forecast against the market."],
  ask: ["How Ask works", "A language model turns your question into one SQL query. Code checks that it only reads (one SELECT, no files, no network) and runs it with a time limit on a database built just for you: the shared ledger, baselines and game results, plus your own bets and swipes and nobody else's. If the query fails, the model sees the error and tries once more, thinking harder. Then it writes a short answer from the result, and code checks that every number in it is in the result. If one isn't, the answer is dropped and you see the result alone."],
  pickem: ["PrizePicks 2-pick", "PrizePicks has no odds. Every standard pick pays the same: a 2-pick Power Play pays 3x your entry if both picks hit, and nothing otherwise. So the only question is how likely each pick is, and the sportsbooks answer it. Their over and under prices for the same player, stat and line, with each book's cut removed, give a fair chance for each pick. The pick'em agent pairs picks from different games, so their chances multiply. It logs an entry only when both picks clear the break-even by enough. Most nights PrizePicks' lines sit close to the books', so the best pair on the board still loses a little on average. The feed's PrizePicks view shows that number."],
  propsfix: ["What was wrong with the props model", "Most players don't have a full ladder of lines at the sportsbooks, only one or two. For those, the model has to guess how widely a stat swings from game to game. The first model borrowed that from other players as a fixed share of the average. That's too narrow for small numbers: a player who averages 4 assists varies more, relative to 4, than one who averages 25 points varies relative to 25. A too-narrow spread made lines away from the average look more certain than they were, so the model saw edges the books didn't. The fix scales the spread with the square root of the average, the way counts behave. It also refuses a price whenever the model and a sportsbook pricing the exact line disagree by more than 5 points. On 11 lines the books did price, the average miss fell from 9.3 points to 1.5."],
  breakeven: ["Why each pick needs 57.7%", "A 2-pick Power Play pays 3x if both picks hit. With two equally likely picks, the entry breaks even when 3 × chance × chance = 1, so each pick needs the square root of 1/3, or 57.7%. A 50/50 pick is far short: two of them hit together 25% of the time, which loses $25 of every $100. A whole-number line can land exactly on the number, and then PrizePicks pays half, so a tie counts as half a hit here."],
  moneyline: ["Moneyline", "A bet on who wins the game, nothing else. The price says what you win: +150 wins $150 on a $100 bet, and −150 means you bet $150 to win $100."],
  spread: ["Spread", "A bet with a head start. \"Knicks −4.5\" wins only if the Knicks win by 5 or more. \"Celtics +4.5\" wins if the Celtics win, or lose by 4 or fewer. The spread is set so both sides are close to a coin flip."],
  total: ["Total (over/under)", "A bet on the two teams' combined points. \"Over 221.5\" wins if they score 222 or more together. Who wins doesn't matter."],
  american: ["American odds", "How US sportsbooks write prices. A plus number is what a $100 bet wins: +120 wins $120. A minus number is what you bet to win $100: −150 means bet $150 to win $100. When a bet wins, you also get your stake back."],
  vig: ["The books' cut", "A sportsbook prices both sides so their chances add up to a bit more than 100%, often 104 to 105%. The extra is its cut, also called the vig or juice. Books differ, so shopping for the best price is the simplest way to lose less."],
  chancelose: ["Chance this loses", "One minus the fair chance. Even a bet with a real edge loses often. A bet worth +$4 per $100 at even money still loses about 48 times in 100."],
  stake: ["Paper stake", "A suggested size for this bet on a $1,000 play-money bankroll. It uses a quarter of the Kelly formula, which sizes a bet by how big its edge is, and it's capped at 2% of the bankroll. It's smaller than full Kelly on purpose, because the edge is an estimate."],
  checked: ["Odds checked", "When we last recorded this price. Prices are recorded on a schedule, not live, so the real price may have moved since. Opening the app never fetches new prices."],
  edgegone: ["Edge gone", "An agent logged this as a pick, but the price has moved since. At today's price it's no longer worth more than it costs. The pick still counts on the Scoreboard, at the price it was logged."],
  linemove: ["Line movement", "Prices change as money and news come in. Each point is one of our scheduled price checks. When the fair chance sits above the chance the price needs, the bet is worth more than it costs. Prices tend to move toward the truth as the game nears."],
  kalshi: ["Kalshi", "A US exchange where you buy contracts that pay $1 if something happens, like \"Knicks win\". A 60¢ price means a 60% chance. Kalshi charges a fee on each trade, highest near 50¢. Every Kalshi price in this app includes that fee."],
  ats: ["Against the spread", "Whether a team beat the closing spread. It covered if it won by more than the spread, or lost by less than its head start. Over/under is the same idea for the total points. Records like these are context, not a prediction."],
  push: ["Push", "A tie with the line, like a 4-point win on a −4 spread. The stake comes back, and nothing is won or lost."],
  roi: ["Profit per $100 bet", "What betting $100 on each pick would have made or lost, on average. −$5 means you'd have lost $5 for every $100 bet, so after 10 bets of $100 you'd be down about $50. Wins pay at the price that was taken. Voided bets don't count."],
  expprofit: ["Expected profit", "What your settled bets were worth on average when you placed them, using the fair chance. Over a few bets, luck swamps it. If results stay far from it over hundreds of bets, the fair chance was off."],
  power: ["Power Play", "PrizePicks' all-or-nothing entry: every pick has to hit. The standard payouts are 3x your entry for 2 picks, 6x for 3, 10x for 4, 20x for 5 and 37.5x for 6. A tie, or a player who doesn't play, takes that pick out and the lineup is paid as a smaller one. Goblins and demons change the payout, and PrizePicks shows it in its app."],
  flex: ["Flex", "A PrizePicks entry that pays less when everything hits but still pays something if one pick misses. We price a 2-pick Flex at 2x for both and 0.5x for one, for comparison. Payouts vary by state and promotion."],
  coinflip: ["Two coin flips", "Two 50/50 picks both hit 25% of the time. At 3x, that returns $75 of every $100: a $25 loss. It's the baseline every pair here is measured against."],
  sources: ["Where the news comes from", "The Forecaster runs a Google search before it forecasts a game and writes down what it found. These are the pages that search used. Code doesn't check the news, so treat it as a lead and check the team's own injury report."],
  snapshot: ["Past games", "This card's exact bet, measured against games that already happened: a player's stat in each game against this line, or a team's margin against this spread, or the combined score against this total. Green means the bet would have won that game, gray that it would have lost. Player games come from Kalshi's settled player markets (NBA) and nflverse (NFL), team games from our results table. Past games are context, not a prediction. The sportsbooks see the same history, so the price usually already reflects it."],
  sd: ["Game to game spread", "How much this player's number moves from game to game (the standard deviation). About two games in three land within this distance of the season average. A big spread means a line near the average is close to a coin flip."],
  goblins: ["Goblins and demons", "PrizePicks also offers lines away from its standard one, and you can only pick \"More\" on them. A goblin (green) is an easier, lower line and pays less. A demon (red) is a harder, higher line and pays more. PrizePicks sets the payout pick by pick in its app, and no data feed has it. So we give each line's chance from the sportsbooks' own lines. A lineup is worth playing only if PrizePicks pays more than 1 divided by the chance all its picks hit. If it hits 40% of the time, it needs to pay more than 2.5x."],
  mock: ["Mock bet", "A play-money bet. Nothing is placed anywhere and no money moves. We record the price you confirmed and grade it after the game, so you can see how it would have turned out."],
};

export function explain(key) {
  const [title, text] = GLOSSARY[key] || ["", ""];
  const sheet = openSheet(`<h2>${title}</h2><p class="prose">${text}</p><div class="actions"><button class="btn" type="button" data-close>Got it</button></div>`,
    { label: title, stacked: true });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
}
