// Scoreboard: the referee's grades. A plain summary first, then each agent (blue) next to simple ways of betting the
// same games (gray), each with a 95% range. Tapping a row opens what that agent or strategy is and how it did. The
// deeper checks (calibration, the props fix, the Forecaster, PrizePicks, the Logic agent, the ledger) fold away below.
// Every number comes from /api/scoreboard, which computes it from recorded prices and final scores.
import { api } from "./api.js";
import { american, countdown, esc, money, pct, startTime } from "./format.js";
import { closeSheet, explain, openSheet } from "./sheet.js";

const RULES = {
  min_edge: "edge under the minimum", max_edge: "edge too big to trust", enough_books: "too few books agree",
  fresh_price: "price too old", lead_time: "too close to the start", not_longshot: "long shot",
  bettable_book: "not a US-regulated book", liquidity: "too few Kalshi contracts", best_price: "a better price elsewhere",
  one_per_ladder: "a better line on the same Kalshi ladder",
};
const RESULT = { win: "Won", loss: "Lost", push: "Push", void: "Void" };

// What each row of the chart is, for the popup a tap opens. `explain` adds a "?" with the longer glossary entry.
const PAPER = (title, url, text) => ({ title, url, text });
const INFO = {
  agents: { kind: "Agents", what: "Every pick any agent logged, added up. Each pick went into the ledger before its game started, and code graded it after the final score.",
    how: "The agents below look for prices that are out of line with the rest of the market. A pick only gets logged if it passes the risk rules: an edge between $2 and $12 per $100, enough books behind the fair chance, a fresh price, and time before the start." },
  "scout:price": { kind: "Agent", name: "Price agent", what: "Compares each sportsbook's price with the average of all the other books. When one book is out of line with the rest, it takes that book's price.",
    how: "Code removes each book's cut, averages the other books into a fair chance, and flags a price worth at least $2 more per $100 than that.",
    paper: PAPER("Kaunitz, Zhong and Kreiner (2017)", "https://arxiv.org/pdf/1710.02824", "Betting the book that's out of line made 3.5% over 10 years of past games, and 6.2% with real money, until the bookmakers limited their accounts.") },
  "scout:market": { kind: "Agent", name: "Market agent", what: "Looks at Kalshi lines no sportsbook offers, like \"wins by over 9.5\", and prices them from the sportsbooks' main line.",
    how: "A bell curve around the books' line gives each Kalshi line a fair chance. It only buys at 50¢ or more, because cheap long shots on Kalshi lose the most.",
    paper: PAPER("Bürgi, Deng and Whelan (2025)", "https://www.ucd.ie/economics/t4media/WP2025_19.pdf", "Kalshi contracts at 10¢ or less lost over 60% of the money put in. Contracts above 70¢ earned small returns.") },
  "scout:props": { kind: "Agent", name: "Props agent", explain: "props", what: "Kalshi player props, like \"Tatum 25+ points\", priced from the sportsbooks' over/under lines for the same player.",
    how: "A model fitted to each player's lines at the books gives every Kalshi line a fair chance. Kalshi prices that pay more than that, by $2 or more per $100, become picks. This is the fixed model, live since Dec 6." },
  "scout:props_v1": { kind: "Retired", name: "Props agent, first model", explain: "propsfix", what: "The Props agent's picks before the Dec 6 fix. The first model guessed too narrow a spread for small stats like assists, so it saw edges that weren't there.",
    how: "The ledger can't be edited, so these picks stay and are graded like any other. They're shown apart so they don't blur the fixed model's record." },
  "scout:forecaster": { kind: "Agent", name: "Forecaster", explain: "forecaster", what: "The one agent that asks a language model who wins. It reads team stats and a news search, and never sees the odds.",
    how: "Its chance has to beat the sportsbooks' price by $4 or more per $100 before it becomes a pick. Every forecast is logged before the game, picked or not.",
    paper: PAPER("Prophet Arena (2025)", "https://arxiv.org/html/2510.17638v2", "Top language models about tied the market on forecasts, and fell behind close to game time, when markets take in news faster.") },
  best_card: { kind: "For comparison", what: "For each finished game, the side the feed's best price card would have shown: the better price at the US sportsbooks, by our fair chance.",
    how: "This is what you'd get by betting the feed's best price on every game, with no agent filter. It shows whether the agents add anything over just shopping for the best price." },
  favorite: { kind: "For comparison", what: "Bet the favorite in every game's moneyline, at the best US sportsbook price.",
    how: "A common habit. Favorites win more often, but their prices pay less, so this mostly shows the books' cut." },
  random: { kind: "For comparison", what: "Bet a side at random. Shown as the average of both sides, so it's what a coin flip would make on average.",
    how: "It loses about the books' cut. Any agent worth having should do better than this." },
  saves: { kind: "You", what: "The cards you swiped right, graded as if you'd bet $100 on each at the price on the card." , how: "This shows whether your own picks beat the cards you passed." },
  passes: { kind: "You", what: "The cards you swiped left, graded as if you'd bet $100 on each at the price on the card.", how: "If these do better than your saves, your instincts cost you money." },
  mock: { kind: "You", what: "Your settled mock bets, as profit per $100 of stake.", how: "Mock bets use the price you confirmed. Nothing real is placed." },
  "props:before": { kind: "Retired", explain: "propsfix", what: "Every props pick made with the first model, before the Dec 6 fix. That model is retired.", how: "Graded as usual, since the ledger can't be edited. Not counted in the agents' record." },
  "props:kept": { kind: "Props fix", explain: "propsfix", what: "Earlier props picks the fixed model would also have made, on the same prices.", how: "If the fix is right, these should do better than the dropped ones over time." },
  "props:dropped": { kind: "Props fix", explain: "propsfix", what: "Earlier props picks the fixed model would not have made. It prices them under +$2 per $100.", how: "These were the first model's mistakes, if the fix is right." },
  "props:after": { kind: "Props fix", explain: "propsfix", what: "Props picks made with the fixed model, since Dec 6.", how: "The fixed model's own record." },
};

// One plain sentence on what a row's range says.
function plainVerdict(r) {
  const { n, mean, low, high } = r.roi;
  if (!n) return r.kind === "agent" ? "No graded picks yet." : "No finished games yet.";
  if (low == null) return "Only one bet, far too few to tell anything.";
  const amount = `${mean < 0 ? "lost" : "made"} ${money(Math.abs(mean))} for every $100 bet`;
  if (low > 0) return `On average it ${amount}, and even the low end of the 95% range is above zero.`;
  if (high < 0) return `On average it ${amount}, and even the high end of the 95% range is below zero.`;
  return `On average it ${amount}. The 95% range runs from ${per100(low)} to ${per100(high)}, which includes zero, so it can't be told apart from luck yet.`;
}
const per100 = (v) => (v == null ? "n/a" : money(v, { sign: true }));

function record(r) {
  if (r.kind === "baseline" && r.key === "random") return `${r.n} bet${r.n === 1 ? "" : "s"}, both sides averaged`;
  const wl = `${r.wins}–${r.losses}${r.pushes ? `–${r.pushes}` : ""}`;
  const unit = r.kind === "agent" ? "pick" : "bet";
  const open = r.open ? `, ${r.open} waiting` : "";
  if (!r.n && r.open) return `${r.open} ${unit}${r.open === 1 ? "" : "s"} waiting for a result`;
  if (!r.n && r.kind === "agent") return "No picks yet";
  return `${r.n} graded ${unit}${r.n === 1 ? "" : "s"}, ${wl}${open}`;
}

// --- the range chart: one row per strategy, dot = average return per $100, line = 95% range --------------------

function rangeChart(rows) {
  const vals = [0];
  for (const r of rows) for (const v of [r.roi.mean, r.roi.low, r.roi.high]) if (v != null) vals.push(v);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = Math.max(5, (hi - lo) * 0.08);
  lo -= pad; hi += pad;
  const x = (v) => ((v - lo) / (hi - lo)) * 100;
  const ticks = niceTicks(lo, hi);
  const axis = ticks.map((t) => `<span class="tick" style="left:${x(t)}%">${t === 0 ? "$0" : (t > 0 ? "+" : "−") + "$" + Math.abs(t)}</span>`).join("");
  const grid = ticks.map((t) => `<span class="gridline ${t === 0 ? "zero" : ""}" style="left:${x(t)}%"></span>`).join("");
  let group = null;
  const body = rows.map((r, i) => {
    const m = r.roi.mean;
    const mark = m == null ? `<span class="nodata"><span>no data yet</span></span>`
      : `${r.roi.low != null ? `<span class="whisker" style="left:${x(r.roi.low)}%;width:${x(r.roi.high) - x(r.roi.low)}%"></span>` : ""}
         <span class="dot" style="left:${x(m)}%"></span>`;
    const range = r.roi.low != null ? `${per100(r.roi.low)} to ${per100(r.roi.high)}` : "";
    const nw = (v) => `<span class="nowrap">${esc(per100(v))}</span>`;      // never break after a minus sign
    const rangeHtml = r.roi.low != null ? `${nw(r.roi.low)} to ${nw(r.roi.high)}` : "";
    const label = `${r.label}: ${m == null ? "no data yet" : `${per100(m)} per $100 bet`}${range ? `, 95% range ${range}` : ""}, ${record(r)}`;
    const info = INFO[r.key];
    const head = r.kind !== group && (r.kind === "agent" || r.kind === "baseline") && rows.some((x) => x.kind !== r.kind)
      ? `<div class="rc-group">${r.kind === "agent" ? "Agents" : "For comparison"}</div>` : "";
    group = r.kind;
    return `${head}<div class="rc-row ${r.kind}${info ? " open-info" : ""}" tabindex="0" data-i="${i}" ${info ? `data-key="${esc(r.key)}" role="button"` : ""} aria-label="${esc(label)}${info ? ". Tap for what this is." : ""}">
      <div class="rc-label"><b>${esc(r.label)}</b><span>${esc(record(r))}</span></div>
      <div class="rc-plot">${grid}${mark}</div>
      <div class="rc-value"><b>${per100(m)}</b><span>${rangeHtml}</span></div>
    </div>`;
  }).join("");
  return `<div class="rc" role="group" aria-label="Average profit or loss on a $100 bet, with 95% range">
    ${body}
    <div class="rc-row rc-axis" aria-hidden="true"><div class="rc-label"></div><div class="rc-plot">${axis}</div><div class="rc-value"></div></div>
  </div>`;
}

function niceTicks(lo, hi) {
  const span = hi - lo;
  // at most 4 labels, so they never collide on a phone
  const step = [5, 10, 20, 25, 50, 100, 200, 250, 500].find((s) => span / s <= 4) || 1000;
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) out.push(t);
  return out;
}

function statsTable(rows) {
  const tr = rows.map((r) => `<tr class="${r.kind}">
    <th scope="row">${esc(r.label)}</th><td>${r.n}</td>
    <td>${r.key === "random" ? "n/a" : `${r.wins}–${r.losses}${r.pushes ? `–${r.pushes}` : ""}`}</td>
    <td>${per100(r.roi.mean)}</td>
    <td>${r.roi.low != null ? `${per100(r.roi.low)} to ${per100(r.roi.high)}` : "n/a"}</td>
    <td>${r.clv.n ? per100(r.clv.mean) : "n/a"}</td>
    <td>${r.beat_close == null ? "n/a" : pct(r.beat_close)}</td></tr>`).join("");
  return `<details class="table-view"><summary>Show as a table</summary><div class="table-scroll"><table class="num">
    <thead><tr><th scope="col">Strategy</th><th scope="col">Bets</th><th scope="col">Won–lost</th><th scope="col">Profit per $100 bet</th>
    <th scope="col">95% range</th><th scope="col">Closing line value <button class="q" type="button" data-explain="clv" aria-label="What is closing line value?">?</button></th><th scope="col">Beat the close</th></tr></thead>
    <tbody>${tr}</tbody></table></div></details>`;
}

// --- calibration: fair chance (x) vs how often it happened (y), one dot per bin --------------------------------

function calibrationChart(cal) {
  const bins = cal.bins.filter((b) => b.n);
  if (!bins.length) return `<p class="small muted">No finished games yet.</p>`;
  const W = 300, H = 270, L = 58, R = 18, T = 10, B = 42;     // room for the axis titles and the 100% labels
  const sx = (v) => L + v * (W - L - R), sy = (v) => H - B - v * (H - B - T);
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const grid = ticks.map((t) => `<line class="grid" x1="${sx(0)}" x2="${sx(1)}" y1="${sy(t)}" y2="${sy(t)}"/>
      <text class="tk" x="${L - 6}" y="${sy(t) + 4}" text-anchor="end">${t * 100}%</text>
      <text class="tk" x="${sx(t)}" y="${H - B + 16}" text-anchor="middle">${t * 100}%</text>`).join("");
  const dots = bins.map((b) => `<g class="cal-dot" tabindex="0" aria-label="${esc(`Fair chance ${pct(b.low)} to ${pct(b.high)}: predicted ${pct(b.predicted)}, happened ${pct(b.actual)}, ${b.n} bets`)}">
      <circle class="hit" cx="${sx(b.predicted)}" cy="${sy(b.actual)}" r="12"/>
      <circle class="mark" cx="${sx(b.predicted)}" cy="${sy(b.actual)}" r="5"/></g>`).join("");
  return `<svg class="cal" viewBox="0 0 ${W} ${H}" role="img" aria-label="Calibration: fair chance against how often it happened">
      ${grid}
      <line class="diag" x1="${sx(0)}" y1="${sy(0)}" x2="${sx(1)}" y2="${sy(1)}"/>
      <text class="ax" x="${sx(0.5)}" y="${H - 6}" text-anchor="middle">Fair chance we gave</text>
      <text class="ax" transform="translate(13 ${sy(0.5)}) rotate(-90)" text-anchor="middle">How often it happened</text>
      ${dots}</svg>`;
}

function calibrationTable(cal) {
  const tr = cal.bins.map((b) => `<tr><th scope="row">${pct(b.low)} to ${pct(b.high)}</th><td>${b.n}</td>
    <td>${b.n ? pct(b.predicted) : "n/a"}</td><td>${b.n ? pct(b.actual) : "n/a"}</td></tr>`).join("");
  return `<details class="table-view"><summary>Show as a table</summary><div class="table-scroll"><table class="num">
    <thead><tr><th scope="col">Fair chance</th><th scope="col">Bets</th><th scope="col">Average fair chance</th><th scope="col">How often it won</th></tr></thead>
    <tbody>${tr}</tbody></table></div></details>`;
}

// --- sections -------------------------------------------------------------------------------------------------

function ledgerLine(l) {
  if (!l.entries) return `<div class="ledger-line"><span class="pill">Empty</span> The ledger has no entries yet.</div>`;
  return l.ok
    ? `<div class="ledger-line"><span class="pill win" aria-hidden="true">✓ Intact</span><span><b>Ledger check passed.</b> ${l.entries} ${l.entries === 1 ? "entry" : "entries"}, ${l.picks} pick${l.picks === 1 ? "" : "s"} (${l.open} waiting for a result). Every fingerprint matches. Latest: <span class="num">${esc(l.head)}</span>
       <button class="q" type="button" data-explain="ledger" aria-label="What is the ledger check?">?</button></span></div>`
    : `<div class="ledger-line bad"><span class="pill loss" aria-hidden="true">✕ Broken</span><span><b>Ledger check failed:</b> ${esc(l.problem)}.</span></div>`;
}

function activityLine(a, first) {
  if (!a) return "";
  // Most common first (the saved file keeps its keys in alphabetical order). A candidate can fail several rules.
  const rules = Object.entries(a.rejected_by_rule || {}).sort((x, y) => y[1] - x[1]).slice(0, 3).map(([k, n]) => `${RULES[k] || k} (${n})`).join(", ");
  const since = first ? new Date(first + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
  return `<p class="small muted">Since ${esc(since)}: ${a.pick_pulls} scheduled price check${a.pick_pulls === 1 ? "" : "s"} covering ${a.prices_checked.toLocaleString("en-US")} prices.
    The agents flagged ${a.candidates} possible edge${a.candidates === 1 ? "" : "s"}, and ${a.passed} passed the risk rules.${rules ? ` Most common reasons for turning one down: ${esc(rules)}.` : ""}</p>`;
}

function pickItem(p) {
  const started = new Date(p.commence_time) <= Date.now();
  const pill = p.status === "open" ? `<span class="pill">${started ? "Waiting for the result" : esc(countdown(p.commence_time))}</span>` : `<span class="pill ${p.result}">${RESULT[p.result] || esc(p.result)}</span>`;
  const graded = p.status === "graded"
    ? `<div class="sub">Result ${per100(p.return_per_100)} on a $100 bet. Closing line value ${p.clv_prob == null ? `n/a${p.close_note ? ` (${esc(p.close_note.toLowerCase())})` : ""}` : per100(100 * p.clv_prob)}.</div>` : "";
  return `<div class="item"><div class="top"><div class="title">${esc(p.bet)}</div>${pill}</div>
    <div class="sub">${esc(p.away_team)} at ${esc(p.home_team)} · ${esc(startTime(p.commence_time))}</div>
    <div class="sub">${esc(p.venue_name)} ${american(p.price_american)}, estimated edge ${per100(p.ev_per_100)} per $100. Ledger #${p.seq} · <span class="num">${esc(p.hash)}</span></div>
    ${graded}${p.retired ? `<div class="sub muted">From the retired first props model. Not counted in the agents' record.</div>` : ""}</div>`;
}

// Picks grouped by the day of their game (newest first), each day folded so the list stays short as days pass.
const dayKey = (iso) => { const d = new Date(iso); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
function picksByDay(picks) {
  if (!picks.length) return `<p class="small muted">None yet.</p>`;
  const days = new Map();
  for (const p of picks) {
    const k = dayKey(p.commence_time);
    if (!days.has(k)) days.set(k, []);
    days.get(k).push(p);
  }
  return [...days.entries()].sort((a, b) => (a[0] < b[0] ? 1 : -1)).map(([k, ps]) => {
    const label = new Date(`${k}T12:00:00`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
    const graded = ps.filter((p) => p.status === "graded" && p.result !== "void" && !p.retired);
    const w = graded.filter((p) => p.result === "win").length, l = graded.filter((p) => p.result === "loss").length;
    const pu = graded.length - w - l;
    const waiting = ps.filter((p) => p.status === "open").length;
    const ret = graded.length ? graded.reduce((s, p) => s + (p.return_per_100 || 0), 0) / graded.length : null;
    const live = ps.filter((p) => !p.retired).length;
    const bits = [`${live} pick${live === 1 ? "" : "s"}`];
    if (live < ps.length) bits.push(`${ps.length - live} retired`);
    if (graded.length) bits.push(`${w}–${l}${pu ? `–${pu}` : ""}`, `${per100(ret)} per $100`);
    if (waiting) bits.push(`${waiting} waiting`);
    return `<details class="day"><summary><span class="day-name">${esc(label)}</span><span class="day-sum">${bits.join(" · ")}</span></summary>
      <div class="day-list">${ps.sort((a, b) => b.seq - a.seq).map(pickItem).join("")}</div></details>`;
  }).join("");
}

const LOGIC_SPORTS = { basketball_nba: "NBA", americanfootball_nfl: "NFL", icehockey_nhl: "NHL",
  americanfootball_ncaaf: "College football", basketball_ncaab: "College basketball" };
const cents = (v) => `${(100 * v).toFixed(v < 0.1 ? 2 : 1).replace(/\.?0+$/, "")}¢`;
const count = (n) => Number(n || 0).toLocaleString("en-US");
const when = (t) => new Date(t).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

function arbItem(a) {
  const legs = a.legs.map((l) => `${l.contract.toUpperCase()} "${esc(l.title)}" at ${cents(l.price)}`).join(" + ");
  return `<div class="item"><div class="top"><div class="title">${esc(LOGIC_SPORTS[a.sport] || a.sport || "")} contradiction</div><span class="pill win">Logged</span></div>
    <div class="sub">${legs}. Cost with fees ${money(a.cost)} for a pair that pays at least $1.00, so ${money(a.profit)} profit per pair${a.contracts ? ` (${count(a.contracts)} on offer)` : ""}.</div>
    <div class="sub">Logged ${esc(when(a.logged_at))} · Ledger #${a.seq} · <span class="num">${esc(a.hash)}</span></div></div>`;
}

function logicSection(l) {
  if (!l) return "";
  const c = l.closest;
  const near = c ? (c.margin > 0
    ? `The closest call was ${esc(LOGIC_SPORTS[c.sport] || "a")} pair "${esc(c.legs[0])}" and "${esc(c.legs[1])}": ${cents(c.margin)} short of a free bet per $1, fees included.`
    : `The best one paid ${cents(-c.margin)} per $1 after fees: "${esc(c.legs[0])}" and "${esc(c.legs[1])}".`) : "";
  const last = l.last.at ? `<p class="small">Latest sweep, ${esc(when(l.last.at))}: <b>${count(l.last.markets)}</b> open Kalshi market${l.last.markets === 1 ? "" : "s"}, <b>${count(l.last.pairs)}</b> linked pair${l.last.pairs === 1 ? "" : "s"} checked.
    ${count(l.last.crossed)} pair${l.last.crossed === 1 ? "" : "s"} crossed before fees, <b>${count(l.last.arbs)}</b> after fees.</p>` : "";
  return `<p class="small muted">Linked Kalshi markets have to agree. "Wins by over 5.5" can't cost more than "wins by over 3.5". When they disagree by more than Kalshi's fees, buying both sides pays at least $1 for less than $1 <button class="q" type="button" data-explain="logic" aria-label="How does the Logic agent work?">?</button>. It covers every sport and player prop Kalshi lists here, at no cost, every 30 minutes.</p>
    ${last}
    <div class="stats">
      <div class="stat"><b>${count(l.runs)}</b><span>Checks since ${esc(l.since ? new Date(l.since).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "the start")}</span></div>
      <div class="stat"><b>${count(l.pair_checks)}</b><span>Pairs compared</span></div>
      <div class="stat"><b>${count(l.crossed)}</b><span>Crossed before fees</span></div>
      <div class="stat"><b>${count(l.found)}</b><span>Free bets after fees</span></div>
    </div>
    <p class="small">${near} ${l.found ? "" : "So far the prices have been consistent: Kalshi's fees are bigger than any gap. That's the honest result, and it's why this agent is a monitor, not a source of feed cards."}</p>
    <details class="table-view"><summary>Each check, latest sweep</summary><div class="table-scroll"><table class="num">
      <thead><tr><th scope="col">Check</th><th scope="col">Pairs</th><th scope="col">Crossed before fees</th><th scope="col">Free after fees</th><th scope="col">Closest, all checks (per $1)</th></tr></thead>
      <tbody>${l.checks.map((k) => `<tr><th scope="row">${esc(k.label)}</th><td>${count(k.pairs)}</td><td>${count(k.crossed)}</td><td>${count(k.arbs)}</td>
        <td>${k.tightest ? (k.tightest.margin > 0 ? `${cents(k.tightest.margin)} short` : `+${cents(-k.tightest.margin)}`) : "n/a"}</td></tr>`).join("")}</tbody></table></div></details>
    ${l.logged.length ? `<h3 class="small">In the ledger</h3>${l.logged.map(arbItem).join("")}` : ""}`;
}

const sign1 = (v) => (v == null ? "n/a" : `${v > 0 ? "+" : ""}${v.toFixed(1)}`);

function forecastItem(f) {
  const r = f.result;
  const mk = f.market || {};
  const status = r ? `<span class="pill">Final</span>` : `<span class="pill">${esc(countdown(f.commence_time))}</span>`;
  const score = r
    ? `<div class="sub">Final: ${esc(f.home_team)} ${r.margin > 0 ? "won" : r.margin < 0 ? "lost" : "tied"} by ${Math.abs(r.margin)}, total ${r.total}.
        ${r.brier != null && r.market_brier != null ? `Brier: Forecaster <b class="num">${r.brier.toFixed(3)}</b>, market <b class="num">${r.market_brier.toFixed(3)}</b>.` : ""}</div>` : "";
  return `<div class="item"><div class="top"><div class="title">${esc(f.away_team)} at ${esc(f.home_team)}</div>${status}</div>
    <div class="sub">${esc(f.home_team)} win: Forecaster <b class="num">${pct(f.home_win_prob)}</b>, sportsbooks <b class="num">${pct(mk.home_win_prob)}</b>.
      Margin ${sign1(f.home_margin)} vs ${sign1(mk.home_margin)}. Total ${f.total_points.toFixed(1)} vs ${mk.total_points == null ? "n/a" : mk.total_points.toFixed(1)}.</div>
    ${score}
    <div class="sub">Logged ${esc(when(f.forecast_at))} · Ledger #${f.seq} · <span class="num">${esc(f.hash)}</span></div></div>`;
}

function forecasterSection(f, recent) {
  if (!f) return "";
  const graded = f.compared
    ? `<div class="table-scroll"><table class="num small fc-table">
        <thead><tr><th scope="col"></th><th scope="col">Forecaster</th><th scope="col">Sportsbooks</th><th scope="col">Forecaster closer in</th></tr></thead>
        <tbody>
        <tr><th scope="row">Who wins: Brier <button class="q" type="button" data-explain="brier" aria-label="What is a Brier score?">?</button></th><td>${f.brier.toFixed(3)}</td><td>${f.market_brier.toFixed(3)}</td><td>${f.closer_win} of ${f.compared} games</td></tr>
        ${f.margin_games ? `<tr><th scope="row">Margin: average miss</th><td>${f.margin_error.toFixed(1)} pts</td><td>${f.market_margin_error.toFixed(1)} pts</td><td>${f.closer_margin} of ${f.margin_games} games</td></tr>` : ""}
        ${f.total_games ? `<tr><th scope="row">Total: average miss</th><td>${f.total_error.toFixed(1)} pts</td><td>${f.market_total_error.toFixed(1)} pts</td><td>${f.closer_total} of ${f.total_games} games</td></tr>` : ""}
        </tbody></table></div>
      <p class="small">${f.compared < 30 ? `Only ${f.compared} finished game${f.compared === 1 ? "" : "s"}, too few to tell much. ` : ""}Lower is better in every row.</p>`
    : `<p class="small">No forecast game has finished yet. Grades appear after the final scores.</p>`;
  return `<p class="small muted">An experiment <button class="q" type="button" data-explain="forecaster" aria-label="What is the Forecaster?">?</button>. A language model forecasts each game from team stats and injury news, without seeing the odds. Each forecast goes into the ledger before the game, next to the sportsbooks' view at that moment. Research says the market usually wins this contest.</p>
    <div class="stats">
      <div class="stat"><b>${count(f.forecasts)}</b><span>Forecasts logged</span></div>
      <div class="stat"><b>${count(f.graded)}</b><span>Games finished</span></div>
      <div class="stat"><b>${count(f.open)}</b><span>Waiting for a result</span></div>
    </div>
    ${graded}
    ${recent.length ? `<details class="table-view"><summary>Latest forecasts</summary><div class="fc-list">${recent.map(forecastItem).join("")}</div></details>` : ""}`;
}

// --- props before and after the Dec 6 model fix (propsfix.py) --------------------------------------------------

function propsFixSection(f) {
  if (!f) return "";
  const [before, kept, dropped, after] = f.rows;
  const fixed = new Date(f.fix_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const compare = f.refit_ready && kept.n && dropped.n
    ? `<p class="small">The picks the fix would have kept returned <b class="num nowrap">${per100(kept.roi.mean)}</b> per $100 (${kept.wins}–${kept.losses}).
        The ones it drops returned <b class="num nowrap">${per100(dropped.roi.mean)}</b> (${dropped.wins}–${dropped.losses}).
        ${kept.n + dropped.n < 100 ? "Both groups are small, so this gap can't be told apart from luck yet. What the fix is judged on is the price: the model now agrees with the books it learns from." : ""}</p>` : "";
  const afterLine = after.picks
    ? `<p class="small">Since the fix: ${esc(record(after))}.</p>`
    : `<p class="small">No props pick since the fix. The fixed model hasn't found a Kalshi price that beats the sportsbooks by at least +$2 per $100.</p>`;
  const item = (d) => `<div class="item"><div class="top"><div class="title">${esc(d.bet)}</div>${d.result ? `<span class="pill ${d.result}">${RESULT[d.result] || esc(d.result)}</span>` : `<span class="pill">Waiting</span>`}</div>
    <div class="sub">First model ${per100(d.old_ev_per_100)} per $100. Fixed model ${d.fixed_ev_per_100 == null ? "no fair chance" : per100(d.fixed_ev_per_100)}${d.fixed_ev_per_100 == null ? ` (${esc(d.why)})` : ""}. Ledger #${d.seq}</div></div>`;
  return `<p class="small muted">On Dec 6 we found a flaw in the props model <button class="q" type="button" data-explain="propsfix" aria-label="What was wrong with the props model?">?</button>.
      For players without their own ladder of lines, it borrowed a spread that was too narrow for small stats like assists, so it saw edges that weren't there.
      The fixed model went live ${esc(fixed)}, and the first one was retired. Its ${before.picks} picks stay in the ledger, which can't be edited, and are graded as usual.
      They don't count toward the agents' record, because they came from a bug, not from the strategy.
      ${before.n ? `They went ${before.wins}–${before.losses}, ${per100(before.roi.mean)} per $100, so leaving them out doesn't flatter the record.` : ""}</p>
    ${f.refit_ready ? `<p class="small">We re-priced each earlier pick with the fixed model, on the same sportsbook prices and the same Kalshi price.
      It would have made <b>${kept.picks}</b> of the <b>${before.picks}</b>. The other ${dropped.picks} come out under +$2 per $100, most of them below zero.</p>` : `<p class="small muted">The re-pricing of the earlier picks runs with the next price check.</p>`}
    ${rangeChart(f.rows)}
    ${compare}
    ${afterLine}
    ${statsTable(f.rows)}
    ${f.dropped.length ? `<details class="table-view"><summary>Picks the fixed model drops (${f.dropped.length})</summary><div class="fc-list">${f.dropped.map(item).join("")}</div></details>` : ""}`;
}

const ENTRY_RESULT = { win: "Won", loss: "Lost", partial: "Paid 1.5x", void: "Refunded" };
const LEG_RESULT = { win: "hit", loss: "miss", tie: "tie", dnp: "didn't play" };

function entryItem(e) {
  const pill = e.status === "open" ? `<span class="pill">${esc(countdown(e.commence_time))}</span>`
    : `<span class="pill ${e.result === "partial" ? "win" : e.result}">${ENTRY_RESULT[e.result] || esc(e.result)}</span>`;
  const legs = e.legs.map((l) => `${esc(l.pick)} (${pct(l.fair_prob)}${l.result ? `, ${l.value == null ? "" : `${l.value}, `}${LEG_RESULT[l.result] || esc(l.result)}` : ""})`).join(" + ");
  return `<div class="item"><div class="top"><div class="title">PrizePicks 2-pick</div>${pill}</div>
    <div class="sub">${legs}</div>
    <div class="sub">Both hit ${pct(e.hit_prob)}, estimated edge ${per100(e.ev_per_100)} per $100${e.return_per_100 != null ? `. Returned ${per100(e.return_per_100)} per $100` : ""}${e.ev_at_close != null ? `. At the closing lines: ${per100(e.ev_at_close)}` : ""}.</div>
    <div class="sub">Logged ${esc(when(e.logged_at))} · Ledger #${e.seq} · <span class="num">${esc(e.hash)}</span></div></div>`;
}

function pickemSection(p) {
  if (!p) return "";
  const t = p.tally;
  const legs = p.legs;
  const scan = t ? `<p class="small">Since ${esc(new Date(t.since).toLocaleDateString("en-US", { month: "short", day: "numeric" }))}, the agent priced
      <b>${count(t.legs)}</b> PrizePicks pick${t.legs === 1 ? "" : "s"} in ${count(t.runs)} check${t.runs === 1 ? "" : "s"}.
      ${t.legs ? `${pct(t.near_even / t.legs)} sat between 45% and 55%, ${count(t.over_break_even)} reached ${pct(p.break_even, 1)}.` : ""}
      ${t.best ? `The most likely pick seen: ${esc(t.best.pick)} at ${pct(t.best.fair_prob, 1)}.` : ""}
      ${t.best_entry ? `The best pair seen was worth ${per100(t.best_entry.ev_per_100)} per $100.` : ""}</p>` : "";
  const graded = p.graded
    ? `<p class="small">Graded entries returned <b class="num">${per100(p.return_per_100.mean)}</b> per $100${p.return_per_100.low != null ? ` (95% range ${per100(p.return_per_100.low)} to ${per100(p.return_per_100.high)})` : ""}, against ${per100(p.expected_per_100)} expected.
        ${legs.n ? `Their picks hit <b>${legs.hit_rate == null ? "n/a" : pct(legs.hit_rate)}</b> of ${legs.n}, against an average fair chance of ${pct(legs.avg_fair)}.` : ""}
        ${p.closing_ev.n ? `At the sportsbooks' closing lines, the entries were worth ${per100(p.closing_ev.mean)} per $100 on average.` : ""}
        ${legs.beat_close.n ? `PrizePicks' line moved toward the pick before the start on ${pct(legs.beat_close.share)} of the picks where it moved.` : ""}</p>`
    : "";
  return `<p class="small muted">PrizePicks pays 3x when both picks hit, so each pick needs ${pct(p.break_even, 1)} <button class="q" type="button" data-explain="breakeven" aria-label="Why 57.7%?">?</button>.
      The agent prices every PrizePicks line with the sportsbooks' own lines, and logs an entry when two picks from different games clear the bar <button class="q" type="button" data-explain="pickem" aria-label="How does the Pick'em agent work?">?</button>. Picking at random loses ${money(-p.random_per_100)} per $100.</p>
    <div class="stats">
      <div class="stat"><b>${count(p.entries)}</b><span>Entries logged</span></div>
      <div class="stat"><b>${p.graded ? `${p.wins}–${p.losses}${p.partial ? `–${p.partial}` : ""}` : "0"}</b><span>${p.graded ? `Won–lost${p.partial ? "–half paid" : ""}` : "Graded"}</span></div>
      <div class="stat"><b>${count(p.open)}</b><span>Waiting for a result</span></div>
      <div class="stat"><b>${money(p.profit, { sign: true })}</b><span>Paper profit</span></div>
    </div>
    ${scan}
    ${graded}
    ${!p.entries && t && t.runs ? `<p class="small">No entry so far. PrizePicks' lines have stayed close to the sportsbooks', so no two picks cleared the bar. That's a result too: the claim that pick'em lines are soft hasn't shown up in these checks yet.</p>` : ""}
    ${p.recent.length ? `<details class="table-view"><summary>Latest entries</summary><div class="fc-list">${p.recent.map(entryItem).join("")}</div></details>` : ""}`;
}

function youSection(you) {
  const rows = [you.saves, you.passes, you.mock_roi];
  const anything = rows.some((r) => r.n);
  return `<h2 class="sb-h">How your swipes did</h2>
    <p class="small muted">Your saves and passes are graded at the price on the card, as if you'd bet $100 on each. ${you.waiting ? `${you.waiting} of your swipes are for games that haven't finished.` : ""}</p>
    ${anything ? rangeChart(rows) : `<p class="small">Nothing to grade yet. Swipe some cards in the feed, or place a mock bet, and come back after the games.</p>`}
    <div class="stats" style="margin-top:12px">
      <div class="stat"><b>${you.swipes}</b><span>Cards swiped</span></div>
      <div class="stat"><b>${you.mock_bets.settled}</b><span>Mock bets settled</span></div>
      <div class="stat"><b>${money(you.mock_bets.profit, { sign: true })}</b><span>Mock bet profit</span></div>
      <div class="stat"><b>${you.mock_bets.open}</b><span>Mock bets open</span></div>
    </div>`;
}

// A folded section with its title and a one-line hint of what's inside.
function more(title, hint, inner) {
  return `<details class="sb-more"><summary><span class="sb-more-title">${esc(title)}</span><span class="sb-more-hint">${esc(hint)}</span></summary>
    <div class="sb-more-body">${inner}</div></details>`;
}

// The short answer, at the top: did the agents make money, and is it more than luck?
function summaryBox(s, ledger) {
  const all = s.rows.find((r) => r.key === "agents") || s.rows.find((r) => r.kind === "agent");
  const random = s.rows.find((r) => r.key === "random");
  if (!all || !all.n) return "";
  const m = all.roi.mean;
  const clv = all.clv && all.clv.n ? `They got a better price than the closing price on <b>${pct(all.beat_close)}</b> of picks
    <button class="q" type="button" data-explain="clv" aria-label="What is the closing price?">?</button>, the usual early sign of a real edge.` : "";
  return `<div class="sb-summary">
    <p class="sb-q">If you'd bet $100 on every agent pick</p>
    <div class="sb-big"><b class="${m < 0 ? "down" : "up"}">${money(m, { sign: true })}</b><span>on each bet, on average</span></div>
    <div class="stats">
      <div class="stat"><b>${all.wins}–${all.losses}${all.pushes ? `–${all.pushes}` : ""}</b><span>Won–lost, ${all.n} graded</span></div>
      <div class="stat"><b>${money(all.profit, { sign: true })}</b><span>Total on $100 bets</span></div>
      ${random && random.roi.n ? `<div class="stat"><b>${money(random.roi.mean, { sign: true })}</b><span>A random side, per $100</span></div>` : ""}
    </div>
    <p class="small">${esc(plainVerdict(all))} ${clv}</p>
    <p class="tiny muted">${all.open ? `${all.open} pick${all.open === 1 ? "" : "s"} waiting for a result. ` : ""}${ledger.ok ? "The ledger check passed: no pick was changed or added after its game." : ""}</p>
  </div>`;
}

// The popup for one row of the chart: what it is, how it picks, how it did, and its latest picks.
function openRow(r, picks) {
  const info = INFO[r.key];
  if (!info) return;
  const name = info.name || r.label;
  const group = r.key === "agents" ? null : r.key.startsWith("scout:") ? r.key.slice(6) : null;
  const mine = r.key === "agents" ? picks : group ? picks.filter((p) => p.group === group) : [];
  const graded = r.roi.n
    ? `<div class="stats">
        <div class="stat"><b>${r.key === "random" ? r.roi.n : `${r.wins}–${r.losses}${r.pushes ? `–${r.pushes}` : ""}`}</b><span>${r.key === "random" ? "Games" : "Won–lost"}</span></div>
        <div class="stat"><b class="${r.roi.mean < 0 ? "down" : "up"}">${per100(r.roi.mean)}</b><span>Per $100 bet</span></div>
        ${r.clv && r.clv.n ? `<div class="stat"><b>${r.beat_close == null ? "n/a" : pct(r.beat_close)}</b><span>Beat the closing price</span></div>` : ""}
      </div>` : "";
  const html = `<p class="sb-kind">${esc(info.kind)}</p><h2>${esc(name)}</h2>
    <p class="prose">${esc(info.what)}</p>
    <h3 class="small">How it picks</h3><p class="prose small">${esc(info.how)}</p>
    ${info.paper ? `<p class="small muted">The research: <a href="${esc(info.paper.url)}" target="_blank" rel="noopener">${esc(info.paper.title)}</a>. ${esc(info.paper.text)}</p>` : ""}
    <h3 class="small">How it did</h3>
    ${graded}
    <p class="small">${esc(plainVerdict(r))}${r.open ? ` ${r.open} more waiting for a result.` : ""}</p>
    ${mine.length ? `<h3 class="small">Latest picks</h3><div class="fc-list">${mine.slice(0, 5).map(pickItem).join("")}</div>` : ""}
    <div class="actions">${info.explain ? `<button class="btn" type="button" data-explain="${esc(info.explain)}">More on this</button>` : ""}
      <a class="btn" href="#/how">How it works</a><button class="btn primary" type="button" data-close>Close</button></div>`;
  const sheet = openSheet(html, { label: name });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
  sheet.querySelector("a[href='#/how']").addEventListener("click", () => closeSheet());
  const ex = sheet.querySelector("[data-explain]");
  if (ex) ex.addEventListener("click", () => explain(ex.dataset.explain));
}

export async function render(view, { isCurrent, onShow, onHide }) {
  let data = await api.scoreboard();
  if (!isCurrent()) return;
  let sport = "all";
  let fetchedAt = Date.now();

  const draw = () => {
    const s = data.by_sport[sport];
    const agents = s.rows.filter((r) => r.kind === "agent");
    const noPicks = agents.every((r) => !r.n && !r.open);
    const cal = s.calibration;
    const ab = s.agent_brier;
    const built = data.baselines.built_at
      ? new Date(data.baselines.built_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : null;
    view.innerHTML = `<div class="page sb">
      <h1>Scoreboard</h1>
      <p class="lede">Did the agents' picks make money? Every pick is locked in before the game and graded by code after it, next to simple ways of betting the same games.</p>
      <div class="seg sb-filter" role="group" aria-label="Sport">${data.sports.map((o) =>
        `<button type="button" data-sport="${esc(o.key)}" aria-pressed="${o.key === sport}">${esc(o.name)}</button>`).join("")}</div>

      ${summaryBox(s, data.ledger)}

      <h2 class="sb-h">Agent by agent</h2>
      <p class="small muted">Each row is one agent, or a simple way of betting the same games for comparison. The dot is the average
        profit or loss on a $100 bet <button class="q" type="button" data-explain="roi" aria-label="What is profit per $100 bet?">?</button>.
        The bar is the 95% range <button class="q" type="button" data-explain="range" aria-label="What is the 95% range?">?</button>: where the true average
        likely sits. A bar that crosses $0 can't be told apart from luck yet. <b>Tap a row</b> to see what it is.</p>
      ${noPicks ? `<div class="notice warn">No agent picks yet. Since the first price check, no price has cleared the risk rules. That's the honest result so far: the main lines have been efficient. The rows below show what simple strategies did on the same games.</div>` : ""}
      ${rangeChart(s.rows)}
      ${statsTable(s.rows)}
      <p class="tiny muted">Comparison rows use the last scheduled price check before each game, at the best price among the US sportsbooks we track (not Kalshi).
        ${built ? `Updated ${esc(built)} from ${s.games} finished game${s.games === 1 ? "" : "s"}.` : "No finished games have been graded yet."}</p>

      ${youSection(data.you)}

      <h2 class="sb-h">Every pick, by game day</h2>
      <p class="small muted">Open a day to see each pick, its price, its result and its ledger entry.</p>
      ${picksByDay(data.picks.filter((p) => sport === "all" || p.sport === sport))}

      <h2 class="sb-h">Go deeper</h2>
      ${more("Can these grades be trusted?", "The tamper check, and how many prices the agents turned down", `${ledgerLine(data.ledger)}${activityLine(data.baselines.activity, data.baselines.first_day)}`)}
      ${more("Is the fair chance right?", cal.brier != null ? `Brier ${cal.brier.toFixed(3)} vs 0.250 for a coin flip` : "Not enough finished games yet", `
        <p class="small muted">Every card's expected value rests on the fair chance. If it's right, things we gave a 40% chance should happen about 40% of the time, so the dots should sit near the diagonal.</p>
        <div class="cal-wrap">${calibrationChart(cal)}</div>
        ${cal.brier != null ? `<p class="small">Brier score <b class="num">${cal.brier.toFixed(3)}</b> across ${cal.markets} bets <button class="q" type="button" data-explain="brier" aria-label="What is a Brier score?">?</button>. A coin flip scores 0.250. Lower is better.</p>` : ""}
        ${ab ? `<p class="small">On the agents' ${ab.n} graded pick${ab.n === 1 ? "" : "s"}: the fair chance scored <b class="num">${ab.fair.toFixed(3)}</b>, the picked book's own price scored <b class="num">${ab.price.toFixed(3)}</b>. If the fair chance keeps scoring lower, the prices the agents took really were off.</p>` : ""}
        ${calibrationTable(cal)}`)}
      ${s.props_fix ? more("The retired props model", "A flaw found on Dec 6, and what the fix changed", propsFixSection(s.props_fix)) : ""}
      ${s.forecaster ? more("Forecaster vs the market", s.forecaster.compared ? `Brier ${s.forecaster.brier.toFixed(3)} vs the market's ${s.forecaster.market_brier.toFixed(3)}. Lower is better` : "No finished games yet", forecasterSection(s.forecaster, (s.forecaster?.recent || []))) : ""}
      ${data.logic ? more("Logic agent", `${count(data.logic.found)} free bet${data.logic.found === 1 ? "" : "s"} after fees in ${count(data.logic.pair_checks)} pairs checked`, logicSection(data.logic)) : ""}
      ${sport === "all" && data.pickem ? more("PrizePicks agent", `${count(data.pickem.entries)} entr${data.pickem.entries === 1 ? "y" : "ies"} logged so far`, pickemSection(data.pickem)) : ""}
    </div>`;
  };
  draw();

  const rowsNow = () => {
    const sec = data.by_sport[sport];
    return [...sec.rows, ...(sec.props_fix ? sec.props_fix.rows : []), data.you.saves, data.you.passes, data.you.mock_roi];
  };
  const openKey = (key) => {
    const r = rowsNow().find((x) => x.key === key);
    if (!r) return;
    hide();
    openRow(r, data.picks.filter((p) => sport === "all" || p.sport === sport));
  };
  const onKeyRow = (e) => {
    const row = e.target.closest && e.target.closest(".rc-row[data-key]");
    if (row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openKey(row.dataset.key); }
  };
  const onClick = (e) => {
    const row = e.target.closest(".rc-row[data-key]");
    if (row && !e.target.closest("button, a")) { openKey(row.dataset.key); return; }
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.sport && t.dataset.sport !== sport) {
      sport = t.dataset.sport;
      const y = window.scrollY;
      draw();
      window.scrollTo(0, y);
      view.querySelector(`[data-sport="${CSS.escape(sport)}"]`)?.focus({ preventScroll: true });
    } else if (t.dataset.explain) {
      explain(t.dataset.explain);
    }
  };
  // hover and focus show the same details as a tooltip (the numbers are also on the page and in the tables)
  const tip = document.createElement("div");
  tip.className = "sb-tip";
  tip.hidden = true;
  document.body.appendChild(tip);
  let current = null;
  const place = () => {
    if (!current || !document.contains(current)) { tip.hidden = true; current = null; return; }
    const box = (current.querySelector(".mark, .dot") || current).getBoundingClientRect();
    const w = tip.offsetWidth;
    tip.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, box.left + box.width / 2 - w / 2))}px`;
    tip.style.top = `${Math.max(8, box.top - tip.offsetHeight - 10)}px`;
  };
  const show = (e) => {
    current = e.target.closest ? e.target.closest(".cal-dot, .rc-row:not(.rc-axis)") : null;
    if (!current) { tip.hidden = true; return; }
    tip.textContent = current.getAttribute("aria-label");
    tip.hidden = false;
    place();
  };
  const hide = () => { tip.hidden = true; current = null; };
  const follow = () => { if (current) place(); };      // focusing an element scrolls it into view: keep the tip on it
  view.addEventListener("click", onClick);
  view.addEventListener("keydown", onKeyRow);
  view.addEventListener("pointerover", show);
  view.addEventListener("focusin", show);
  view.addEventListener("pointerleave", hide);
  view.addEventListener("focusout", hide);
  window.addEventListener("scroll", follow, { passive: true });
  onHide(hide);
  // coming back after a couple of minutes: fetch new grades quietly, keeping the filter, open days and scroll
  onShow(async () => {
    if (Date.now() - fetchedAt < 120000) return;
    fetchedAt = Date.now();
    try {
      const fresh = await api.scoreboard();
      if (!isCurrent()) return;
      const open = [...view.querySelectorAll("details[open]")].map((d) => d.querySelector("summary")?.textContent);
      const y = window.scrollY;
      data = fresh;
      draw();
      for (const d of view.querySelectorAll("details")) if (open.includes(d.querySelector("summary")?.textContent)) d.open = true;
      if (!view.hidden) window.scrollTo(0, y);
    } catch { /* keep what's on screen */ }
  });
  return () => {
    view.removeEventListener("click", onClick);
    view.removeEventListener("keydown", onKeyRow);
    view.removeEventListener("pointerover", show);
    view.removeEventListener("focusin", show);
    view.removeEventListener("pointerleave", hide);
    view.removeEventListener("focusout", hide);
    window.removeEventListener("scroll", follow);
    tip.remove();
  };
}
