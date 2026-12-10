// The feed: one full-height card per screen that snaps like Reels. Scroll up and down to move.
// Drag a card right to save, left to pass (the card follows the finger, 30% of the width commits).
// Tap a card (or "More") to flip it: the back has everything we know about that bet.
// Buttons and keys do the same: ← pass, → save, ↑ ↓ move, Enter flips. Every swipe can be undone from the toast.
import { api } from "./api.js";
import { feedSwitch } from "./feedswitch.js";
import { american, ago, countdown, esc, evClass, money, pct, startTime } from "./format.js";
import { openMockBet } from "./mockbet.js";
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
const AGENTS = { price: "Price agent", market: "Market agent", props: "Props agent", forecaster: "Forecaster", pickem: "Pick'em agent" };
const isProp = (c) => String(c.market || "").startsWith("player_");
const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;
const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const when = (iso) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const clock = (iso) => new Date(iso).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }).toLowerCase();
const decOf = (a) => (a > 0 ? 1 + a / 100 : 1 + 100 / -a);
const dollars = (v) => `$${Math.round(v)}`;
const agoShort = (m) => (m == null ? "n/a" : m < 1 ? "now" : m < 90 ? `${Math.round(m)} min` : m < 36 * 60 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`);
// A "?" that opens a plain explanation (sheet.js GLOSSARY).
const q = (key, label) => `<button class="q" type="button" data-explain="${key}" aria-label="${esc(label)}">?</button>`;
const marketQ = (m) => (m === "h2h" ? q("moneyline", "What is a moneyline bet?") : m === "spreads" ? q("spread", "What is a spread?")
  : m === "totals" ? q("total", "What is a total?") : String(m || "").startsWith("player_") ? q("props", "What is a player prop?") : "");

let state = null;   // { cards, settings, book_options, sport_options, sportsbook_prices_at, passed }

// --- the front of a card -------------------------------------------------------------------------------------

// The agents' words: a trend from the results data and one pro and one con. Every number in them was
// checked by code against the card's facts or re-run SQL. The full list is on the back.
function wordsHtml(c) {
  const w = c.writeup;
  if (!w) return "";
  const t = w.trend;
  // The link sits outside the clamped sentence, so a short screen never cuts it off.
  const trend = t ? `<div class="trend"><p class="tq"><span class="wlabel">Trend</span> ${esc(t.sentence)}</p>
      <button class="link" type="button" data-trend>How we got this</button></div>` : "";
  // On the card, skip a point that only restates the trend shown just above it (the back shows every point).
  const repeats = (p) => t && p.facts.length && p.facts.every((f) => (f.text || "").startsWith(t.sentence));
  // With a stats snapshot on the front, the pros and cons move to the back (there isn't room for both).
  const pro = c.snapshot ? null : (w.pros || []).find((p) => !repeats(p));
  const con = c.snapshot ? null : (w.cons || []).find((p) => !repeats(p));
  const pc = (p, kind) => p ? `<p class="pc ${kind}"><span class="mark" aria-hidden="true">${kind === "pro" ? "+" : "−"}</span>
      <span class="sr">${kind === "pro" ? "For:" : "Against:"}</span> ${esc(p.text)}</p>` : "";
  if (!trend && !pro && !con) return "";
  return `<div class="words">${trend}${pc(pro, "pro")}${pc(con, "con")}</div>`;
}

// --- the stats snapshot: this exact bet in recent games (snapshot.py) --------------------------------------------
// Bars are drawn with plain HTML so they stretch to whatever room the card has without distorting the text.
// Green: the bet would have won. Gray: it would have lost. Light gray: landed exactly on the line. Every bar also
// has its value written on it, and the count is in the headline, so color is never the only cue.
const fmtN = (v) => (Math.round(v * 10) / 10).toString();
const day = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" });
const outcome = (h) => (h === true ? "hit" : h === false ? "miss" : "push");
const outWord = (h, floor = false) => (h === true ? "would have won" : h === false ? "would have lost" : floor ? "not known" : "push");

// What a "N of the last M" count leaves out, so the sentence accounts for every bar (same rules as snapshot.py):
// a player "exactly 4 in 4 of them", a spread "won by exactly 3 in 1", a moneyline "1 tie", a total "exactly 220 in 1".
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
function leftOut(games, kind, c, line) {
  const pushes = games.filter((g) => g.hit == null && !g.floor).length;
  const unknown = games.filter((g) => g.hit == null && g.floor).length;
  const parts = [];
  if (pushes) {
    if (kind === "h2h") parts.push(plural(pushes, "tie"));
    else if (kind === "spreads") parts.push(`${c.point < 0 ? "won" : "lost"} by exactly ${fmtN(Math.abs(c.point))} in ${pushes}`);
    else if (kind === "player") parts.push(`exactly ${fmtN(line)} in ${pushes} of them`);
    else parts.push(`exactly ${fmtN(line)} in ${pushes}`);
  }
  if (unknown) parts.push(`${plural(unknown, "game")} not known`);
  return parts.length ? ` (${parts.join(", ")})` : "";
}
// " (60%)" and " (exactly 40 in 1)" read as " (60%, exactly 40 in 1)".
const withRate = (rate, left) => (rate && left ? `${rate.slice(0, -1)}, ${left.slice(2)}` : rate + left);

function barsHtml(bars, line, { margin = false, codes = true, unit = "", lineLabel = null } = {}) {
  if (!bars.length) return "";
  const vals = bars.map((b) => b.value);
  let lo = margin ? Math.min(0, ...vals, line) : 0;
  let hi = Math.max(0, ...vals, line);
  const span = hi - lo || 1;
  hi += span * 0.2;                    // room for the value labels
  if (lo < 0) lo -= span * 0.2;
  const S = hi - lo;
  const y = (v) => ((v - lo) / S) * 100;
  const n = bars.length;
  const cols = bars.map((b, i) => {
    const v = b.value, h = Math.max(Math.abs(y(v) - y(0)), v === 0 ? 1.2 : 6);   // a 1-point win still shows as a green stub
    const bottom = v >= 0 ? y(0) : y(0) - h;               // hangs from the zero line, however short
    const label = v >= 0 ? `bottom:${(y(0) + h + 1).toFixed(1)}%` : `top:${(100 - (y(0) - h) + 1).toFixed(1)}%`;
    const shown = b.label ?? `${margin && v > 0 ? "+" : ""}${fmtN(v)}${b.floor ? "+" : ""}`;
    const tip = `${day(b.date)} ${b.home ? "vs" : "at"} ${b.opp}: ${b.label != null ? `${b.label}${unit}` : margin ? (v > 0 ? "won by " : v < 0 ? "lost by " : "tied ") + fmtN(Math.abs(v)) : fmtN(v) + (b.floor ? "+" : "") + unit}, ${outWord(b.hit, b.floor)}`;
    return `<div class="bcol" style="left:${(100 * i / n).toFixed(2)}%;width:${(100 / n).toFixed(2)}%" title="${esc(tip)}">
      <span class="bfill ${outcome(b.hit)}" style="bottom:${bottom.toFixed(1)}%;height:${h.toFixed(1)}%"></span>
      <span class="bval" style="${label}">${esc(shown)}</span></div>`;
  }).join("");
  const zero = margin ? `<span class="bzero" style="bottom:${y(0).toFixed(1)}%"></span>` : "";
  const ln = `<span class="bline" style="bottom:${y(line).toFixed(1)}%"><i>${esc(lineLabel ?? fmtN(line))}</i></span>`;
  const xs = codes ? `<div class="bx">${bars.map((b) => `<span title="${b.home ? "vs" : "at"} ${esc(b.opp)}">${esc(b.code || b.opp.slice(0, 3).toUpperCase())}</span>`).join("")}</div>` : "";
  return `<div class="bars" role="img" aria-label="${esc(`${n} games, oldest to newest: ${bars.map((b) => `${b.label ?? `${margin && b.value > 0 ? "+" : ""}${fmtN(b.value)}${b.floor ? "+" : ""}`} (${outWord(b.hit, b.floor)})`).join(", ")}. Line at ${lineLabel ?? fmtN(line)}.`)}">${zero}${cols}${ln}</div>${xs}`;
}

// A game total as a bar above or below the bet's line (zero), labeled with the total itself.
const totalBars = (games, line) => games.map((g) => ({ ...g, value: g.value - line, label: fmtN(g.value) }));

// The line in the card's own words: Kalshi's "10+" or "under 10", a sportsbook's "22.5".
const propLine = (c, s) => (c.venue === "kalshi" && s.line % 1 ? (s.side === "Over" ? `${Math.ceil(s.line)}+` : `under ${Math.ceil(s.line)}`) : fmtN(s.line));

function stripHtml(res) {
  return `<span class="hstrip">${res.map((h) => `<i class="${outcome(h)}" title="${outWord(h)}"></i>`).join("")}</span>`;
}

// Short screens: one row of squares (oldest to newest) instead of the bars.
const miniHtml = (s) => `<div class="snap-mini">${stripHtml(s.bars.map((b) => b.hit))}<span class="num">${s.hits}/${s.n_last}</span></div>`;

const formStrip = (form) => `<span class="strip mini">${form.slice().reverse().map((r) => `<span class="wl ${r === "W" ? "w" : r === "L" ? "l" : ""}">${r}</span>`).join("")}</span>`;

function snapHtml(c) {
  const s = c.snapshot;
  // No history for this player yet: say where the chance comes from instead, and what each of your books pays.
  if (!s) return isProp(c) ? `<div class="snap"><p class="snap-line">No past games for ${esc(c.player)} yet ${q("snapshot", "What are these past games?")}</p>
      ${c.fair_note ? `<p class="small snap-note">${esc(c.fair_note)}</p>` : ""}
      ${c.books.length ? `<p class="label" style="margin:6px 0 2px">Your books</p><div class="snap-books">${c.books.map((b) => `<span><b class="num">${american(b.price_american)}</b> ${esc(b.venue_name)}</span>`).join("")}</div>` : ""}</div>` : "";
  // The headline says what happened (and the count), the chips give the averages, the bars show each game.
  const head = (text) => `<p class="snap-line">${esc(text)} ${q("snapshot", "What are these past games?")}</p>`;
  if (s.kind === "player") {
    const unit = ` ${s.stat}`;
    const lineLabel = propLine(c, s);
    const vs = s.vs && s.vs.n ? `<span><b class="num">${fmtN(s.vs.avg)}</b> vs ${esc(s.opp_short)} (${s.vs.n})</span>` : "";
    return `<div class="snap">${head(s.headline)}
      <div class="snap-chips"><span><b class="num">${fmtN(s.season_avg)}</b> season avg</span>${s.n_season > 5 ? `<span><b class="num">${fmtN(s.last5_avg)}</b> last 5</span>` : ""}${s.n_season > s.n_last ? `<span><b class="num">${s.season_hits} of ${s.n_season}</b> this season</span>` : ""}${vs}</div>
      ${barsHtml(s.bars, s.line, { unit, lineLabel })}${miniHtml(s)}</div>`;
  }
  const [a, h] = s.teams;
  const teamChip = (t) => `<span><b>${esc(t.short)}</b> ${esc(t.record)} · ${esc(t.venue_record)} ${t.venue === "at home" ? "home" : "road"} ${formStrip(t.form)}</span>`;
  if (s.chart === "margin") {
    const focus = s.teams[s.focus], other = s.teams[1 - s.focus];
    const lineLabel = s.line === 0 ? "0" : `${s.line > 0 ? "+" : ""}${fmtN(s.line)}`;
    return `<div class="snap">${head(s.headline)}
      <div class="snap-chips teams">${teamChip(focus)}${teamChip(other)}</div>
      ${barsHtml(s.bars, s.line, { margin: true, lineLabel: c.market === "h2h" ? "win" : `needs ${lineLabel}` })}${miniHtml(s)}</div>`;
  }
  if (s.chart === "totals") {
    const rows = s.totals.map((p) => `<div class="trow"><b>${esc(p.short)}</b>${stripHtml(p.strip)}<span class="num">${p.hits}/${p.n}</span><span class="muted num">avg ${fmtN(p.avg_total)}</span></div>`).join("");
    const charts = s.totals.filter((p) => p.games && p.games.length).map((p) => `<div class="tchart">
        <p class="tlabel"><b>${esc(p.short)}</b> games: ${s.word} in ${p.hits} of ${p.n}${p.pushes ? `, exactly ${fmtN(s.line)} in ${p.pushes}` : ""}, average ${fmtN(p.avg_total)}</p>
        ${barsHtml(totalBars(p.games.slice(0, 10).reverse(), s.line), 0, { margin: true, lineLabel: fmtN(s.line) })}</div>`).join("");
    return `<div class="snap">${head(s.headline)}
      <div class="trows">${rows}</div>${charts ? `<div class="tcharts">${charts}</div>` : ""}</div>`;
  }
  return "";
}

// The back: the history in full, right after the price. A chart and the game log, open, for the last 10 games,
// the last 20 or the whole season (the buttons swap them in place), then the season's summary numbers.
const RANGES = [[10, "Last 10"], [20, "Last 20"], [0, "Season"]];
const histView = new WeakMap();             // card → { range, team } while its back is open

function histGames(s, v) {
  if (s.kind === "player" || s.chart === "margin") return s.games || [];
  if (s.chart === "totals") return (s.totals[v.team] || {}).games || [];
  return [];
}

function histBody(c, v) {
  const s = c.snapshot;
  const all = histGames(s, v);
  const shown = v.range ? all.slice(0, v.range) : all;
  const ranges = RANGES.filter(([k]) => k === 0 || k < all.length);
  const hits = shown.filter((g) => g.hit === true).length;
  const span = v.range && v.range < all.length ? `the last ${shown.length} games` : `${all.length} games this season`;
  const rate = shown.length ? ` (${Math.round(100 * hits / shown.length)}%)` : "";
  const kv = (rows) => `<div class="kv two">${rows.filter(Boolean).map(([k, val]) => `<div><span>${k}</span><b class="num">${val}</b></div>`).join("")}</div>`;
  const seg = (items, key, cur) => `<div class="seg small${items.length === 3 ? " three" : ""}" role="group">${items.map(([k, label]) =>
    `<button type="button" data-${key}="${k}" aria-pressed="${k === cur}">${esc(label)}</button>`).join("")}</div>`;
  const controls = `${s.chart === "totals" ? seg(s.totals.map((t, i) => [i, `${t.short} games`]), "team", v.team) : ""}
    ${ranges.length > 1 ? seg(ranges.map(([k, label]) => [k, k ? label : `Season (${all.length})`]), "range", v.range) : ""}`;
  const res = (g) => `<span class="res ${outcome(g.hit)}">${g.hit === true ? "Won" : g.hit === false ? "Lost" : g.floor ? "Not known" : "Push"}</span>`;
  const vsOpp = (g) => `${g.home ? "vs" : "at"} ${esc(g.code || g.opp)}`;
  const score = (g) => `${g.pf > g.pa ? "W" : g.pf < g.pa ? "L" : "T"} ${g.pf}–${g.pa}`;
  let head, chart, table, summary, note;
  if (s.kind === "player") {
    const stat = s.stat[0].toUpperCase() + s.stat.slice(1);
    const ph = /^(Over|Under) /.test(s.phrase) ? s.phrase[0].toLowerCase() + s.phrase.slice(1) : s.phrase;
    const left = leftOut(shown, "player", c, s.line);
    head = s.who ? `${esc(s.who)} has had ${esc(ph)} in ${hits} of ${span}${withRate(rate, left)}` : `${esc(s.phrase)} in ${hits} of ${span}${withRate(rate, left)}`;
    chart = barsHtml(shown.slice().reverse(), s.line, { codes: shown.length <= 20, unit: ` ${s.stat}`, lineLabel: propLine(c, s) });
    table = `<thead><tr><th scope="col">Date</th><th scope="col">Game</th><th scope="col">${esc(stat)}</th><th scope="col">This bet</th></tr></thead>
      <tbody>${shown.map((g) => `<tr><th scope="row">${esc(day(g.date))}</th><td>${vsOpp(g)}</td><td>${fmtN(g.value)}${g.floor ? "+" : ""}</td><td>${res(g)}</td></tr>`).join("")}</tbody>`;
    summary = kv([
      ["Season average", `${fmtN(s.season_avg)}`], ["Median", fmtN(s.median)], ["Last 5 average", fmtN(s.last5_avg)],
      ["High, low", `${fmtN(s.high)}, ${fmtN(s.low)}`],
      s.n_home && s.n_road ? ["Home, road", `${fmtN(s.home_avg)}, ${fmtN(s.road_avg)}`] : null,
      s.sd != null ? [`Swing ${q("sd", "What is the game to game spread?")}`, `± ${fmtN(s.sd)}`] : null,
      s.vs && s.vs.n ? [`vs ${esc(s.opp_short)}`, `${fmtN(s.vs.avg)} avg, ${s.vs.hits} of ${s.vs.n}`] : null,
      s.streak >= 2 ? ["Current run", `${s.streak} straight`] : null,
    ]);
    note = c.sport === "basketball_nba"
      ? `From Kalshi's settled player markets, so only games Kalshi listed.${shown.some((g) => g.floor) ? " A + means he cleared every Kalshi line, so only the floor is known." : ""}`
      : "From nflverse weekly player stats.";
  } else if (s.chart === "margin") {
    const f = s.teams[s.focus];
    const sp = c.market === "h2h" ? "" : (c.point > 0 ? `+${fmtN(c.point)}` : fmtN(c.point));
    const left = leftOut(shown, c.market, c, s.line);
    head = c.market === "h2h" ? `${esc(f.short)} have won ${hits} of ${span}${withRate(rate, left)}` : `${esc(f.short)} have covered ${sp} in ${hits} of ${span}${withRate(rate, left)}`;
    chart = barsHtml(shown.slice().reverse(), s.line, { margin: true, codes: shown.length <= 20, lineLabel: c.market === "h2h" ? "win" : `needs ${s.line > 0 ? "+" : ""}${fmtN(s.line)}` });
    table = `<thead><tr><th scope="col">Date</th><th scope="col">Game</th><th scope="col">Score</th><th scope="col">This bet</th></tr></thead>
      <tbody>${shown.map((g) => `<tr><th scope="row">${esc(day(g.date))}</th><td>${vsOpp(g)}</td><td>${score(g)}</td><td>${res(g)}</td></tr>`).join("")}</tbody>`;
    summary = kv([
      ["Record", `${esc(f.record)}`], [f.venue === "at home" ? "At home" : "On the road", esc(f.venue_record)],
      ["Average margin", `${f.avg_margin > 0 ? "+" : ""}${fmtN(f.avg_margin)}`],
      s.streak >= 2 ? ["Current run", `${s.streak} straight`] : null,
    ]);
    note = c.market === "h2h" ? "Wins only." : c.point < 0 ? `Covering ${fmtN(c.point)} means winning by more than ${fmtN(-c.point)}.` : `Covering +${fmtN(c.point)} means winning, or losing by less than ${fmtN(c.point)}.`;
  } else {
    const t = s.totals[v.team];
    const own = t.short.endsWith("s") ? `${t.short}'` : `${t.short}'s`;
    head = `${s.side} ${fmtN(s.line)} has hit in ${hits} of the ${esc(own)} ${v.range && v.range < all.length ? `last ${shown.length} games` : `${all.length} games this season`}${withRate(rate, leftOut(shown, "totals", c, s.line))}`;
    chart = barsHtml(totalBars(shown.slice().reverse(), s.line), 0, { margin: true, codes: shown.length <= 20, lineLabel: fmtN(s.line) });
    table = `<thead><tr><th scope="col">Date</th><th scope="col">Game</th><th scope="col">Score</th><th scope="col">Total</th><th scope="col">This bet</th></tr></thead>
      <tbody>${shown.map((g) => `<tr><th scope="row">${esc(day(g.date))}</th><td>${vsOpp(g)}</td><td>${score(g)}</td><td>${fmtN(g.value)}</td><td>${res(g)}</td></tr>`).join("")}</tbody>`;
    summary = kv(s.totals.map((x) => [`${esc(x.short)}, season`, `${s.word} in ${x.season_hits ?? x.hits} of ${x.n_season ?? x.n}, avg ${fmtN(x.season_avg ?? x.avg_total)}`]));
    note = "Each team's games, the combined score against this total.";
  }
  return `<p class="snap-line">${head}</p>${controls}
    <div class="bars-tall">${chart}</div>
    <div class="table-scroll hist-log"><table class="num small form-table">${table}</table></div>
    ${summary}
    <p class="tiny muted">${note} Regular-season games before this one. Context, not a prediction.</p>`;
}

function snapBackHtml(c) {
  const s = c.snapshot;
  if (!s) return isProp(c) ? sec("Past games", `<p class="small muted">Not enough of ${esc(c.player)}'s games in our results yet.</p>`) : "";
  if (!histGames(s, { team: s.focus ?? 0 }).length && s.chart !== "totals") return "";
  const v = { range: 10, team: 0 };
  histView.set(c, v);
  return sec(`Past games ${q("snapshot", "What are these past games?")}`, `<div class="hist-body">${histBody(c, v)}</div>`, "data-hist");
}

// The range and team buttons redraw the history in place.
function wireHist(root, c) {
  const box = root.querySelector("[data-hist]");
  if (!box || !c.snapshot) return;
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-range], button[data-team]");
    if (!b) return;
    const v = histView.get(c) || { range: 10, team: 0 };
    if (b.dataset.range !== undefined) v.range = Number(b.dataset.range);
    if (b.dataset.team !== undefined) v.team = Number(b.dataset.team);
    histView.set(c, v);
    box.querySelector(".hist-body").innerHTML = histBody(c, v);
  });
}

function tagFor(c) {
  if (c.kind === "edge") return { text: c.tag, cls: "edge", explain: c.scout === "props" ? "props" : "edgecard" };
  if (c.above_min) return { text: "Above your minimum", cls: "above", explain: "abovemin" };
  return { text: "Best price", cls: "", explain: "best" };
}

// The fair chance from the market: the sportsbooks' consensus (or the model built on their lines). On a
// Forecaster pick the card's own chance is the Forecaster's, so the front still shows the books' number.
const booksChance = (c) => (c.fair_source === "forecaster" ? c.market_fair_prob : c.fair_prob);
// The estimated edge every card shows: by that same sportsbooks' chance. A Forecaster pick's own number (by its
// chance) is often too good to be true, so it's named in words and on the back, never as the big number.
const shownEv = (c) => (c.fair_source === "forecaster" && c.market_ev_per_100 !== undefined ? c.market_ev_per_100 : c.ev_per_100);

function explainLine(c) {
  const ev = c.ev_per_100;
  if (c.kind === "edge") {
    if (c.edge_gone) return "";
    if (c.fair_source === "forecaster") return `Picked by the Forecaster, which says ${pct(c.fair_prob)}. The sportsbooks say ${pct(c.market_fair_prob)}, and the edge above uses theirs.`;
    if (c.scout === "props") return "Kalshi pays more than the sportsbooks' lines say it should. Picked by the Props agent.";
    return `This price pays more than the fair chance says it should. Picked by the ${AGENTS[c.scout] || "agents"}.`;
  }
  if (c.too_big) return "Edges over $12 per $100 are almost always a stale price or news. The agents skip these.";
  if (c.above_min) return `Not an agent pick. It clears your ${money(100 * state.settings.min_edge)} minimum. Agents need $2 and more checks.`;
  if (ev != null && ev >= 0) return "No agent pick, but your best price is about break-even or better.";
  return "No edge. Your best price, which loses a little on average: the books' cut.";
}

function frontHtml(c) {
  const edge = c.kind === "edge";
  const ev = shownEv(c);
  const n = c.books.length;
  const bestAmong = n > 1 ? `Best of ${n} of your books` : "Only at this book among yours";
  const tag = tagFor(c);
  const line = explainLine(c);
  return `<div class="face front">
    <div class="card-head">
      <div class="meta">${esc(c.league)} · ${esc(MARKET_NAMES[c.market] || c.market)} ${marketQ(c.market)} · ${esc(startTime(c.commence_time))} · <span data-countdown="${esc(c.commence_time)}">${esc(countdown(c.commence_time))}</span></div>
      <button class="tag ${tag.cls}" type="button" data-explain="${tag.explain}">${esc(tag.text)}</button>
    </div>
    <div>
      <div class="matchup">${esc(c.away_team)} at ${esc(c.home_team)}</div>
      <div class="bet">${esc(c.bet)}</div>
      <div class="where">at <b>${esc(c.venue_name)}</b>, <b class="num">${american(c.price_american)}</b> ${c.venue === "kalshi" ? q("kalshi", "What is Kalshi?") : q("american", "How do American odds work?")}</div>
    </div>
    ${c.edge_gone ? `<div class="edge-note">${esc(c.edge_note || "Edge gone")} ${q("edgegone", "What does edge gone mean?")}</div>` : ""}
    <div>
      <div class="label">${edge && !c.edge_gone ? "Estimated edge" : "Expected value"} <button class="q" type="button" data-explain="ev" aria-label="What is expected value?">?</button></div>
      <div class="big"><span class="value ${evClass(ev)}">${ev == null ? "n/a" : money(ev, { sign: true })}</span><span class="unit">per $100</span></div>
    </div>
    <div class="cells">
      <div class="cell"><span>Fair chance ${q("fair", "What is fair chance?")}</span><b>${pct(booksChance(c))}</b></div>
      <div class="cell"><span>$100 wins ${q("american", "What does a $100 bet win?")}</span><b>${dollars(100 * (c.price_decimal - 1))}</b></div>
      <div class="cell"><span>Checked ${q("checked", "How fresh are these prices?")}</span><b>${esc(agoShort(c.age_minutes))}${c.age_minutes >= 1 ? " ago" : ""}</b></div>
    </div>
    ${line ? `<p class="explain">${line}</p>` : ""}
    <div class="grow">${snapHtml(c)}</div>
    ${wordsHtml(c)}
    <div class="facts"><span>${c.stake ? `Paper stake <b>${money(c.stake)}</b> ${q("stake", "How is the paper stake set?")}` : esc(bestAmong)}</span><button class="btn ghost small more" type="button" data-flip aria-label="More about this bet: flip the card">More <span aria-hidden="true">↻</span></button></div>
    <div class="card-actions">
      <button class="btn" type="button" data-act="pass" aria-label="Pass">Pass</button>
      <button class="btn primary" type="button" data-act="mock">Mock bet</button>
      <button class="btn" type="button" data-act="save" aria-label="Save">Save</button>
    </div>
    <div class="card-foot">Paper bets only. 21+. Gambling problem? Call ${HELP}.</div>
  </div>`;
}

function cardHtml(c) {
  return `
  <article class="card ${c.kind === "edge" ? "edge" : ""} ${c.above_min ? "above" : ""} ${c.edge_gone ? "gone" : ""}" data-id="${esc(c.id)}" aria-label="${esc(c.bet)}, ${esc(c.venue_name)} ${american(c.price_american)}">
    <div class="flip">${frontHtml(c)}<div class="face back" inert></div></div>
    <div class="stamp save" aria-hidden="true">Save</div><div class="stamp pass" aria-hidden="true">Pass</div>
  </article>`;
}

// --- the back of a card --------------------------------------------------------------------------------------

const sec = (title, body, extra = "") => `<section class="bsec" ${extra}><h3>${title}</h3>${body}</section>`;

// The price in one picture: the fair chance as a bar, the price's break-even chance as a tick.
function priceBlock(c) {
  const fc = c.fair_source === "forecaster";
  const f = booksChance(c), imp = c.implied_prob;
  const good = f != null && f > imp;
  const ev = shownEv(c);
  const fairName = "Fair chance";
  const bar = f == null ? "" : `<div class="pbar" role="img" aria-label="${fairName} ${pct(f, 1)}. The price needs ${pct(imp, 1)} to break even.">
      <span class="pbar-fill ${good ? "good" : ""}" style="width:${(100 * f).toFixed(1)}%"></span>
      <span class="pbar-tick" style="left:${(100 * imp).toFixed(1)}%"></span></div>
    <div class="pbar-key"><span><i class="key-fill ${good ? "good" : ""}"></i>${fairName} <b class="num">${pct(f, 1)}</b></span>
      <span><i class="key-tick"></i>Break-even for this price <b class="num">${pct(imp, 1)}</b> ${q("implied", "What is the break-even chance?")}</span></div>`;
  const win = 100 * (c.price_decimal - 1);
  return `${bar}
    <div class="kv two">
      <div><span>Expected value ${q("ev", "What is expected value?")}</span><b class="num ${evClass(ev)}">${ev == null ? "n/a" : money(ev, { sign: true })} per $100</b></div>
      <div><span>A $100 bet ${q("american", "How do American odds work?")}</span><b class="num">wins ${money(win)}</b></div>
      ${fc ? `<div><span>The Forecaster says ${q("forecaster", "What is the Forecaster?")}</span><b class="num">${pct(c.fair_prob, 1)}, ${money(c.ev_per_100, { sign: true })} per $100</b></div>` : ""}
      <div><span>Chance it loses ${q("chancelose", "Why does a good bet still lose?")}</span><b class="num">${pct(f == null ? null : 1 - f)}</b></div>
      ${c.stake ? `<div><span>Paper stake ${q("stake", "How is the paper stake set?")}</span><b class="num">${money(c.stake)}</b></div>` : ""}
    </div>
    <p class="tiny muted">${fc ? `The sportsbooks' fair chance is ${good ? "above break-even too" : "below break-even, so by their numbers this loses a little"}. The Forecaster's own chance, ${pct(c.fair_prob)}, is above it. That's why it picked this. Its record is on the Scoreboard.`
      : good ? "The fair chance is above break-even, so this is worth more than it costs, on average."
      : "The fair chance is below break-even, so this loses a little on average."}</p>`;
}

// What each of the user's books pays on a $100 win, best first. One series, so no legend; every bar is labeled.
function booksBlock(c) {
  if (!c.books.length) return `<p class="small muted">None of your books offers this bet right now.</p>`;
  const wins = c.books.map((b) => 100 * (b.price_decimal - 1));
  const max = Math.max(...wins);
  return `<div class="hbars">${c.books.map((b, i) => `<div class="hbar ${i === 0 ? "best" : ""}">
      <span class="hb-name">${esc(b.venue_name)}</span>
      <span class="hb-track"><span class="hb-fill" style="width:${(100 * wins[i] / max).toFixed(1)}%"></span></span>
      <span class="hb-val num">${american(b.price_american)}</span></div>`).join("")}</div>
    <p class="tiny muted">What $100 wins at each book.${c.books.length > 1 ? " The top one is this card's price." : ""} Checked ${esc(ago(c.books[0].age_minutes))}.</p>`;
}

// How the line moved: the fair chance and the chance the best price implies, both in percent on one axis.
function moveChart(c) {
  const pts = (c.history || []).filter((h) => h.best_american != null && h.fair_prob != null);
  if (pts.length < 2) return "";
  const W = 320, H = 150, L = 34, R = 12, T = 12, B = 24;
  const imp = pts.map((p) => 1 / decOf(p.best_american)), fair = pts.map((p) => p.fair_prob);
  let lo = Math.min(...imp, ...fair), hi = Math.max(...imp, ...fair);
  const padY = Math.max(0.01, (hi - lo) * 0.25);
  lo = Math.max(0, lo - padY); hi = Math.min(1, hi + padY);
  const x = (i) => L + (i * (W - L - R)) / (pts.length - 1);
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const path = (vs) => vs.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const ticks = [lo, (lo + hi) / 2, hi].map((v) => `<line class="mg" x1="${L}" x2="${W - R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}"/>
      <text class="mt" x="${L - 5}" y="${(y(v) + 3.5).toFixed(1)}" text-anchor="end">${(100 * v).toFixed(0)}%</text>`).join("");
  const last = pts.length - 1;
  const data = JSON.stringify(pts.map((p, i) => [p.at, fair[i], imp[i], p.best_american]));
  return `<div class="mchart" data-points='${esc(data)}'>
    <div class="mkey"><span><i class="key-line fair"></i>Fair chance</span><span><i class="key-line imp"></i>Break-even of the best price</span></div>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Fair chance from ${pct(fair[0])} to ${pct(fair[last])}, and the best price's chance from ${pct(imp[0])} to ${pct(imp[last])}, over ${pts.length} price checks">
      ${ticks}
      <path class="ml imp" d="${path(imp)}"/><path class="ml fair" d="${path(fair)}"/>
      <line class="mx" x1="${x(last)}" x2="${x(last)}" y1="${T}" y2="${H - B}"/>
      <circle class="md imp" cx="${x(last)}" cy="${y(imp[last])}" r="4"/><circle class="md fair" cx="${x(last)}" cy="${y(fair[last])}" r="4"/>
      <text class="mt" x="${L}" y="${H - 6}">${esc(clock(pts[0].at))}</text>
      <text class="mt" x="${W - R}" y="${H - 6}" text-anchor="end">${esc(clock(pts[last].at))}</text>
      <rect class="mhit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" tabindex="0" aria-label="Move along the chart to read each price check"/>
    </svg>
    <p class="mread small" aria-live="polite"></p>
  </div>
  <p class="tiny muted">Fair line above the price line: the price pays more than it should. Sportsbooks only${c.venue === "kalshi" ? ", not Kalshi" : ""}.</p>`;
}

function wireMoveChart(root) {
  const box = root.querySelector(".mchart");
  if (!box) return;
  const pts = JSON.parse(box.dataset.points);
  const svg = box.querySelector("svg"), hit = box.querySelector(".mhit"), read = box.querySelector(".mread");
  const [L, R, W] = [34, 12, 320];
  const mx = box.querySelector(".mx"), dots = box.querySelectorAll(".md");
  const T = 12, B = 24, H = 150;
  const ys = (v, lo, hi) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const all = pts.flatMap((p) => [p[1], p[2]]);
  let lo = Math.min(...all), hi = Math.max(...all);
  const padY = Math.max(0.01, (hi - lo) * 0.25);
  lo = Math.max(0, lo - padY); hi = Math.min(1, hi + padY);
  const show = (i) => {
    const p = pts[i];
    const xx = L + (i * (W - L - R)) / (pts.length - 1);
    mx.setAttribute("x1", xx); mx.setAttribute("x2", xx);
    dots[0].setAttribute("cx", xx); dots[0].setAttribute("cy", ys(p[2], lo, hi));
    dots[1].setAttribute("cx", xx); dots[1].setAttribute("cy", ys(p[1], lo, hi));
    read.innerHTML = `${esc(when(p[0]))}: fair chance <b>${pct(p[1], 1)}</b>, best price ${american(p[3])} needs <b>${pct(p[2], 1)}</b>`;
  };
  let cur = pts.length - 1;
  show(cur);
  const fromEvent = (e) => {
    const r = svg.getBoundingClientRect();
    const sx = ((e.clientX - r.left) / r.width) * W;
    return Math.max(0, Math.min(pts.length - 1, Math.round(((sx - L) / (W - L - R)) * (pts.length - 1))));
  };
  hit.addEventListener("pointermove", (e) => { cur = fromEvent(e); show(cur); });
  hit.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault(); e.stopPropagation();
    cur = Math.max(0, Math.min(pts.length - 1, cur + (e.key === "ArrowRight" ? 1 : -1)));
    show(cur);
  });
}

function pointsHtml(points, kind) {
  return points.map((p) => `<li class="pc ${kind}"><span class="mark" aria-hidden="true">${kind === "pro" ? "+" : "−"}</span>${esc(p.text)}</li>`).join("");
}

function wordsBackHtml(c) {
  const w = c.writeup;
  if (!w) return `<p class="small muted">${isProp(c) ? "The agents write up game lines, not player props." : "No write-up for this bet yet. The agents write after each sportsbook price check."}</p>`;
  const op = w.other_price;
  const other = op
    ? `<p class="small muted">Written for ${esc(op.venue_name || "another book")} ${american(op.price_american)}, not your price, so only the trend is shown.</p>`
    : (w.other_side ? `<p class="small muted">Written for another side of this game, so only its trend is shown.</p>` : "");
  const facts = [...new Set([...w.pros, ...w.cons].flatMap((p) => p.facts.map((f) => f.text)))];
  return `${w.summary ? `<p class="small wsum">${esc(w.summary)}</p>` : ""}${other}
    ${w.trend ? `<div class="trend"><p class="small" style="margin:0"><span class="wlabel">Trend</span> ${esc(w.trend.sentence)}</p><button class="link small" type="button" data-trend>How we got this</button></div>` : ""}
    ${w.pros.length ? `<p class="label">For</p><ul class="points tight">${pointsHtml(w.pros, "pro")}</ul>` : ""}
    ${w.cons.length ? `<p class="label">Against</p><ul class="points tight">${pointsHtml(w.cons, "con")}</ul>` : ""}
    ${facts.length ? `<details class="table-view"><summary>The facts behind these (${facts.length})</summary><ul class="facts-list small">${facts.map((f) => `<li>${esc(f)}</li>`).join("")}</ul></details>` : ""}
    <p class="tiny muted">An Advocate argues for, a Skeptic against, and an Editor trims. Code drops any point with a number its facts don't back.${w.written_at ? ` Written ${esc(when(w.written_at))}.` : ""}</p>`;
}

function pickHtml(c) {
  const p = c.pick;
  if (!p) return "";
  return `<div class="ledger-box">
      <p class="small" style="margin:0"><b>Agent pick, logged ${esc(when(p.logged_at))}.</b> ${esc(p.venue_name)} ${american(p.price_american)}, edge ${money(p.ev_per_100, { sign: true })} per $100, fair chance ${pct(p.fair_prob, 1)}.</p>
      <p class="tiny muted">Ledger #${p.seq} · <span class="num">${esc(p.hash)}</span> ${q("ledger", "What is the ledger?")}. Can't be changed later. Graded win or lose.</p>
    </div>`;
}

function kalshiHtml(c) {
  const r = c.venue_ref;
  if (!r || c.venue !== "kalshi") return "";
  return sec(`On Kalshi ${q("kalshi", "What is Kalshi?")}`, `<p class="small">Buy ${esc(r.contract.toUpperCase())} on <span class="num">${esc(r.ticker)}</span> at ${Math.round(r.ask * 100)}¢.
       The price above includes the taker fee${r.fee_per_100 != null ? ` of $${r.fee_per_100.toFixed(2)} per 100 contracts` : ""}.
       ${r.maker_price ? `A limit order at ${Math.round(r.maker_price * 100)}¢ would pay a lower fee, but it might not fill.` : ""}</p>`);
}

function howMadeHtml(c) {
  return sec("How these numbers are made", `${c.fair_note ? `<p class="small"><b>${c.fair_source === "forecaster" ? "This card's chance is the Forecaster's own estimate." : "This line's fair chance is from a model."}</b> ${esc(c.fair_note)}</p>` : ""}
    <p class="small">Fair chance: each sportsbook's cut removed, then the books averaged (Pinnacle and offshore books in, Kalshi never). Expected value compares it with the price. Code computes every number. A language model writes only the agents' sentences, and code checks their numbers.</p>`);
}

// popup: the same details in a sheet (My bets > Saved), with Mock bet and Close instead of the swipe buttons.
// Look-alike bets the feed folded into this card (feed.collapse_similar): the same team, total side or player
// stat at another line. Agent picks among them are still graded on the Scoreboard.
function similarHtml(c) {
  const sim = c.similar || [];
  if (!sim.length) return "";
  const who = (x) => (x.kind === "edge" ? `${AGENTS[x.scout] || "an agent"}${x.edge_gone ? ", edge gone" : ""}` : "best price");
  return `<p class="small"><b>Similar bets folded into this card:</b> ${sim.map((x) =>
    `${esc(x.bet)} at ${esc(x.venue_name)} <span class="num">${american(x.price_american)}</span> (${esc(who(x))})`).join(". ")}.
    ${sim.some((x) => x.kind === "edge") ? " Every agent pick still counts on the Scoreboard." : ""}</p>`;
}

function backHtml(c, popup = false) {
  const head = `<div class="back-head">
      ${popup ? "" : `<button class="btn small" type="button" data-flip aria-label="Flip back to the front"><span aria-hidden="true">↺</span> Back</button>`}
      <div class="back-title"><div class="meta">${esc(c.league)} · ${esc(MARKET_NAMES[c.market] || c.market)} ${marketQ(c.market)} · ${esc(startTime(c.commence_time))}</div>
        <div class="bt">${esc(c.bet)} <span class="muted">${esc(c.venue_name)} ${american(c.price_american)}</span></div></div>
    </div>`;
  const agents = `${pickHtml(c)}${similarHtml(c)}<div data-info="forecast"></div>${wordsBackHtml(c)}`;
  const body = [
    sec("The price", priceBlock(c)),
    snapBackHtml(c),
    isProp(c) ? sec(`Every line for ${esc(c.player)} ${q("props", "What is a player prop?")}`, `<div data-info="player"><p class="small muted">Loading the books' lines…</p></div>`) : "",
    sec("What the agents think", agents),
    sec(isProp(c) ? "The two teams" : "Team form", `<div data-info="form"><p class="small muted">Loading this season's results…</p></div>`),
    `<div data-info="news"></div>`,
    sec(`Prices at your books ${q("vig", "Why do prices differ between books?")}`, booksBlock(c)),
    (c.history || []).filter((h) => h.best_american != null).length >= 2 ? sec(`How the line moved ${q("linemove", "What is line movement?")}`, moveChart(c)) : "",
    kalshiHtml(c),
    howMadeHtml(c),
    `<p class="card-foot" style="margin:6px 0 2px">Paper bets only. 21+. Gambling problem? Call ${HELP}.</p>`,
  ].join("");
  const acts = popup
    ? `<button class="btn" type="button" data-close>Close</button><button class="btn primary" type="button" data-act="mock">Mock bet</button>`
    : `<button class="btn" type="button" data-act="pass" aria-label="Pass">Pass</button>
      <button class="btn primary" type="button" data-act="mock">Mock bet</button>
      <button class="btn" type="button" data-act="save" aria-label="Save">Save</button>`;
  return `${head}<div class="back-body">${body}</div><div class="back-actions card-actions">${acts}</div>`;
}

// The back of a card as a popup, for a saved bet: fetches the card as the feed would build it now.
export async function openCardDetails(saved) {
  const sheet = openSheet(`<div class="cardpop"><p class="muted small" style="padding:8px 4px">Loading this bet…</p></div>`,
    { label: `Details: ${saved.bet}`, wide: true });
  const box = sheet.querySelector(".cardpop");
  let card;
  try {
    const r = await api.card(saved.id, saved.bet_key);
    card = r.card;
    if (!sheet.isConnected) return;
    box.innerHTML = `${r.same_bet ? "" : `<p class="notice small">The side you saved isn't the best price at your books now. This is the same game and bet type.</p>`}${backHtml(card, true)}`;
  } catch (err) {
    if (!sheet.isConnected) return;
    box.innerHTML = `<p class="small" style="padding:8px 4px">${esc(err.message)}</p><div class="actions"><button class="btn" type="button" data-close>Close</button></div>`;
    sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
    return;
  }
  wireMoveChart(box);
  wireHist(box, card);
  loadInfo(box, card);
  box.addEventListener("click", (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if ("close" in t.dataset) return closeSheet();
    if (t.dataset.trend !== undefined) return openTrend(card, true);
    if (t.dataset.act === "mock") openMockBet(card, { books: card.books, other: card.other_side, pickSeq: card.pick_seq, cardId: saved.id });
  });
}

// --- the parts the back loads from /api/card-info ---------------------------------------------------------------

const rec = (r) => (r && r.n ? `${r.w}-${r.l}${r.t ? `-${r.t}` : ""}` : "n/a");
const signed = (v) => (v == null ? "n/a" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)}`);
const ordinal = (n) => `${n}${["th", "st", "nd", "rd"][(n % 100 - 20) % 10] || ["th", "st", "nd", "rd"][n % 100] || "th"}`;

function formHtml(form) {
  if (!form) return `<p class="small muted">No results for these teams in our results table yet.</p>`;
  const [a, h] = form.teams;
  const cell = (t, f) => (t ? f(t) : "n/a");
  const row = (label, f, hint = "") => `<tr><th scope="row">${label}${hint}</th><td>${cell(a, f)}</td><td>${cell(h, f)}</td></tr>`;
  const strip = (t) => (t ? `<span class="strip">${t.last.slice().reverse().map((g) => `<span class="wl ${g.result === "W" ? "w" : g.result === "L" ? "l" : ""}"
        title="${esc(when(g.date + "T17:00:00Z").split(",")[0])}: ${g.home ? "vs" : "at"} ${esc(g.opponent)}, ${g.pf}-${g.pa}">${g.result}</span>`).join("")}</span>` : "n/a");
  const nfl = a && a.ats;
  const short = (t) => (t ? esc(t.team.split(" ").slice(-1)[0]) : "");
  const lastLines = (t) => (t ? t.last.map((g) => `<li><span class="wl ${g.result === "W" ? "w" : g.result === "L" ? "l" : ""}">${g.result}</span> ${g.home ? "vs" : "at"} ${esc(g.opponent)} <b class="num">${g.pf}-${g.pa}</b> <span class="muted">${esc(new Date(g.date + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" }))}</span></li>`).join("") : "");
  return `<div class="table-scroll"><table class="form-table num small">
      <thead><tr><th scope="col"></th><th scope="col">${short(a)} <span class="muted">(away)</span></th><th scope="col">${short(h)} <span class="muted">(home)</span></th></tr></thead>
      <tbody>
        ${row("Record", (t) => rec(t.record))}
        ${row("Home or road", (t) => `${rec(t.venue_record)} ${t.home ? "home" : "road"}`)}
        ${row("Average margin", (t) => `${signed(t.avg_margin)}${t.margin_rank ? ` <span class="muted">(${ordinal(t.margin_rank)} of ${t.teams})</span>` : ""}`)}
        ${row("Points for, against", (t) => `${t.points_for.toFixed(1)}, ${t.points_against.toFixed(1)}`)}
        ${row("Last 5, oldest first", strip)}
        ${row("Streak", (t) => esc(t.streak || "n/a"))}
        ${row("Days of rest", (t) => String(t.rest_days))}
        ${nfl ? row(`Against the spread ${q("ats", "What does against the spread mean?")}`, (t) => `${t.ats.cover}-${t.ats.miss}${t.ats.push ? `-${t.ats.push}` : ""}`) : ""}
        ${nfl ? row("Over, under the total", (t) => `${t.ou.over}-${t.ou.under}${t.ou.push ? `-${t.ou.push}` : ""}`) : ""}
      </tbody></table></div>
    <details class="table-view"><summary>Last five games, with scores</summary>
      <div class="two-col"><div><p class="label">${a ? esc(a.team) : ""}</p><ul class="games">${lastLines(a)}</ul></div>
      <div><p class="label">${h ? esc(h.team) : ""}</p><ul class="games">${lastLines(h)}</ul></div></div></details>
    ${form.h2h.length ? `<p class="small"><b>Head to head since last season:</b> ${form.h2h.map((g) => `${esc(g.winner || "Tie")} won ${g.score} (${esc(new Date(g.date + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }))})`).join(". ")}.</p>` : ""}
    <p class="tiny muted">This season before this game, from final scores${nfl ? " (nflverse)" : ""}. Context, not a prediction.</p>`;
}

// Every line for one player: the props model's curve (chance of the over at each line) and each sportsbook's own
// no-vig chance as dots, with PrizePicks' line and this bet's line marked. One y axis: chance of the over.
function playerHtml(p, c) {
  if (!p) return `<p class="small muted">No sportsbook lines for this player right now.</p>`;
  const dots = p.books.filter((b) => b.over_fair != null);
  const xs = [...dots.map((b) => b.point), ...(p.model ? [p.model.points[0].x, p.model.points[p.model.points.length - 1].x] : []),
    ...(p.prizepicks != null ? [p.prizepicks] : []), ...(p.point != null ? [p.point] : [])];
  let chart = "";
  if (xs.length >= 2 && (dots.length || p.model)) {
    const W = 320, H = 170, L = 34, R = 12, T = 14, B = 26;
    let x0 = Math.min(...xs), x1 = Math.max(...xs);
    if (x1 === x0) { x0 -= 1; x1 += 1; }
    const padX = (x1 - x0) * 0.06; x0 -= padX; x1 += padX;
    const X = (v) => L + ((v - x0) / (x1 - x0)) * (W - L - R);
    const Y = (v) => T + (1 - v) * (H - T - B);
    const grid = [0, 0.5, 1].map((v) => `<line class="mg" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="mt" x="${L - 5}" y="${Y(v) + 3.5}" text-anchor="end">${100 * v}%</text>`).join("");
    const curve = p.model ? `<path class="ml fair" d="${p.model.points.map((q, i) => `${i ? "L" : "M"}${X(q.x).toFixed(1)} ${Y(q.over).toFixed(1)}`).join(" ")}"/>` : "";
    const pts = dots.map((b) => `<circle class="pdot" cx="${X(b.point).toFixed(1)}" cy="${Y(b.over_fair).toFixed(1)}" r="4.5"><title>${esc(b.name)} ${b.point}: over ${pct(b.over_fair, 1)} without the book's cut</title></circle>`).join("");
    const vline = (v, cls, label, anchor) => `<line class="${cls}" x1="${X(v)}" x2="${X(v)}" y1="${T}" y2="${H - B}"/><text class="mt strong" x="${X(v) + (anchor === "end" ? -4 : 4)}" y="${T + 9}" text-anchor="${anchor}">${label}</text>`;
    const thisLine = p.point != null ? vline(p.point, "mx solid", `This bet ${p.point}`, X(p.point) > W * 0.6 ? "end" : "start") : "";
    const ppLine = p.prizepicks != null && p.prizepicks !== p.point ? vline(p.prizepicks, "mx", `PrizePicks ${p.prizepicks}`, X(p.prizepicks) > W * 0.6 ? "end" : "start").replace(`y="${T + 9}"`, `y="${T + 22}"`) : "";
    const xt = [x0 + padX, (x0 + x1) / 2, x1 - padX].map((v) => `<text class="mt" x="${X(v)}" y="${H - 8}" text-anchor="middle">${(Math.round(v * 2) / 2).toFixed(1)}</text>`).join("");
    chart = `<div class="mkey">${p.model ? `<span><i class="key-line fair"></i>Props model</span>` : ""}<span><i class="key-dot"></i>A sportsbook's line, cut removed</span></div>
      <svg class="pchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Chance ${esc(p.player)} goes over each line of ${esc(p.stat)}: ${dots.length} sportsbook lines${p.model ? " and the props model's curve" : ""}">
        ${grid}${curve}${ppLine}${thisLine}${pts}${xt}</svg>
      <p class="tiny muted" style="margin-top:0">Across: the line (${esc(p.stat)}). Up: the chance of the over.${p.point != null && p.point % 1 ? ` This bet is the ${p.point} line: ${p.side === "Over" ? `${Math.ceil(p.point)} or more` : `${Math.floor(p.point)} or fewer`}.` : ""}${p.prizepicks != null ? ` PrizePicks lists ${p.prizepicks}.` : ""}</p>`;
  }
  const rows = p.books.map((b) => `<tr><th scope="row">${esc(b.name)}</th><td>${b.point}</td><td>${b.over_american != null ? american(b.over_american) : ""}</td><td>${b.under_american != null ? american(b.under_american) : ""}</td><td>${pct(b.over_fair, 1)}</td></tr>`).join("");
  const kal = p.kalshi.length ? `<details class="table-view"><summary>Kalshi's ladder (${p.kalshi.length} lines)</summary><div class="table-scroll"><table class="num small form-table"><thead><tr><th scope="col">Line</th><th scope="col">Over</th><th scope="col">Under</th></tr></thead>
      <tbody>${p.kalshi.map((k) => `<tr><th scope="row">${k.point}</th><td>${k.over_american != null ? american(k.over_american) : ""}</td><td>${k.under_american != null ? american(k.under_american) : ""}</td></tr>`).join("")}</tbody></table></div>
      <p class="tiny muted">Kalshi's prices include its fee. They're compared against the books, never averaged in.</p></details>` : "";
  const model = p.model ? `<p class="small">The props model centers ${esc(p.player)} at <b class="num">${p.model.mu.toFixed(1)}</b> ${esc(p.stat)}, give or take <b class="num">${p.model.sd.toFixed(1)}</b> (${esc(p.model.width_from)}).</p>` : "";
  const fairLine = p.fair ? `<p class="small">This bet's fair chance: <b class="num">${pct(p.fair.fair, 1)}</b>, ${p.fair.source === "consensus" ? `the average of ${p.fair.n_books} sportsbooks that offer this exact line` : "from the props model"}.</p>` : "";
  return `${chart}${fairLine}${model}
    <details class="table-view"><summary>Every sportsbook line (${p.books.length})</summary><div class="table-scroll"><table class="num small form-table">
      <thead><tr><th scope="col">Book</th><th scope="col">Line</th><th scope="col">Over</th><th scope="col">Under</th><th scope="col">Over, no cut</th></tr></thead>
      <tbody>${rows}</tbody></table></div></details>${kal}`;
}

function forecastHtml(f, c) {
  const mk = f.market || {};
  const fmtM = (v) => (v == null ? "n/a" : `${v > 0 ? "+" : ""}${v.toFixed(1)}`);
  const row = (label, mine, theirs) => `<tr><th scope="row">${label}</th><td>${mine}</td><td>${theirs}</td></tr>`;
  const byId = Object.fromEntries((f.facts || []).map((x) => [x.id, x.text]));
  byId.N1 = "Injury news from a web search (below)";
  const reasons = (f.reasons || []).map((r) => `<li class="pc"><span class="mark" aria-hidden="true">·</span><div>${esc(r.text)}
      <div class="cites">${r.facts.map((id) => `<span>${esc(byId[id] || id)}</span>`).join("")}</div></div></li>`).join("");
  const res = f.result;
  const resultLine = res ? `<p class="small"><b>Final:</b> ${esc(f.home_team)} by ${res.margin} (total ${res.total}).
      ${res.brier != null && res.market_brier != null ? `Brier score <button class="q" type="button" data-explain="brier" aria-label="What is a Brier score?">?</button>: Forecaster ${res.brier.toFixed(3)}, market ${res.market_brier.toFixed(3)} (lower is better).` : ""}</p>` : "";
  const mine = c.forecast && !isProp(c) ? c.forecast.bet_chance : null;
  const vs = mine != null ? `<div class="vs">
      <div class="vs-row"><span>Forecaster</span><span class="vs-track"><span class="vs-fill pen" style="width:${(100 * mine).toFixed(1)}%"></span></span><b class="num">${pct(mine)}</b></div>
      <div class="vs-row"><span>Sportsbooks</span><span class="vs-track"><span class="vs-fill gray" style="width:${(100 * c.market_fair_prob).toFixed(1)}%"></span></span><b class="num">${pct(c.market_fair_prob)}</b></div>
      <p class="tiny muted" style="margin:2px 0 0">The chance each gives this exact bet.</p></div>` : "";
  return `<p class="label">The Forecaster <button class="q" type="button" data-explain="forecaster" aria-label="What is the Forecaster?">?</button></p>
    ${vs}
    ${f.consistent ? "" : `<p class="small muted">Its chance and its margin disagree, so it makes no picks from this forecast.</p>`}
    <div class="table-scroll"><table class="num small fc-table"><thead><tr><th scope="col"></th><th scope="col">Forecaster</th><th scope="col">Sportsbooks</th></tr></thead>
      <tbody>${row(`${esc(f.home_team)} win`, pct(f.home_win_prob), pct(mk.home_win_prob))}
      ${row("Home margin", fmtM(f.home_margin), fmtM(mk.home_margin))}
      ${row("Total points", f.total_points.toFixed(1), mk.total_points == null ? "n/a" : mk.total_points.toFixed(1))}</tbody></table></div>
    ${resultLine}
    ${reasons ? `<details class="table-view"><summary>Its reasons (${f.reasons.length})</summary><ul class="points">${reasons}</ul></details>` : ""}
    <p class="tiny muted">Logged ${esc(when(f.forecast_at))}, before the game (ledger #${f.seq} · <span class="num">${esc(f.hash)}</span>). Confidence ${esc(f.confidence || "n/a")}. It never saw the odds, and code checked its numbers.</p>`;
}

// The Forecaster's news comes back as a short Markdown report: a heading per team, then one bullet per player
// ("**Name:** Out (knee) — note") and a few notes ("**Lineup note:** ..."). Parse it into teams, players with a
// status, and notes. Anything that doesn't fit is kept as a plain note, so no text is ever dropped.
const NEWS_STATUS = /\b(out for the season|out indefinitely|out|doubtful|questionable|day-to-day|game-time decision|probable|available|cleared|active|suspended|inactive|returning)\b/i;
const plainMd = (t) => String(t || "").replace(/\*\*|__|`/g, "").replace(/^\s*[*_]\s*|\s*[*_]\s*$/g, "").trim();
const capFirst = (t) => (t ? t[0].toUpperCase() + t.slice(1) : t);
const fmtStatus = (t) => capFirst(t.toLowerCase()).replace(/\bir\b/g, "IR").replace(/\bgtd\b/g, "GTD");

function statusKind(st) {
  const s = st.toLowerCase();
  if (/out|doubtful|suspended|inactive/.test(s)) return "bad";
  if (/questionable|day-to-day|game-time/.test(s)) return "warn";
  return "good";
}

export function parseNews(text) {
  const out = { teams: [], loose: [] };
  let cur = null;
  const team = (name) => { cur = { name, players: [], notes: [], group: null }; out.teams.push(cur); };
  const isStatus = (t) => { const m = t.match(NEWS_STATUS); return !!m && t.replace(/\s*\/\s*/g, " ").length <= 24 && m.index <= 1; };
  const isNotes = (t) => /lineup|note|update|news|outlook|other/i.test(t);
  for (const raw of String(text || "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean)) {
    if (/^([-*_]\s*){3,}$/.test(raw)) continue;                                      // a rule
    const head = raw.match(/^#{1,6}\s*(.+)$/) || raw.match(/^\*\*([^*]+)\*\*:?$/);
    if (head) {
      const h = plainMd(head[1]).replace(/:$/, "");
      // inside a team, "**Out**" or "**Lineup notes**" starts a group, not a new team
      if (cur && !raw.startsWith("#") && isStatus(h)) cur.group = h;
      else if (cur && !raw.startsWith("#") && isNotes(h)) cur.group = "notes";
      else team(h);
      continue;
    }
    const bullet = raw.match(/^(?:[*\-•]|\d+[.)])\s+(.*)$/);
    if (!bullet) {
      if (!/^here('s| is| are)\b/i.test(raw)) (cur ? cur.notes : out.loose).push({ text: plainMd(raw) });
      continue;
    }
    if (!cur) team("");
    const m = bullet[1].match(/^\*\*([^*]+?)\*\*\s*[:\-–—]?\s*(.*)$/);
    if (!m || cur.group === "notes") { cur.notes.push({ text: plainMd(bullet[1]) }); continue; }
    const name = m[1].trim().replace(/\s*[:\-–—]\s*$/, "");
    const rest = plainMd(m[2]).replace(/^[:\-–—]\s*/, "");
    if (isStatus(name)) {                                   // "**Questionable:** CB A, DT B" or "**Out:** None"
      if (/^none\b/i.test(rest) || !rest) cur.notes.push({ label: name, text: rest || "None" });
      else cur.players.push({ name: rest.replace(/\.$/, ""), status: fmtStatus(name), kind: statusKind(name), detail: "" });
      continue;
    }
    if (/lineup|note|starting|rotation|update|outlook|rest of/i.test(name) || !rest) {
      cur.notes.push({ label: name, text: rest });
      continue;
    }
    if (cur.group) {                                        // under an "**Out**" heading: the heading is the status
      const paren = rest.match(/^\(([^)]*)\)/);
      const after = (paren ? rest.slice(paren[0].length) : rest).replace(/^[\s.,;:—–-]+/, "").trim();
      cur.players.push({ name, status: fmtStatus(cur.group), kind: statusKind(cur.group),
                         detail: [capFirst(paren ? paren[1].trim() : ""), capFirst(after)].filter(Boolean).join(". ") });
      continue;
    }
    // The status is the words before the first "(" or spaced dash ("Day-to-day" keeps its own hyphens).
    const cut = rest.search(/\(|\s[—–-]\s/);
    let status = (cut >= 0 ? rest.slice(0, cut) : rest).replace(/^ruled\s+/i, "").replace(/[.;,:]+$/, "").trim();
    let tail = cut >= 0 ? rest.slice(cut) : "";
    if (!NEWS_STATUS.test(status) || status.length > 32) {
      const sm = rest.match(NEWS_STATUS);
      status = sm ? sm[0] : "";
      tail = rest;
    }
    const paren = tail.match(/\(([^)]*)\)/);
    const why = paren && tail.trim().startsWith("(") ? paren[1].trim() : "";
    const after = (why ? tail.replace(/\([^)]*\)/, "") : tail).replace(/^[\s.,;:—–-]+/, "").trim();
    cur.players.push({ name, status: status ? fmtStatus(status) : "", kind: status ? statusKind(status) : "",
                       detail: [capFirst(why), capFirst(after)].filter(Boolean).join(". ").replace(/\.\.$/, ".") });
  }
  return out;
}

// Google's search suggestion chips, as Google sends them, in a sandboxed frame. Their links have no target, so a
// click loaded Google inside the frame, and Google refuses to be framed: an error page. A base target opens every
// link in a new tab instead (the sandbox allows popups that leave it).
const searchDoc = (html) => `<base target="_blank">${html}`;

function newsHtml(f) {
  if (!f || !f.news || !f.news.text) return "";
  const parsed = parseNews(f.news.text);
  const side = (name) => (name === f.home_team ? "home" : name === f.away_team ? "away" : "");
  const note = (n) => `<p class="inote">${n.label ? `<b>${esc(n.label)}</b> ` : ""}${esc(n.text)}</p>`;
  const teams = parsed.teams.filter((t) => t.players.length || t.notes.length);
  const body = teams.length ? `<div class="nteams">${teams.map((t) => {
      const out = t.players.filter((p) => p.kind === "bad").length;
      const maybe = t.players.filter((p) => p.kind === "warn").length;
      const counts = [out && `${out} out`, maybe && `${maybe} questionable`].filter(Boolean).join(" · ");
      return `<div class="nteam">
        ${t.name ? `<div class="nteam-head"><span class="nteam-name">${esc(t.name)}${side(t.name) ? ` <span class="muted">(${side(t.name)})</span>` : ""}</span>${counts ? `<span class="tiny muted">${counts}</span>` : ""}</div>` : ""}
        ${t.players.length ? `<ul class="inj">${t.players.map((p) => `<li>
            <span class="ipl">${esc(p.name)}</span>${p.status ? `<span class="ist ${p.kind}">${esc(p.status)}</span>` : ""}
            ${p.detail ? `<span class="idt">${esc(p.detail)}</span>` : ""}</li>`).join("")}</ul>` : ""}
        ${t.notes.map(note).join("")}
      </div>`;
    }).join("")}</div>` : parsed.loose.length ? "" : `<div class="news small pre">${esc(f.news.text)}</div>`;
  const sources = (f.news.sources || []).filter((s) => s.url);
  return sec("Latest injury news", `<p class="tiny muted" style="margin-top:0">From the Forecaster's web search, ${esc(when(f.forecast_at))}. Not checked by code, so confirm with the team's report.</p>
    ${parsed.loose.map(note).join("")}${body}
    ${sources.length ? `<div class="srcs"><span class="tiny muted">Sources ${q("sources", "Where does the news come from?")}</span>${sources.map((s) => `<a class="src" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title || "source")}</a>`).join("")}</div>` : ""}
    ${f.news.search_html ? `<iframe class="search-chip" sandbox="allow-popups allow-popups-to-escape-sandbox" title="Google Search suggestions" srcdoc="${esc(searchDoc(f.news.search_html))}"></iframe>` : ""}`);
}

const infoCache = new Map();

async function loadInfo(back, c) {
  const put = (k, html) => { const el = back.querySelector(`[data-info="${k}"]`); if (el) el.innerHTML = html; };
  try {
    let info = infoCache.get(c.id);
    if (!info) {
      info = await api.cardInfo(c);
      infoCache.set(c.id, info);
    }
    put("form", formHtml(info.form));
    if (isProp(c)) put("player", playerHtml(info.player, c));
    if (info.forecast) put("forecast", forecastHtml(info.forecast, c));
    put("news", newsHtml(info.forecast));
  } catch (err) {
    put("form", `<p class="small muted">${esc(err.message)}</p>`);
    put("player", "");
  }
}

function openTrend(card, stacked = false) {
  const t = card.writeup && card.writeup.trend;
  if (!t) return;
  const cells = t.columns.map((col, i) => `<div class="row"><span class="num">${esc(col)}</span><b class="num">${esc(String(t.row[i]))}</b></div>`).join("");
  const sheet = openSheet(`<h2>How we got this trend</h2>
    <p class="trend-quote">${esc(t.sentence)}</p>
    <p class="small"><b>Context, not a prediction.</b> Past results describe past games. They don't tell you what happens next, and the price may already reflect them.</p>
    <p class="section-title">The query</p>
    <pre class="sql">${esc(t.sql)}</pre>
    <p class="section-title">What it returned</p>${cells}
    <p class="tiny muted">The Trend agent (a language model) wrote this query and the sentence with blanks. Code checked that the query only reads the results table, ran it, filled the blanks from the result, ran it again to confirm the same answer, and required at least ${esc(String(t.min_n || 6))} games. The model never types a number into the sentence.</p>
    <div class="actions"><button class="btn" type="button" data-close>Close</button></div>`, { label: "How we got this trend", stacked });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
}

// --- settings sheet ---------------------------------------------------------------------------------------

async function bringBack(onDone) {
  try {
    await api.resetFeed();
    toast("Passed cards are back");
    onDone();
  } catch (err) {
    toast(`That didn't work: ${err.message}`);
  }
}

function openSettings(onSaved) {
  const s = structuredClone(state.settings);
  const chips = (group, options, chosen) => options.map((o) =>
    `<button class="chip" type="button" data-group="${group}" data-key="${esc(o.key)}" aria-pressed="${chosen.includes(o.key)}">${esc(o.name)}</button>`).join("");
  const markets = Object.entries(BET_TYPES).map(([key, name]) => ({ key, name }));
  const passed = state.passed || 0;
  const sheet = openSheet(`
    <h2>Your feed</h2>
    <p class="muted small">The feed only shows bets at the books you pick, and prices each card at the best of them. PrizePicks has its own tab.</p>
    <fieldset><legend>Sportsbooks</legend><div class="chips">${chips("books", state.book_options.filter((o) => o.group !== "dfs"), s.books)}</div></fieldset>
    <fieldset><legend>Sports</legend><div class="chips">${chips("sports", state.sport_options, s.sports)}</div></fieldset>
    <fieldset><legend>Bet types</legend><div class="chips">${chips("markets", markets, s.markets)}</div></fieldset>
    <fieldset><legend>Your minimum edge: <span data-f="min"></span></legend>
      <input type="range" min="0" max="12" step="0.5" value="${(s.min_edge * 100).toFixed(1)}" aria-label="Minimum edge in dollars per $100">
      <p class="tiny muted" style="margin:4px 0 0">Cards worth at least this get "Above your minimum" and move up the feed. The agents log a pick only at $2 or more, whatever you choose here.</p></fieldset>
    <fieldset><legend>Best price cards</legend>
      <div class="seg" role="group" aria-label="Best price cards"><button type="button" data-best="1" aria-pressed="${s.show_best}">Show them</button><button type="button" data-best="0" aria-pressed="${!s.show_best}">Edges only</button></div></fieldset>
    <fieldset><legend>Passed cards</legend>
      <p class="small muted" style="margin:0 0 8px">${passed ? `You passed on ${passed} card${passed === 1 ? "" : "s"} for games that haven't started.` : "Cards you pass on leave the feed."} Bring them back any time. Your passes stay on the Scoreboard either way.</p>
      <button class="btn small" type="button" data-reset>Bring back passed cards</button></fieldset>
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
    } else if ("reset" in t.dataset) {
      closeSheet();
      bringBack(onSaved);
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

export async function render(view, { actions, isCurrent, isActive, reload }) {
  const data = await api.feed();
  if (!isCurrent()) return;
  state = data;
  const rerender = () => reload();
  actions.innerHTML = `<button class="icon-btn" type="button" id="open-settings" aria-label="Feed settings: books, sports, bet types, passed cards">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg></button>`;
  actions.querySelector("#open-settings").addEventListener("click", () => openSettings(rerender));
  feedSwitch(actions, "feed");

  const cards = data.cards.slice();
  view.innerHTML = `<div class="reel" id="reel" tabindex="0" aria-label="Bet cards. Scroll for the next card. Tap a card for more."></div>`;
  const reel = view.querySelector("#reel");
  const byId = new Map(cards.map((c) => [c.id, c]));
  let history = [];          // swipes for undo: {card, index, action}
  let selAtDown = "";        // the text selection when the pointer went down: a tap that ends with a new one is a selection
  let lastDrag = 0;          // a click right after a drag is the end of the drag, not a tap

  function slideFor(c) {
    const s = document.createElement("section");
    s.className = "slide";
    s.innerHTML = cardHtml(c);
    return s;
  }

  function emptySlide() {
    const books = data.settings.books.filter((b) => b !== "prizepicks").length;
    const passed = data.passed || 0;
    const s = document.createElement("section");
    s.className = "slide";
    s.dataset.empty = "1";
    s.innerHTML = `<div class="empty" style="align-self:center"><h2>${cards.length ? "That's every card" : "No cards right now"}</h2>
      <p>${cards.length ? "You've seen every bet at your books." : "There are no upcoming games at your " + books + " book" + (books === 1 ? "" : "s") + " with the sports and bet types you picked."}
      Game lines arrive at 11 am, 3 pm and 6 pm Eastern, and before each game. Player props arrive in the morning and about 3 hours before each game.</p>
      <div class="empty-acts">${passed ? `<button class="btn primary" type="button" data-reset>Bring back ${passed} passed card${passed === 1 ? "" : "s"}</button>` : ""}
      <button class="btn" type="button" data-open-settings>Change books and sports</button></div></div>`;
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
  const elFor = (card) => reel.querySelector(`.card[data-id="${CSS.escape(card.id)}"]`);
  const scrollToIndex = (i, smooth = true) => {
    reel.scrollTo({ top: i * reel.clientHeight, behavior: smooth && !reduceMotion() ? "smooth" : "auto" });
  };

  // `focus`: move focus to the other face's flip button (keyboard use). A tap leaves focus alone.
  function flip(el, card, on = !el.classList.contains("flipped"), focus = false) {
    const front = el.querySelector(".front"), back = el.querySelector(".back");
    if (on && !back.dataset.built) {
      back.innerHTML = backHtml(card);
      back.dataset.built = "1";
      wireMoveChart(back);
      wireHist(back, card);
      loadInfo(back, card);
    }
    el.classList.toggle("flipped", on);
    front.inert = on;
    back.inert = !on;
    const target = on ? back.querySelector("[data-flip]") : front.querySelector("[data-flip]");
    if (focus && target) target.focus({ preventScroll: true });
    else if (!on) reel.focus({ preventScroll: true });
  }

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
    // A button or arrow key shows the stamp too, not just a drag.
    for (const s of el.querySelectorAll(".stamp")) s.style.opacity = s.classList.contains(action) ? 1 : 0;
    if (reduceMotion()) finish();
    else {
      el.classList.remove("dragging", "settle");
      el.classList.add("fly");
      el.style.transform = `translateX(${action === "save" ? 1.3 * w : -1.3 * w}px) rotate(${action === "save" ? 14 : -14}deg)`;
      setTimeout(finish, 240);
    }
    try {
      await api.swipe(card, action);
      if (action === "pass") state.passed = (state.passed || 0) + 1;
    } catch (err) {
      toast(`That ${action} wasn't recorded: ${err.message}`);
    }
  }

  async function undo() {
    const last = history.pop();
    if (!last) return;
    const { card, index } = last;
    if (last.action === "pass") state.passed = Math.max(0, (state.passed || 0) - 1);
    const at = Math.min(index, cards.length);
    cards.splice(at, 0, card);
    const slides = reel.querySelectorAll(".slide");
    reel.insertBefore(slideFor(card), slides[at] || null);
    scrollToIndex(at, false);
    try { await api.undo(card.id); } catch { /* the server may not have it yet; nothing else to do */ }
  }

  // --- drag to swipe (the front only: the back scrolls) ---
  let drag = null;
  function onDown(e) {
    selAtDown = String(window.getSelection() || "");
    if (e.button !== 0 && e.pointerType === "mouse") return;
    const el = e.target.closest(".card");
    if (!el || el.classList.contains("flipped") || e.target.closest("button, a, input, summary")) return;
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
    lastDrag = Date.now();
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
    const el = e.target.closest(".card");
    const card = el && byId.get(el.dataset.id);
    if (!t) {
      // A tap flips the card: the front to the back, and the back to the front. Not the end of a drag, a text
      // selection, a link, or a part of the back you interact with (an open table, a chart, the search chip).
      const sel = String(window.getSelection() || "");
      if (!card || Date.now() - lastDrag <= 350 || (sel && sel !== selAtDown)) return;     // selecting text, not tapping
      if (e.target.closest(".front") && !e.target.closest("a, summary")) flip(el, card, true);
      else if (el.classList.contains("flipped") && e.target.closest(".back")
               && !e.target.closest("a, summary, details[open], svg, iframe, input, table, .mread, .bars, .bx")) flip(el, card, false);
      return;
    }
    if (t.dataset.reset !== undefined) return bringBack(rerender);
    if (t.dataset.openSettings !== undefined) return openSettings(rerender);
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (!card) return;
    if (t.dataset.flip !== undefined) {
      flip(el, card, !el.classList.contains("flipped"), e.detail === 0);      // detail 0: Enter or Space on the button
    } else if (t.dataset.trend !== undefined) {
      openTrend(card);
    } else if (t.dataset.act === "mock") {
      openMockBet(card, { books: card.books, other: card.other_side, pickSeq: card.pick_seq, cardId: card.id });
    } else if (t.dataset.act) {
      act(card, t.dataset.act, el);
    }
  });

  function onKey(e) {
    if (!isActive() || sheetOpen() || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.target.closest && e.target.closest("input, textarea, select, .mhit, .ask-pane")) return;
    const i = currentIndex();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (e.target.closest && e.target.closest(".back-body")) return;      // scrolling the back of a card
      e.preventDefault();
      if (e.key === "ArrowUp" && i === 0 && reel.scrollTop <= 2) { location.hash = "#/home"; return; }   // above the first card: home
      scrollToIndex(Math.max(0, Math.min(cards.length, i + (e.key === "ArrowDown" ? 1 : -1))));
    } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      const card = currentCard();
      const el = card && elFor(card);
      if (!el) return;
      e.preventDefault();
      act(card, e.key === "ArrowRight" ? "save" : "pass", el);
    } else if ((e.key === "Enter" || e.key === "f") && e.target === reel) {
      const card = currentCard();
      const el = card && elFor(card);
      if (!el) return;
      e.preventDefault();
      flip(el, card, !el.classList.contains("flipped"), true);
    } else if (e.key === "Escape") {
      const el = reel.querySelector(".card.flipped");
      if (el) flip(el, byId.get(el.dataset.id), false, true);
    } else if ((e.key === "z" || e.key === "u") && history.length) {
      undo();
    }
  }
  document.addEventListener("keydown", onKey);

  // Above the first card is home: pull down (touch) or scroll up (wheel) once more when already at the top.
  // "Already" matters: a scroll that just arrived at the first card doesn't carry on to home.
  const hint = document.createElement("div");
  hint.className = "pull-home";
  hint.setAttribute("aria-hidden", "true");
  view.appendChild(hint);
  const PULL = 80;
  let topSince = performance.now() - 1000;
  reel.addEventListener("scroll", () => {
    if (reel.scrollTop <= 2) { if (topSince == null) topSince = performance.now(); } else topSince = null;
  }, { passive: true });
  const settled = (ms) => topSince != null && performance.now() - topSince > ms;
  function showHint(amount) {
    const k = Math.min(1, amount / PULL);
    hint.textContent = k >= 1 ? "Release for home" : "Pull for home";
    hint.classList.toggle("ready", k >= 1);
    hint.style.opacity = String(k);
    hint.style.transform = `translate(-50%, ${(-40 + 46 * k).toFixed(0)}px)`;
  }
  const hideHint = () => { hint.style.opacity = "0"; hint.style.transform = "translate(-50%, -40px)"; };
  const goHome = () => { hideHint(); if (isActive()) location.hash = "#/home"; };
  let pullY = null, pulled = 0;
  reel.addEventListener("touchstart", (e) => {
    pullY = e.touches.length === 1 && settled(250) && !e.target.closest(".back-body, .flipped") ? e.touches[0].clientY : null;
    pulled = 0;
  }, { passive: true });
  reel.addEventListener("touchmove", (e) => {
    if (pullY == null) return;
    pulled = e.touches[0].clientY - pullY;
    if (pulled > 8 && reel.scrollTop <= 2) showHint(pulled); else hideHint();
  }, { passive: true });
  reel.addEventListener("touchend", () => {
    if (pullY != null && pulled >= PULL && reel.scrollTop <= 2) goHome(); else hideHint();
    pullY = null;
  }, { passive: true });
  let wheel = 0, wheelAt = 0;
  reel.addEventListener("wheel", (e) => {
    if (e.deltaY >= 0 || !settled(400) || e.target.closest(".back-body")) { wheel = 0; return; }
    const now = performance.now();
    if (now - wheelAt > 450) wheel = 0;
    wheelAt = now;
    wheel -= e.deltaY;
    showHint(wheel);
    if (wheel >= PULL) { wheel = 0; goHome(); } else setTimeout(() => { if (performance.now() - wheelAt > 400) hideHint(); }, 450);
  }, { passive: true });

  // A mock bet moves its card to My bets > Open, so it leaves the feed (no undo: cancel it there instead).
  function onPlaced(e) {
    const d = (e && e.detail) || {};
    const card = cards.find((c) => c.id === d.cardId || (d.betKey && c.bet_key === d.betKey));
    if (!card) return;
    const el = elFor(card);
    if (el) el.closest(".slide").remove();
    cards.splice(cards.indexOf(card), 1);
  }
  window.addEventListener("mockbet:placed", onPlaced);

  // Tapping Feed or Sportsbooks again: turn any flipped card back and go to the first card.
  function onTop(e) {
    if (!e.detail || e.detail.page !== "feed") return;
    for (const el of reel.querySelectorAll(".card.flipped")) flip(el, byId.get(el.dataset.id), false);
    scrollToIndex(0);
  }
  window.addEventListener("page:top", onTop);

  const timer = setInterval(() => {
    for (const el of reel.querySelectorAll("[data-countdown]")) el.textContent = countdown(el.dataset.countdown);
  }, 30000);

  reel.focus({ preventScroll: true });
  return () => {
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("mockbet:placed", onPlaced);
    window.removeEventListener("page:top", onTop);
    clearInterval(timer);
  };
}
