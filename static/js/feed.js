// The feed: one full-height card per screen that snaps like Reels. Scroll up and down to move.
// Drag a card right to save, left to pass (the card follows the finger, 30% of the width commits).
// Buttons and keys do the same: ← pass, → save, ↑ ↓ move. Every swipe can be undone from the toast.
import { api } from "./api.js";
import { american, ago, countdown, esc, evClass, money, pct, startTime } from "./format.js";
import { openMockBet, openMockEntry } from "./mockbet.js";
import { closeSheet, explain, openSheet, sheetOpen, toast } from "./sheet.js";

const THRESHOLD = 0.3;          // share of the card width that commits a swipe
const LOCK_PX = 10;             // movement before we decide between scrolling and swiping
const MARKET_NAMES = {
  h2h: "Moneyline", spreads: "Spread", totals: "Total",
  player_points: "Player points", player_rebounds: "Player rebounds", player_assists: "Player assists",
  player_threes: "Player threes", player_points_rebounds_assists: "Player points + rebounds + assists",
  player_rush_yds: "Player rushing yards", player_reception_yds: "Player receiving yards",
  player_pass_yds: "Player passing yards", player_receptions: "Player receptions",
};
// The feed's bet-type switches. "props" covers every player prop.
const BET_TYPES = { h2h: "Moneyline", spreads: "Spread", totals: "Total", props: "Player props" };
const isProp = (c) => String(c.market || "").startsWith("player_");
const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;
const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

let state = null;   // { cards, settings, book_options, sport_options, sportsbook_prices_at }

// --- card markup ------------------------------------------------------------------------------------------

// The agents' words: a trend from the results data and one pro and one con. Every number in them was
// checked by code against the card's facts or re-run SQL. The full list is in Details.
function wordsHtml(c) {
  const w = c.writeup;
  if (!w) return "";
  const t = w.trend;
  // The link sits outside the clamped sentence, so a short screen never cuts it off.
  const trend = t ? `<div class="trend"><p class="tq"><span class="wlabel">Trend</span> ${esc(t.sentence)}</p>
      <button class="link" type="button" data-trend>How we got this</button></div>` : "";
  // On the card, skip a point that only restates the trend shown just above it (Details shows every point).
  const repeats = (p) => t && p.facts.length && p.facts.every((f) => (f.text || "").startsWith(t.sentence));
  const pro = (w.pros || []).find((p) => !repeats(p)), con = (w.cons || []).find((p) => !repeats(p));
  const pc = (p, kind) => p ? `<p class="pc ${kind}"><span class="mark" aria-hidden="true">${kind === "pro" ? "+" : "−"}</span>
      <span class="sr">${kind === "pro" ? "For:" : "Against:"}</span> ${esc(p.text)}</p>` : "";
  if (!trend && !pro && !con) return "";
  return `<div class="words">${trend}${pc(pro, "pro")}${pc(con, "con")}</div>`;
}

function trendHtml(t) {
  const cells = t.columns.map((col, i) => `<div class="row"><span class="num">${esc(col)}</span><b class="num">${esc(String(t.row[i]))}</b></div>`).join("");
  return `<h2>How we got this trend</h2>
    <p class="trend-quote">${esc(t.sentence)}</p>
    <p class="small"><b>Context, not a prediction.</b> Past results describe past games. They don't tell you what happens next, and the price may already reflect them.</p>
    <p class="section-title">The query</p>
    <pre class="sql">${esc(t.sql)}</pre>
    <p class="section-title">What it returned</p>${cells}
    <p class="tiny muted">The Trend agent (a language model) wrote this query and the sentence with blanks. Code checked that the query only reads the results table, ran it, filled the blanks from the result, ran it again to confirm the same answer, and required at least ${esc(String(t.min_n || 6))} games. The model never types a number into the sentence.</p>
    <div class="actions"><button class="btn" type="button" data-close>Close</button></div>`;
}

function pointsHtml(points, kind) {
  return points.map((p) => `<li class="pc ${kind}"><span class="mark" aria-hidden="true">${kind === "pro" ? "+" : "−"}</span><div>${esc(p.text)}
      <div class="cites">${p.facts.map((f) => `<span>${esc(f.text)}</span>`).join("")}</div></div></li>`).join("");
}

function wordsDetailsHtml(c) {
  const w = c.writeup;
  if (!w) return `<p class="section-title">What the agents said</p><p class="small muted">No write-up for this bet yet. The agents write cards after each price check, so it should appear soon.</p>`;
  const when = w.written_at ? new Date(w.written_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : null;
  const op = w.other_price;
  const other = op
    ? `<p class="small muted">The agents wrote about this bet at ${esc(op.venue_name || "another book")} ${american(op.price_american)}. Your best price is different, so only the game's trend is shown. New notes come after the next sportsbook price check.</p>`
    : (w.other_side ? `<p class="small muted">The agents wrote about another side or line of this bet, so only the game's trend is shown here.</p>` : "");
  return `<p class="section-title">What the agents said</p>
    ${w.summary ? `<p class="small">${esc(w.summary)}</p>` : ""}${other}
    ${w.trend ? `<p class="small"><b>Trend:</b> ${esc(w.trend.sentence)} <button class="link" type="button" data-trend>How we got this</button></p>` : ""}
    ${w.pros.length ? `<p class="label">For</p><ul class="points">${pointsHtml(w.pros, "pro")}</ul>` : ""}
    ${w.cons.length ? `<p class="label">Against</p><ul class="points">${pointsHtml(w.cons, "con")}</ul>` : ""}
    <p class="tiny muted">An Advocate agent argues for the bet, a Skeptic argues against it, and an Editor trims both. Each point must cite the facts under it, and code drops any point with a number those facts don't contain.${when ? ` Written from prices at ${esc(when)}.` : ""}</p>`;
}

function sparkline(history, c) {
  const pts = (history || []).filter((h) => h.best_american != null);
  if (pts.length < 2) {
    const why = isProp(c) ? "Player prop prices are checked once, about 3 hours before the start, so there's no line chart."
      : pts.length ? "One sportsbook price check so far. The line chart fills in as we record more."
      : c.venue === "kalshi" ? "No sportsbook offers this line, so there's no price history to chart." : "";
    return `<p class="tiny muted" style="margin:0">${why}</p>`;
  }
  // american odds are not continuous across ±100, so chart the decimal price
  const dec = pts.map((p) => (p.best_american > 0 ? 1 + p.best_american / 100 : 1 + 100 / -p.best_american));
  const lo = Math.min(...dec), hi = Math.max(...dec), span = hi - lo || 1;
  const W = 300, H = 40, pad = 4;
  const xy = dec.map((d, i) => [pad + (i * (W - 2 * pad)) / (dec.length - 1), H - pad - ((d - lo) / span) * (H - 2 * pad)]);
  const path = xy.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join(" ");
  const first = pts[0].best_american, last = pts[pts.length - 1].best_american;
  const moved = first === last ? `steady at ${american(last)}` : `${american(first)} to ${american(last)}`;
  // Sportsbook pulls only: Kalshi prices aren't charted, so a Kalshi card says so rather than seem to disagree.
  const label = c.venue === "kalshi" ? "Best sportsbook price at your books (Kalshi not charted)" : "Best price at your books";
  return `<div class="spark-wrap"><div class="label">${label}: ${moved}</div>
    <svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${label} over ${pts.length} checks, ${moved}">
    <path d="${path}" vector-effect="non-scaling-stroke"/></svg></div>`;
}

function cardHtml(c) {
  const edge = c.kind === "edge";
  const ev = c.ev_per_100;
  const n = c.books.length;
  const bestAmong = n > 1 ? `Best of ${n} of your books` : "Only at this book among yours";
  const explainLine = edge
    ? (c.edge_gone ? "" : c.fair_source === "forecaster"
      ? `The Forecaster rates this bet at ${pct(c.fair_prob)}. The sportsbooks say ${pct(c.market_fair_prob)}. An experiment: see the Scoreboard.`
      : c.scout === "props"
        ? "Kalshi's price for this player pays more than the sportsbooks' lines say it should. Picked by the props scout."
        : `This price pays more than the fair chance says it should. Picked by the ${esc(c.tag.toLowerCase())} agent.`)
    : (ev != null && ev >= 0
      ? "No agent pick here, but the best price at your books is worth about break-even or better."
      : "No edge found. This is the best price at your books, and on average it loses a little: the books' cut.");
  return `
  <article class="card ${edge ? "edge" : ""} ${c.edge_gone ? "gone" : ""}" data-id="${esc(c.id)}" aria-label="${esc(c.bet)}, ${esc(c.venue_name)} ${american(c.price_american)}">
    <div class="stamp save" aria-hidden="true">Save</div><div class="stamp pass" aria-hidden="true">Pass</div>
    <div class="card-head">
      <div class="meta">${esc(c.league)} · ${esc(MARKET_NAMES[c.market] || c.market)} · ${esc(startTime(c.commence_time))} · <span data-countdown="${esc(c.commence_time)}">${esc(countdown(c.commence_time))}</span></div>
      <button class="tag ${edge ? "edge" : ""}" type="button" data-explain="${edge ? (c.scout === "props" ? "props" : "edgecard") : "best"}">${esc(edge ? c.tag : "Best price")}</button>
    </div>
    <div>
      <div class="matchup">${esc(c.away_team)} at ${esc(c.home_team)}</div>
      <div class="bet">${esc(c.bet)}</div>
      <div class="where">at <b>${esc(c.venue_name)}</b>, <b class="num">${american(c.price_american)}</b></div>
    </div>
    ${c.edge_gone ? `<div class="edge-note">${esc(c.edge_note || "Edge gone")}</div>` : ""}
    <div>
      <div class="label">${edge && !c.edge_gone ? "Estimated edge" : "Expected value"} <button class="q" type="button" data-explain="ev" aria-label="What is expected value?">?</button></div>
      <div class="big"><span class="value ${evClass(ev)}">${ev == null ? "n/a" : money(ev, { sign: true })}</span><span class="unit">per $100</span></div>
    </div>
    <div class="probs">
      <div class="prob"><b>${pct(c.fair_prob)}</b><span>${c.fair_source === "forecaster" ? `Forecaster's chance <button class="q" type="button" data-explain="forecaster" aria-label="What is the Forecaster?">?</button>` : `Fair chance <button class="q" type="button" data-explain="fair" aria-label="What is fair chance?">?</button>`}</span></div>
      <div class="prob"><b>${pct(c.implied_prob)}</b><span>Chance the price implies <button class="q" type="button" data-explain="implied" aria-label="What is implied chance?">?</button></span></div>
    </div>
    ${explainLine ? `<p class="explain">${explainLine}</p>` : ""}
    ${wordsHtml(c)}
    <div class="grow">${sparkline(c.history, c)}</div>
    <div class="facts">
      <span>Chance this loses: <b>${pct(c.prob_lose)}</b></span>
      ${c.stake ? `<span>Paper stake: <b>${money(c.stake)}</b></span>` : `<span>${esc(bestAmong)}</span>`}
    </div>
    <div class="facts tiny"><span>Odds checked ${esc(ago(c.age_minutes))}</span><button class="btn ghost small" type="button" data-details>Details</button></div>
    <div class="card-actions">
      <button class="btn" type="button" data-act="pass" aria-label="Pass">Pass</button>
      <button class="btn primary" type="button" data-act="mock">Mock bet</button>
      <button class="btn" type="button" data-act="save" aria-label="Save">Save</button>
    </div>
    <div class="card-foot">Paper bets only. 21+. Gambling problem? Call ${HELP}.</div>
  </article>`;
}

// --- pick'em entries (PrizePicks 2-pick) -----------------------------------------------------------------------

const isEntry = (c) => c.market === "pickem";

// One pick of an entry: the pick, its game, and its fair chance on a small meter with the break-even marked.
function legHtml(leg, c) {
  const p = leg.fair_prob, be = c.break_even;
  const good = p >= be;
  return `<li class="leg">
    <div class="leg-top"><b>${esc(leg.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(p)}</span></div>
    <div class="leg-sub">${esc(leg.league)} · ${esc(leg.away_team)} at ${esc(leg.home_team)} · ${esc(startTime(leg.commence_time))}</div>
    <div class="meter" role="img" aria-label="Fair chance ${pct(p)}. Each pick needs ${pct(be, 1)} to break even.">
      <span class="fill ${good ? "good" : ""}" style="width:${(100 * p).toFixed(1)}%"></span>
      <span class="tick" style="left:${(100 * be).toFixed(1)}%"></span></div>
  </li>`;
}

function entryCardHtml(c) {
  const edge = c.kind === "edge";
  const ev = c.ev_per_100;
  const explainLine = edge
    ? (c.edge_gone ? "" : `Both picks are more likely than the ${pct(c.break_even, 1)} each one needs, by the sportsbooks' own lines. Picked by the pick'em agent.`)
    : (ev != null && ev >= 0
      ? "No agent entry here, but this pair is worth about break-even or better."
      : `No edge found. Each pick needs a ${pct(c.break_even, 1)} chance, and PrizePicks' lines sit close to the sportsbooks'. This is the best pair on the board now.`);
  return `
  <article class="card entry ${edge ? "edge" : ""} ${c.edge_gone ? "gone" : ""}" data-id="${esc(c.id)}" aria-label="PrizePicks 2-pick: ${esc(c.bet)}">
    <div class="stamp save" aria-hidden="true">Save</div><div class="stamp pass" aria-hidden="true">Pass</div>
    <div class="card-head">
      <div class="meta">${esc(c.league)} · ${esc(startTime(c.commence_time))} · <span data-countdown="${esc(c.commence_time)}">${esc(countdown(c.commence_time))}</span></div>
      <button class="tag ${edge ? "edge" : ""}" type="button" data-explain="pickem">${edge ? "PrizePicks 2-pick" : "Best 2-pick"}</button>
    </div>
    <div>
      <div class="bet">2-pick Power Play</div>
      <div class="where">at <b>PrizePicks</b>, pays <b class="num">${c.payout}x</b> if both picks hit</div>
    </div>
    <ul class="legs">${c.legs.map((leg) => legHtml(leg, c)).join("")}</ul>
    ${c.edge_gone ? `<div class="edge-note">${esc(c.edge_note || "Edge gone")}</div>` : ""}
    <div>
      <div class="label">${edge && !c.edge_gone ? "Estimated edge" : "Expected value"} <button class="q" type="button" data-explain="ev" aria-label="What is expected value?">?</button></div>
      <div class="big"><span class="value ${evClass(ev)}">${ev == null ? "n/a" : money(ev, { sign: true })}</span><span class="unit">per $100 entry</span></div>
    </div>
    <div class="probs">
      <div class="prob"><b>${pct(c.hit_prob)}</b><span>Chance both hit <button class="q" type="button" data-explain="fair" aria-label="What is fair chance?">?</button></span></div>
      <div class="prob"><b>${pct(c.break_even, 1)}</b><span>Each pick needs <button class="q" type="button" data-explain="breakeven" aria-label="Why 57.7%?">?</button></span></div>
    </div>
    ${explainLine ? `<p class="explain">${explainLine}</p>` : ""}
    <div class="grow"></div>
    <div class="facts">
      <span>Chance this loses: <b>${pct(c.prob_lose)}</b></span>
      ${c.stake ? `<span>Paper stake: <b>${money(c.stake)}</b></span>` : `<span>Flex play: <b class="${evClass(c.flex_ev_per_100)}">${money(c.flex_ev_per_100, { sign: true })}</b></span>`}
    </div>
    <div class="facts tiny"><span>Lines checked ${esc(ago(c.age_minutes))}</span><button class="btn ghost small" type="button" data-details>Details</button></div>
    <div class="card-actions">
      <button class="btn" type="button" data-act="pass" aria-label="Pass">Pass</button>
      <button class="btn primary" type="button" data-act="mock">Mock entry</button>
      <button class="btn" type="button" data-act="save" aria-label="Save">Save</button>
    </div>
    <div class="card-foot">Paper bets only. 21+. Gambling problem? Call ${HELP}.</div>
  </article>`;
}

function entryDetailsHtml(c) {
  const p = c.pick;
  const when = (iso) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const pick = p ? `<p class="section-title">The agent's entry</p>
      <div class="row"><span>Logged</span><b>${esc(when(p.logged_at))}</b></div>
      ${p.legs.map((l) => `<div class="row"><span>${esc(l.pick)}</span><b>${pct(l.fair_prob, 1)} then</b></div>`).join("")}
      <div class="row"><span>Estimated edge then</span><b class="${evClass(p.ev_per_100)}">${money(p.ev_per_100, { sign: true })} per $100</b></div>
      <div class="row"><span>Ledger entry</span><b class="num">#${p.seq} · ${esc(p.hash)}</b></div>
      <p class="tiny muted">Logged before the first game started, in the same fingerprinted ledger as every other pick. The referee grades it after both games, whether or not anyone plays it.</p>` : "";
  const legs = c.legs.map((l) => `<div class="leg-detail">
      <p class="small"><b>${esc(l.pick)}</b>: fair chance <b>${pct(l.fair_prob, 1)}</b></p>
      <p class="tiny muted">${esc(l.away_team)} at ${esc(l.home_team)} · ${esc(startTime(l.commence_time))}. Line checked ${esc(ago(l.age_minutes))}.
        ${l.fair_source === "model" ? esc(l.fair_note || "") : `The average no-vig chance at ${l.books.length} sportsbooks that offer this exact line.`}</p></div>`).join("");
  const [a, b] = c.legs;
  return `<h2>2-pick Power Play at PrizePicks</h2><p class="muted small">${esc(c.bet)}</p>
    ${pick}
    <p class="section-title">The picks</p>${legs}
    <p class="section-title">The math</p>
    <p class="small">Both picks must hit. They're in different games, so their chances multiply: ${pct(a.fair_prob, 1)} × ${pct(b.fair_prob, 1)} = <b>${pct(c.hit_prob, 1)}</b>.
      A Power Play pays ${c.payout}x, so it's worth ${c.payout} × ${pct(c.hit_prob, 1)} − 1 = <b class="${evClass(c.ev_per_100)}">${money(c.ev_per_100, { sign: true })} per $100</b>.
      With two equal picks, each needs ${pct(c.break_even, 1)} to break even. Picking at random (50% each) loses $25 per $100.</p>
    <p class="small">A Flex play (2x if both hit, 0.5x if one does) would be worth <b class="${evClass(c.flex_ev_per_100)}">${money(c.flex_ev_per_100, { sign: true })} per $100</b>, and needs ${pct(c.flex_break_even, 1)} per pick. Power is worth more whenever both picks are over 50%.</p>
    <p class="section-title">How it's graded</p>
    <p class="small">By PrizePicks' standard rules. If a player doesn't play, a 2-pick entry is refunded. A hit and a tie pay 1.5x, a miss and a tie pay nothing.
      Kalshi's settled market for each player reports the final stat, and code grades each pick from it. Payouts can differ by state and promotion, so check the app.</p>
    <p class="tiny muted">PrizePicks has no odds, so every chance here comes from the sportsbooks' over/under prices for the same player, stat and line, with each book's cut removed. Computed by code, not a language model.</p>
    <div class="actions"><button class="btn" type="button" data-close>Close</button></div>`;
}

function detailsHtml(c) {
  const books = c.books.map((b) => `<div class="row"><span>${esc(b.venue_name)}</span><b>${american(b.price_american)} <span class="tiny muted">${esc(ago(b.age_minutes))}</span></b></div>`).join("");
  const r = c.venue_ref;
  const kalshi = r && c.venue === "kalshi"
    ? `<p class="section-title">On Kalshi</p><p class="small">Buy ${esc(r.contract.toUpperCase())} on <span class="num">${esc(r.ticker)}</span> at ${Math.round(r.ask * 100)}¢.
       The price above includes the taker fee${r.fee_per_100 != null ? ` of $${r.fee_per_100.toFixed(2)} per 100 contracts` : ""}.
       ${r.maker_price ? `A limit order at ${Math.round(r.maker_price * 100)}¢ would pay a lower fee, but it might not fill.` : ""}</p>` : "";
  const p = c.pick;
  const pick = p ? `<p class="section-title">The agent's pick</p>
      <div class="row"><span>Logged</span><b>${esc(new Date(p.logged_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}</b></div>
      <div class="row"><span>Price then</span><b>${esc(p.venue_name)} ${american(p.price_american)}</b></div>
      <div class="row"><span>Estimated edge then</span><b class="${evClass(p.ev_per_100)}">${money(p.ev_per_100, { sign: true })} per $100</b></div>
      <div class="row"><span>Fair chance then</span><b>${pct(p.fair_prob, 1)}</b></div>
      <div class="row"><span>Ledger entry</span><b class="num">#${p.seq} · ${esc(p.hash)}</b></div>
      <p class="tiny muted">Every pick is written to a ledger before the game starts. Each entry carries a fingerprint of the one before it, so a pick can't be changed or removed later without it showing. The referee grades it after the game, whether or not anyone bets it.</p>` : "";
  return `<h2>${esc(c.bet)}</h2><p class="muted small">${esc(c.away_team)} at ${esc(c.home_team)} · ${esc(startTime(c.commence_time))}</p>
    ${pick}
    <p class="section-title">Prices at your books</p>${books || `<p class="small muted">None of your books offers this bet right now.</p>`}
    ${kalshi}
    ${wordsDetailsHtml(c)}
    ${c.forecast ? `<div data-forecast><p class="section-title">The Forecaster's view</p><p class="small muted">Loading…</p></div>` : ""}
    <p class="section-title">How the numbers are made</p>
    ${c.fair_note ? `<p class="small"><b>${c.fair_source === "forecaster" ? "This card's chance is the Forecaster's own estimate." : "This line's fair chance is from a model."}</b> ${esc(c.fair_note)}</p>` : ""}
    <p class="small">The fair chance removes each sportsbook's cut and averages the books, including Pinnacle and the offshore books. Kalshi is never in that average. Expected value compares that chance with the price. All of these numbers are computed by code from recorded prices, not by a language model.</p>
    <div class="actions"><button class="btn" type="button" data-close>Close</button></div>`;
}

function openTrend(card) {
  const t = card.writeup && card.writeup.trend;
  if (!t) return;
  const sheet = openSheet(trendHtml(t), { label: "How we got this trend" });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
}

function forecastHtml(f, c) {
  const mk = f.market || {};
  const fmtM = (v) => (v == null ? "n/a" : `${v > 0 ? "+" : ""}${v.toFixed(1)}`);
  const row = (label, mine, theirs) => `<tr><th scope="row">${label}</th><td>${mine}</td><td>${theirs}</td></tr>`;
  const byId = Object.fromEntries((f.facts || []).map((x) => [x.id, x.text]));
  byId.N1 = "Injury news from a web search (below)";
  const reasons = (f.reasons || []).map((r) => `<li class="pc"><span class="mark" aria-hidden="true">·</span><div>${esc(r.text)}
      <div class="cites">${r.facts.map((id) => `<span>${esc(byId[id] || id)}</span>`).join("")}</div></div></li>`).join("");
  const facts = (f.facts || []).map((x) => `<li>${esc(x.text)}</li>`).join("");
  const sources = (f.news.sources || []).map((s) => `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a>`).join(", ");
  const res = f.result;
  const resultLine = res ? `<p class="small"><b>Final:</b> ${esc(f.home_team)} by ${res.margin} (total ${res.total}).
      ${res.brier != null && res.market_brier != null ? `Brier score <button class="q" type="button" data-explain="brier" aria-label="What is a Brier score?">?</button>: Forecaster ${res.brier.toFixed(3)}, market ${res.market_brier.toFixed(3)} (lower is better).` : ""}</p>` : "";
  return `<p class="section-title">The Forecaster's view <button class="q" type="button" data-explain="forecaster" aria-label="What is the Forecaster?">?</button></p>
    <p class="small">For this bet: <b>${pct(c.forecast.bet_chance)}</b>. The sportsbooks' fair chance: <b>${pct(c.market_fair_prob)}</b>.
      ${f.consistent ? "" : "Its chance and its margin disagree, so it makes no picks from this forecast."}</p>
    <div class="table-scroll"><table class="num small fc-table"><thead><tr><th scope="col"></th><th scope="col">Forecaster</th><th scope="col">Sportsbooks</th></tr></thead>
      <tbody>${row(`${esc(f.home_team)} win`, pct(f.home_win_prob), pct(mk.home_win_prob))}
      ${row("Home margin", fmtM(f.home_margin), fmtM(mk.home_margin))}
      ${row("Total points", f.total_points.toFixed(1), mk.total_points == null ? "n/a" : mk.total_points.toFixed(1))}</tbody></table></div>
    ${resultLine}
    ${reasons ? `<p class="label">Its reasons</p><ul class="points">${reasons}</ul>` : ""}
    <p class="tiny muted">Logged in the ledger (#${f.seq} · <span class="num">${esc(f.hash)}</span>) at ${esc(new Date(f.forecast_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}, before the game.
      Confidence: ${esc(f.confidence || "n/a")}. It never saw the odds. Code checked every number in its reasons against the facts below.</p>
    <details class="table-view"><summary>The facts it read</summary><ul class="facts-list small">${facts}</ul></details>
    ${f.news.text ? `<details class="table-view"><summary>Injury news from a web search</summary>
      <p class="small pre">${esc(f.news.text)}</p>
      ${sources ? `<p class="tiny muted">Sources: ${sources}. Not checked by code.</p>` : ""}
      ${f.news.search_html ? `<iframe class="search-chip" sandbox="allow-popups allow-popups-to-escape-sandbox" title="Google Search suggestions" srcdoc="${esc(f.news.search_html)}"></iframe>` : ""}
    </details>` : ""}`;
}

async function loadForecast(sheet, card) {
  const box = sheet.querySelector("[data-forecast]");
  if (!box) return;
  try {
    const f = await api.forecast(card.event_id);
    box.innerHTML = forecastHtml(f, card);
  } catch (err) {
    box.innerHTML = `<p class="section-title">The Forecaster's view</p><p class="small muted">${esc(err.message)}</p>`;
  }
}

function openDetails(card) {
  const sheet = openSheet(isEntry(card) ? entryDetailsHtml(card) : detailsHtml(card), { label: "Card details" });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
  sheet.addEventListener("click", (e) => {
    const t = e.target.closest("[data-explain]");
    if (t) explain(t.dataset.explain);
  });
  loadForecast(sheet, card);
  const link = sheet.querySelector("[data-trend]");
  if (link) link.addEventListener("click", () => openTrend(card));
}

// --- settings sheet ---------------------------------------------------------------------------------------

function openSettings(onSaved) {
  const s = structuredClone(state.settings);
  const chips = (group, options, chosen) => options.map((o) =>
    `<button class="chip" type="button" data-group="${group}" data-key="${esc(o.key)}" aria-pressed="${chosen.includes(o.key)}">${esc(o.name)}</button>`).join("");
  const markets = Object.entries(BET_TYPES).map(([key, name]) => ({ key, name }));
  const sheet = openSheet(`
    <h2>Your feed</h2>
    <p class="muted small">The feed only shows bets at the books you pick, and prices each card at the best of them.</p>
    <fieldset><legend>Sportsbooks</legend><div class="chips">${chips("books", state.book_options.filter((o) => o.group !== "dfs"), s.books)}</div></fieldset>
    ${state.book_options.some((o) => o.group === "dfs") ? `<fieldset><legend>Pick'em apps</legend>
      <div class="chips">${chips("books", state.book_options.filter((o) => o.group === "dfs"), s.books)}</div>
      <p class="tiny muted" style="margin:6px 0 0">Shows 2-pick PrizePicks entries, priced from the sportsbooks' player prop lines. Needs the player props bet type below.</p></fieldset>` : ""}
    <fieldset><legend>Sports</legend><div class="chips">${chips("sports", state.sport_options, s.sports)}</div></fieldset>
    <fieldset><legend>Bet types</legend><div class="chips">${chips("markets", markets, s.markets)}</div></fieldset>
    <fieldset><legend>Minimum edge for "Edge found" cards: <span data-f="min"></span></legend>
      <input type="range" min="0" max="12" step="0.5" value="${(s.min_edge * 100).toFixed(1)}" aria-label="Minimum edge in dollars per $100"></fieldset>
    <fieldset><legend>Best price cards</legend>
      <div class="seg" role="group" aria-label="Best price cards"><button type="button" data-best="1" aria-pressed="${s.show_best}">Show them</button><button type="button" data-best="0" aria-pressed="${!s.show_best}">Edges only</button></div></fieldset>
    <div data-f="notice"></div>
    <div class="actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" data-save>Save</button></div>`,
  { label: "Feed settings" });
  const range = sheet.querySelector("input[type=range]");
  const showMin = () => { sheet.querySelector("[data-f=min]").textContent = `$${Number(range.value).toFixed(2)} per $100`; };
  range.addEventListener("input", showMin);
  showMin();
  sheet.addEventListener("click", async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.group) {
      const list = s[t.dataset.group];
      const i = list.indexOf(t.dataset.key);
      if (i >= 0) list.splice(i, 1); else list.push(t.dataset.key);
      t.setAttribute("aria-pressed", String(i < 0));
    } else if (t.dataset.best) {
      s.show_best = t.dataset.best === "1";
      for (const b of sheet.querySelectorAll("[data-best]")) b.setAttribute("aria-pressed", String((b.dataset.best === "1") === s.show_best));
    } else if ("close" in t.dataset) {
      closeSheet();
    } else if ("save" in t.dataset) {
      s.min_edge = Number(range.value) / 100;
      try {
        await api.settings(s);
        closeSheet();
        onSaved();
      } catch (err) {
        sheet.querySelector("[data-f=notice]").innerHTML = `<div class="notice bad" role="alert">${esc(err.message)}</div>`;
      }
    }
  });
}

// --- the page -----------------------------------------------------------------------------------------------

export async function render(view, { actions, isCurrent }) {
  const data = await api.feed();
  if (!isCurrent()) return;
  state = data;
  actions.innerHTML = `<button class="icon-btn" type="button" id="open-settings" aria-label="Feed settings: books, sports, bet types">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg></button>`;
  actions.querySelector("#open-settings").addEventListener("click", () => openSettings(() => {
    window.dispatchEvent(new HashChangeEvent("hashchange"));     // re-render the feed with the new settings
  }));

  const cards = data.cards.slice();
  view.innerHTML = `<div class="reel" id="reel" tabindex="0" aria-label="Bet cards. Scroll for the next card."></div>`;
  const reel = view.querySelector("#reel");
  const byId = new Map(cards.map((c) => [c.id, c]));
  let history = [];          // swipes for undo: {card, index, action}

  function slideFor(c) {
    const s = document.createElement("section");
    s.className = "slide";
    s.innerHTML = isEntry(c) ? entryCardHtml(c) : cardHtml(c);
    return s;
  }

  function emptySlide() {
    const books = data.settings.books.length;
    const s = document.createElement("section");
    s.className = "slide";
    s.dataset.empty = "1";
    s.innerHTML = `<div class="empty" style="align-self:center"><h2>${cards.length ? "That's every card" : "No cards right now"}</h2>
      <p>${cards.length ? "You've seen every bet at your books." : "There are no upcoming games at your " + books + " book" + (books === 1 ? "" : "s") + " with the sports and bet types you picked."}
      New prices arrive at 11 am, 3 pm and 6 pm Eastern, and before each game.</p>
      <button class="btn" type="button" data-open-settings>Change books and sports</button></div>`;
    return s;
  }

  function paint() {
    reel.innerHTML = "";
    for (const c of cards) reel.appendChild(slideFor(c));
    reel.appendChild(emptySlide());
  }
  paint();

  const currentIndex = () => Math.round(reel.scrollTop / Math.max(1, reel.clientHeight));
  const currentCard = () => cards[currentIndex()] || null;
  const scrollToIndex = (i, smooth = true) => {
    reel.scrollTo({ top: i * reel.clientHeight, behavior: smooth && !reduceMotion() ? "smooth" : "auto" });
  };

  async function act(card, action, el) {
    const index = cards.indexOf(card);
    if (index < 0 || el.dataset.leaving) return;
    el.dataset.leaving = "1";
    const slide = el.closest(".slide");
    const finish = () => {
      slide.remove();
      cards.splice(index, 1);
      history.push({ card, index, action });
      if (history.length > 20) history.shift();
      toast(action === "save" ? "Saved" : "Passed", { label: "Undo", run: undo });
    };
    const w = el.offsetWidth;
    if (reduceMotion()) finish();
    else {
      el.classList.remove("dragging", "settle");
      el.classList.add("fly");
      el.style.transform = `translateX(${action === "save" ? 1.3 * w : -1.3 * w}px) rotate(${action === "save" ? 14 : -14}deg)`;
      setTimeout(finish, 240);
    }
    try {
      await api.swipe(card, action);
    } catch (err) {
      toast(`That ${action} wasn't recorded: ${err.message}`);
    }
  }

  async function undo() {
    const last = history.pop();
    if (!last) return;
    const { card, index } = last;
    const at = Math.min(index, cards.length);
    cards.splice(at, 0, card);
    const slides = reel.querySelectorAll(".slide");
    reel.insertBefore(slideFor(card), slides[at] || null);
    scrollToIndex(at, false);
    try { await api.undo(card.id); } catch { /* the server may not have it yet; nothing else to do */ }
  }

  // --- drag to swipe ---
  let drag = null;
  function onDown(e) {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    const el = e.target.closest(".card");
    if (!el || e.target.closest("button, a, input")) return;
    drag = { el, id: el.dataset.id, x: e.clientX, y: e.clientY, dx: 0, axis: null, pointer: e.pointerId };
  }
  function onMove(e) {
    if (!drag || e.pointerId !== drag.pointer) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.axis) {
      if (Math.abs(dx) < LOCK_PX && Math.abs(dy) < LOCK_PX) return;
      drag.axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
      if (drag.axis === "y") { drag = null; return; }       // a scroll: let the reel handle it
      drag.el.setPointerCapture(e.pointerId);
      drag.el.classList.remove("settle");
      drag.el.classList.add("dragging");
    }
    drag.dx = dx;
    const w = drag.el.offsetWidth;
    drag.el.style.transform = `translateX(${dx}px) rotate(${(dx / w) * 10}deg)`;
    const strength = Math.min(1, Math.abs(dx) / (w * THRESHOLD));
    drag.el.querySelector(".stamp.save").style.opacity = dx > 0 ? strength : 0;
    drag.el.querySelector(".stamp.pass").style.opacity = dx < 0 ? strength : 0;
    e.preventDefault();
  }
  function onUp(e) {
    if (!drag || e.pointerId !== drag.pointer) return;
    const { el, dx, id, axis } = drag;
    drag = null;
    if (axis !== "x") return;
    const card = byId.get(id);
    if (card && Math.abs(dx) >= el.offsetWidth * THRESHOLD) {
      act(card, dx > 0 ? "save" : "pass", el);
    } else {
      el.classList.remove("dragging");
      el.classList.add("settle");
      el.style.transform = "";
      for (const s of el.querySelectorAll(".stamp")) s.style.opacity = 0;
    }
  }
  reel.addEventListener("pointerdown", onDown);
  reel.addEventListener("pointermove", onMove);
  reel.addEventListener("pointerup", onUp);
  reel.addEventListener("pointercancel", onUp);

  reel.addEventListener("click", (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.openSettings !== undefined) return openSettings(() => window.dispatchEvent(new HashChangeEvent("hashchange")));
    if (t.dataset.explain) return explain(t.dataset.explain);
    const el = t.closest(".card");
    const card = el && byId.get(el.dataset.id);
    if (!card) return;
    if (t.dataset.details !== undefined) {
      openDetails(card);
    } else if (t.dataset.trend !== undefined) {
      openTrend(card);
    } else if (t.dataset.act === "mock") {
      if (isEntry(card)) openMockEntry(card, { pickSeq: card.pick_seq });
      else openMockBet(card, { books: card.books, other: card.other_side, pickSeq: card.pick_seq });
    } else if (t.dataset.act) {
      act(card, t.dataset.act, el);
    }
  });

  function onKey(e) {
    if (sheetOpen() || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.target.closest && e.target.closest("input, textarea, select")) return;
    const i = currentIndex();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      scrollToIndex(Math.max(0, Math.min(cards.length, i + (e.key === "ArrowDown" ? 1 : -1))));
    } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      const card = currentCard();
      const el = card && reel.querySelector(`.card[data-id="${CSS.escape(card.id)}"]`);
      if (!el) return;
      e.preventDefault();
      act(card, e.key === "ArrowRight" ? "save" : "pass", el);
    } else if ((e.key === "z" || e.key === "u") && history.length) {
      undo();
    }
  }
  document.addEventListener("keydown", onKey);

  const timer = setInterval(() => {
    for (const el of reel.querySelectorAll("[data-countdown]")) el.textContent = countdown(el.dataset.countdown);
  }, 30000);

  reel.focus({ preventScroll: true });
  return () => {
    document.removeEventListener("keydown", onKey);
    clearInterval(timer);
  };
}
