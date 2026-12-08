// Bottom sheet (one at a time), toast, and the "?" explanations. Esc or a tap on the backdrop closes a sheet.
let current = null;

export function openSheet(html, { label = "Dialog", onClose } = {}) {
  closeSheet();
  const root = document.getElementById("sheet-root");
  const back = document.createElement("div");
  back.className = "sheet-backdrop";
  back.innerHTML = `<div class="sheet" role="dialog" aria-modal="true" aria-label="${label}"><div class="grab" aria-hidden="true"></div>${html}</div>`;
  const opener = document.activeElement;
  const sheet = back.firstElementChild;
  sheet.tabIndex = -1;
  back.addEventListener("click", (e) => { if (e.target === back) closeSheet(); });
  const onKey = (e) => { if (e.key === "Escape") closeSheet(); };
  document.addEventListener("keydown", onKey);
  root.appendChild(back);
  current = { back, onClose, opener, onKey };
  const first = sheet.querySelector("input, button:not(.q), [href]");
  (first || sheet).focus({ preventScroll: true });
  return sheet;
}

export function closeSheet() {
  if (!current) return;
  const { back, onClose, opener, onKey } = current;
  current = null;
  document.removeEventListener("keydown", onKey);
  back.remove();
  if (opener && opener.focus && document.contains(opener)) opener.focus({ preventScroll: true });
  if (onClose) onClose();
}

export const sheetOpen = () => current !== null;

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
  pickem: ["PrizePicks 2-pick", "PrizePicks has no odds. Every standard pick pays the same: a 2-pick Power Play pays 3x your entry if both picks hit, and nothing otherwise. So the only question is how likely each pick is, and the sportsbooks answer it. Their over and under prices for the same player, stat and line, with each book's cut removed, give a fair chance for each pick. The pick'em agent pairs picks from different games, so their chances multiply. It logs an entry only when both picks clear the break-even by enough. Most nights PrizePicks' lines sit close to the books', so the best pair on the board still loses a little on average. The PrizePicks tab shows that number."],
  propsfix: ["What was wrong with the props model", "Most players don't have a full ladder of lines at the sportsbooks, only one or two. For those, the model has to guess how widely a stat swings from game to game. The first model borrowed that from other players as a fixed share of the average. That's too narrow for small numbers: a player who averages 4 assists varies more, relative to 4, than one who averages 25 points varies relative to 25. A too-narrow spread made lines away from the average look more certain than they were, so the model saw edges the books didn't. The fix scales the spread with the square root of the average, the way counts behave. It also refuses a price whenever the model and a sportsbook pricing the exact line disagree by more than 5 points. On 11 lines the books did price, the average miss fell from 9.3 points to 1.5."],
  breakeven: ["Why each pick needs 57.7%", "A 2-pick Power Play pays 3x if both picks hit. With two equally likely picks, the entry breaks even when 3 × chance × chance = 1, so each pick needs the square root of 1/3, or 57.7%. A 50/50 pick is far short: two of them hit together 25% of the time, which loses $25 of every $100. A whole-number line can land exactly on the number, and then PrizePicks pays half, so a tie counts as half a hit here."],
  mock: ["Mock bet", "A play-money bet. Nothing is placed anywhere and no money moves. We record the price you confirmed and grade it after the game, so you can see how it would have turned out."],
};

export function explain(key) {
  const [title, text] = GLOSSARY[key] || ["", ""];
  const sheet = openSheet(`<h2>${title}</h2><p class="prose">${text}</p><div class="actions"><button class="btn" type="button" data-close>Got it</button></div>`,
    { label: title });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
}
