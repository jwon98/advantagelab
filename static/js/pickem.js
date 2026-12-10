// PrizePicks: every PrizePicks line priced with the sportsbooks' own lines for the same player and stat. Sections
// (a menu at the top jumps to each): the agent's entries, the best 2-pick pairs (swipe sideways on a phone, save one
// to My bets, mock-enter it or add it to your lineup), goblins and demons, and every line. Tap a line for its popup
// (its chance and where it comes from, the player's recent games against it, his other lines). The "+" puts it in
// your lineup: 2 to 6 picks, standard lines and goblins or demons mixed, any pick taken out with its "x".
// All chances come from the server's code. This page only multiplies them (payout x chance all hit - 1) so the
// lineup can answer as you tap.
import { api } from "./api.js";
import { feedSwitch } from "./feedswitch.js";
import { ago, esc, evClass, money, pct, startTime } from "./format.js";
import { openMockEntry } from "./mockbet.js";
import { closeSheet, explain, openSheet, toast } from "./sheet.js";

const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;
const SHOW = 20;            // lines shown before "Show all"
const PAIRS_STEP = 8;      // pairs shown at first, and added by each "Show 8 more"
const ALT_STEP = 10;       // goblins, and demons, shown at first and added by each "Show 10 more"
const KIND = { goblin: "Goblin", demon: "Demon", standard: "Standard" };
const isAlt = (l) => l.kind === "goblin" || l.kind === "demon";
const mult = (x) => `${Number(x).toFixed(2).replace(/\.?0+$/, "")}x`;
const flex2 = (p1, p2) => 100 * (2 * p1 * p2 + 0.5 * (p1 * (1 - p2) + p2 * (1 - p1)) - 1);
const nameKey = (leg) => `${leg.sport}|${String(leg.player).toLowerCase().replace(/[^a-z ]/g, "").trim()}`;
const short = (team) => String(team || "").split(" ").slice(-1)[0];
const fmtN = (x) => (x == null ? "n/a" : Number.isInteger(x) ? String(x) : x.toFixed(1));
const mark = (h) => (h === true ? "hit" : h === false ? "miss" : "push");
const reduced = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const q = (key, label) => `<button class="q" type="button" data-explain="${key}" aria-label="${esc(label)}">?</button>`;

// A pick's last games against its own line: one square per game (green = it would have hit), oldest first.
// A game's stat as written: "35+" when the player cleared every Kalshi line, so only the floor is known.
const statText = (s, i) => `${fmtN(s.values[i])}${s.floors && s.floors[i] ? "+" : ""}`;

// What the colors mean, saying gray only when a gray bar is there.
function legend(s) {
  const exact = s.marks.some((h, i) => h == null && !(s.floors && s.floors[i]));
  const unknown = s.marks.some((h, i) => h == null && s.floors && s.floors[i]);
  return `Green would have hit.${exact ? " Light gray landed exactly on the line." : ""}${unknown ? " A + means he cleared every Kalshi line, so only the floor is known." : ""}`;
}

function snapHtml(s) {
  if (!s) return `<div class="pp-snap muted">No recent games on record for this player.</div>`;
  const marks = s.marks.map((h, i) => `<i class="${mark(h)}" title="${esc(statText(s, i))}"></i>`).join("");
  return `<div class="pp-snap"><span class="hstrip" aria-hidden="true">${marks}</span>
    <span class="pp-snap-text">${esc(s.headline)}. Season average ${esc(fmtN(s.season_avg))}${s.n_season > 5 ? `, last 5 ${esc(fmtN(s.last5_avg))}` : ""}.</span></div>`;
}

const saveBtn = (id, saved) => `<button class="pp-save" type="button" data-save="${esc(id)}" aria-pressed="${saved}" aria-label="${saved ? "Saved. Tap to unsave" : "Save this pair"}">
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h12v18l-6-4.5L6 21z"/></svg><span>${saved ? "Saved" : "Save"}</span></button>`;

// The numbers under a pair: what a $100 entry is worth, the chance both hit, and Flex for comparison.
const pairSum = (ev, hit, flexEv) => `<div class="pp-sum">
    <div><b class="num ${evClass(ev)}">${money(ev, { sign: true })}</b><span>per $100</span></div>
    <div><b class="num">${pct(hit, 1)}</b><span>both hit</span></div>
    <div><b class="num ${evClass(flexEv)}">${money(flexEv, { sign: true })}</b><span>as Flex ${q("flex", "What is Flex?")}</span></div>
  </div>`;

// A row of cards that swipes sideways on a phone (a grid on a wide screen), with a "2 of 8" count under it.
const reel = (cards, label) => cards.length ? `<div class="pp-reel" role="region" aria-label="${esc(label)}" tabindex="0">${cards.join("")}</div>
  ${cards.length > 1 ? `<p class="pp-count small muted" aria-hidden="true"><span data-at>1</span> of ${cards.length}. Swipe for more.</p>` : ""}` : "";

function emptyHtml(data) {
  const n = data.next_lines;
  const next = !n ? "There are no upcoming games in our schedule yet."
    : n.paused ? n.paused
    : `The next lines should arrive around <b>${esc(new Date(n.at).toLocaleString("en-US", { weekday: "short", hour: "numeric", minute: "2-digit" }))}</b> (${esc(n.league)}).`;
  return `<div class="empty"><h2>No PrizePicks lines right now</h2>
    <p>PrizePicks lines come with our player prop pulls: one the evening before (or that morning), and one about 3 hours before each game. Once a game starts, its lines leave the board.</p>
    <p>${next}</p>
    <a class="btn" href="#/scoreboard">See how past entries did</a></div>`;
}

// The player's recent games as bars against the line (oldest on the left), for the popup.
function barsHtml(s, line) {
  if (!s || !s.values.length) return `<p class="small muted">No recent games on record for this player.</p>`;
  const top = Math.max(...s.values, line) * 1.12 || 1;
  const bars = s.values.map((v, i) => `<div class="pb-col"><span class="pb-bar ${mark(s.marks[i])}" style="height:${(100 * v / top).toFixed(1)}%"></span><span class="pb-v num">${esc(statText(s, i))}</span></div>`).join("");
  return `<div class="pb" role="img" aria-label="${esc(s.headline)}. Last ${s.values.length} games: ${esc(s.values.map((_, i) => statText(s, i)).join(", "))}. Line ${fmtN(line)}.">
      <div class="pb-plot">${bars}<span class="pb-line" style="bottom:${(100 * line / top).toFixed(1)}%"><span>${esc(fmtN(line))}</span></span></div></div>
    <p class="small" style="margin:6px 0 0"><b>${esc(s.headline)}.</b> Season average ${esc(fmtN(s.season_avg))}${s.n_season > 5 ? `, last 5 ${esc(fmtN(s.last5_avg))}` : ""} (${s.n_season} games). Oldest on the left. ${legend(s)}</p>`;
}

export async function render(view, { actions, isCurrent, onShow }) {
  let data = await api.pickem();
  if (!isCurrent()) return;
  feedSwitch(actions, "pickem");
  let fetchedAt = Date.now();
  let sport = "all";
  let game = "all";           // the line list's game filter
  let showAll = false;
  // how many of each list are open ("Show N more" adds a step, "Show fewer" goes back to one step)
  const STEPS = { pairs: PAIRS_STEP, altPairs: PAIRS_STEP, goblins: ALT_STEP, demons: ALT_STEP };
  let shown = { ...STEPS };
  let lineup = [];            // bet keys, in the order they were added (2 to 6)
  let typedPayout = "";       // the payout PrizePicks shows, for a lineup with a goblin or demon
  let slipOpen = false;
  let saved = new Set(data.saved || []);
  let legsBy = new Map();
  const allPairs = () => [...data.pairs, ...Object.values(data.pairs_by_sport || {}).flat()];
  const allAltPairs = () => (!data.alt ? [] : [...data.alt.pairs, ...Object.values(data.alt.pairs_by_sport || {}).flat()]);
  const index = () => {
    legsBy = new Map();
    const add = (l) => { if (l && l.bet_key && l.fair_prob != null && !legsBy.has(l.bet_key)) legsBy.set(l.bet_key, l); };
    data.legs.forEach(add);
    ((data.alt && data.alt.legs) || []).forEach(add);
    allPairs().forEach((p) => p.legs.forEach(add));
    allAltPairs().forEach((p) => p.legs.forEach(add));
    data.agent_entries.forEach((c) => c.legs.forEach(add));
  };
  index();
  const be = () => data.break_even;
  // the pairs for the sport filter: all sports together, or one sport's own (paired within that sport)
  const pairsFor = (s) => (s === "all" ? data.pairs : (data.pairs_by_sport || {})[s] || []);
  const altPairsFor = (s) => (!data.alt ? [] : s === "all" ? data.alt.pairs : (data.alt.pairs_by_sport || {})[s] || []);
  const maxPicks = () => data.max_picks || 6;
  const payoutFor = (n) => (data.power_payouts || {})[String(n)];

  function filtered() {
    const legs = data.legs.filter((l) => (sport === "all" || l.sport === sport) && (game === "all" || l.event_id === game));
    const pairs = pairsFor(sport);
    const agent = data.agent_entries.filter((c) => sport === "all" || (c.sports || []).every((s) => s === sport));
    return { legs, pairs, agent };
  }

  // --- the lineup -----------------------------------------------------------------------------------------------

  const picked = () => lineup.map((k) => legsBy.get(k)).filter(Boolean);
  // Why this line can't go in the lineup now (empty: it can).
  function addProblem(l) {
    if (lineup.includes(l.bet_key)) return "";
    if (lineup.length >= maxPicks()) return `A lineup has at most ${maxPicks()} picks. Take one out first.`;
    const same = picked().find((x) => nameKey(x) === nameKey(l));
    if (same) return `${l.player} is already in your lineup (${same.pick}). PrizePicks takes each player once.`;
    return "";
  }
  function toggle(key) {
    const l = legsBy.get(key);
    if (!l) return;
    if (lineup.includes(key)) { lineup = lineup.filter((k) => k !== key); repaintLineup(); return; }
    const why = addProblem(l);
    if (why) { toast(why); return; }
    lineup = [...lineup, key];
    if (lineup.length === 1) slipOpen = false;
    repaintLineup();
  }

  // The lineup's numbers: its chance, what PrizePicks pays, what it's worth, and anything that stops it.
  function lineupMath() {
    const legs = picked();
    const n = legs.length;
    const hit = legs.reduce((a, l) => a * l.fair_prob, 1);
    const custom = legs.some(isAlt);
    const x = Number(typedPayout);
    const pay = custom ? (typedPayout !== "" && x > 1 ? x : null) : payoutFor(n);
    const ev = pay != null && n >= 2 ? 100 * (pay * hit - 1) : null;
    const teams = legs.map((l) => l.team);
    const problems = [];
    if (n >= 2 && teams.every(Boolean) && new Set(teams).size === 1) problems.push("PrizePicks needs players from at least two teams.");
    if (legs.some((l) => l.gradeable === false)) problems.push("Kalshi doesn't list one of these players, so a mock entry couldn't be graded.");
    const sameGame = new Set(legs.map((l) => l.event_id)).size < n;
    return { legs, n, hit, custom, pay, ev, problems, sameGame, needs: hit > 0 ? 1 / hit : null,
      flex: n === 2 && !custom ? flex2(legs[0].fair_prob, legs[1].fair_prob) : null };
  }

  function slipBarHtml(m) {
    const right = m.n < 2 ? "Add one more pick" : m.ev != null
      ? `Worth <b class="num ${evClass(m.ev)}">${money(m.ev, { sign: true })}</b> per $100`
      : `Worth it above <b class="num">${mult(m.needs)}</b>`;
    return `<button class="slip-bar" type="button" data-slip aria-expanded="${slipOpen}">
      <span class="slip-n num">${m.n}</span><span class="slip-title">Your lineup${m.n >= 2 && m.pay != null && !m.custom ? ` · pays ${mult(m.pay)}` : ""}</span>
      <span class="slip-right">${right}</span>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="${slipOpen ? "M6 9l6 6 6-6" : "M6 15l6-6 6 6"}"/></svg></button>`;
  }

  function slipBodyHtml(m) {
    const rows = m.legs.map((l) => `<li class="slip-leg">
        <button class="slip-info" type="button" data-info="${esc(l.bet_key)}">${isAlt(l) ? `<span class="pill ${l.kind}">${KIND[l.kind]}</span> ` : ""}${esc(l.pick)}
          <span class="muted small">${esc(short(l.away_team))} at ${esc(short(l.home_team))}</span></button>
        <b class="num">${pct(l.fair_prob, 1)}</b>
        <button class="slip-x" type="button" data-remove="${esc(l.bet_key)}" aria-label="Take ${esc(l.pick)} out of your lineup">×</button></li>`).join("");
    let money_ = "";
    if (m.n >= 2) {
      const all = `Chance all ${m.n} hit`;
      if (m.custom) {
        money_ = `<div class="slip-sum"><span>${all} <b class="num">${pct(m.hit, 1)}</b></span>
            <span>Worth playing only if PrizePicks pays more than <b class="num">${mult(m.needs)}</b> ${q("goblins", "Why?")}</span></div>
          <label class="payout small">Payout PrizePicks shows for this lineup
            <span class="payout-in"><input type="number" inputmode="decimal" min="1" max="1000" step="0.01" data-payout value="${esc(typedPayout)}" placeholder="e.g. ${mult(Math.max(1.2, Math.round(m.needs * 10) / 10)).replace("x", "")}"><span>x</span></span></label>
          <p class="small" style="margin:4px 0 0" data-payout-out>${payoutLine(m)}</p>`;
      } else {
        money_ = `<div class="slip-sum"><span>${all} <b class="num">${pct(m.hit, 1)}</b></span>
            <span>Pays <b class="num">${mult(m.pay)}</b> ${q("power", "What is a Power Play?")}</span>
            <span>Worth <b class="num ${evClass(m.ev)}">${money(m.ev, { sign: true })}</b> per $100</span>
            ${m.flex != null ? `<span class="muted">As Flex ${q("flex", "What is Flex?")} ${money(m.flex, { sign: true })}</span>` : ""}</div>
          <p class="small muted" style="margin:4px 0 0">It breaks even if it pays at least ${mult(m.needs)}. ${m.ev < 0 ? "At the standard payout it loses on average." : "At the standard payout it wins on average."}</p>`;
      }
    } else {
      money_ = `<p class="small muted" style="margin:6px 0 0">Add one more pick. A lineup has 2 to ${maxPicks()} picks, from any games, with players from at least two teams.</p>`;
    }
    const notes = [
      ...m.problems.map((p) => `<p class="small down" style="margin:6px 0 0">${esc(p)}</p>`),
      m.sameGame && !m.problems.length ? `<p class="small muted" style="margin:6px 0 0">Some picks are in the same game. Their stats can move together, so the chance all hit is an estimate.</p>` : "",
    ].join("");
    const canMock = m.n >= 2 && !m.problems.length && m.pay != null;
    return `<ul class="slip-legs">${rows}</ul>${money_}${notes}
      <div class="acts"><button class="btn small primary" type="button" data-mock-mine ${canMock ? "" : "disabled"}>Mock entry</button>
        <button class="btn small" type="button" data-clear>Clear all</button></div>`;
  }

  const payoutLine = (m) => (m.ev == null ? "Type the payout you see in the app to see what the lineup is worth."
    : `At ${esc(mult(m.pay))} it's worth <b class="num ${evClass(m.ev)}">${money(m.ev, { sign: true })}</b> per $100.`);

  function slipHtml() {
    const m = lineupMath();
    return `${slipBarHtml(m)}<div class="slip-body"${slipOpen ? "" : " hidden"}>${slipBodyHtml(m)}</div>`;
  }

  // --- rows and cards ---------------------------------------------------------------------------------------------

  // One line: tap the row for its popup, tap "+" to put it in your lineup.
  function lineRow(l, opts = {}) {
    const on = lineup.includes(l.bet_key);
    const alt = isAlt(l);
    const priced = l.fair_prob != null;
    const good = !alt && priced && l.fair_prob >= be();
    const s = l.snap;
    const sub = alt
      ? `${esc(short(l.away_team))} at ${esc(short(l.home_team))} · ${l.standard_point == null ? "no standard line" : `standard line ${esc(fmtN(l.standard_point))}`}${priced ? ` · ${l.n_books} books` : ` · ${esc(l.note || "not priced")}`}`
      : `${esc(short(l.away_team))} at ${esc(short(l.home_team))} · ${esc(startTime(l.commence_time))} · ${l.fair_source === "model" ? "props model" : `${l.n_books} books`}${l.gradeable ? "" : " · not on Kalshi"}`;
    return `<li class="line-row${alt ? ` ${l.kind}` : ""}${on ? " in" : ""}">
      <button type="button" class="lr-main" data-info="${esc(l.bet_key)}" ${priced ? "" : "disabled"} aria-label="${esc(l.pick)}: details">
        <span class="lb-top"><b>${alt ? `<span class="pill ${l.kind}">${KIND[l.kind]}</span> ` : ""}${esc(l.pick)}</b><span class="leg-p ${good ? "up" : ""}">${priced ? pct(l.fair_prob, 1) : "n/a"}</span></span>
        <span class="leg-sub">${sub}</span>
        ${priced ? `<span class="meter" aria-hidden="true"><span class="fill ${good ? "good" : ""}" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span>${alt ? "" : `<span class="tick" style="left:${(100 * be()).toFixed(1)}%"></span>`}</span>` : ""}
        ${s && !opts.noSnap ? `<span class="lb-snap"><span class="hstrip" aria-hidden="true">${s.marks.map((h) => `<i class="${mark(h)}"></i>`).join("")}</span><span class="num">${s.hits}/${s.n_last}</span></span>` : ""}
      </button>
      ${priced ? `<button type="button" class="lr-add" data-add="${esc(l.bet_key)}" aria-pressed="${on}" aria-label="${on ? `Take ${esc(l.pick)} out of your lineup` : `Add ${esc(l.pick)} to your lineup`}">${on ? "✓" : "+"}</button>` : ""}
    </li>`;
  }

  // One pick inside a pair card: tap for its popup.
  function legHtml(l) {
    const alt = isAlt(l);
    const good = !alt && l.fair_prob >= be();
    return `<li class="leg tap" role="button" tabindex="0" data-info="${esc(l.bet_key)}" aria-label="${esc(l.pick)}: details">
      <div class="leg-top"><b>${alt ? `<span class="pill ${l.kind}">${KIND[l.kind]}</span> ` : ""}${esc(l.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(l.fair_prob, 1)}</span></div>
      <div class="leg-sub">${esc(l.league)} · ${esc(short(l.away_team))} at ${esc(short(l.home_team))} · ${esc(startTime(l.commence_time))}</div>
      ${alt ? "" : `<div class="meter" role="img" aria-label="Fair chance ${pct(l.fair_prob, 1)}. Each pick needs ${pct(be(), 1)} in a 2-pick.">
        <span class="fill ${good ? "good" : ""}" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span>
        <span class="tick" style="left:${(100 * be()).toFixed(1)}%"></span></div>`}
      ${"snap" in l ? snapHtml(l.snap) : ""}
    </li>`;
  }

  const addPairBtn = (keys) => `<button class="btn small" type="button" data-add-pair="${esc(keys.join(","))}">Add to my lineup</button>`;

  function pairHtml(p, i, saved_) {
    return `<article class="pp-card pair">
      <div class="pp-head"><span class="pill">Best 2-pick #${i + 1}</span>
        <span class="pp-head-note small">Pays ${p.payout}x ${q("power", "What is a Power Play?")}</span>
        ${p.card ? saveBtn(p.card.id, saved_) : ""}</div>
      <ul class="legs">${p.legs.map(legHtml).join("")}</ul>
      ${p.same_game ? `<div class="sub small muted">Same game, opposite teams. The chance both hit is an estimate: players in one game can move together.</div>` : ""}
      ${pairSum(p.ev_per_100, p.hit_prob, p.flex_ev_per_100)}
      <div class="acts">${p.gradeable === false
        ? `<span class="small muted">Kalshi doesn't list one of these players, so a mock entry couldn't be graded.</span>`
        : `<button class="btn small primary" type="button" data-mock="${esc(p.id)}">Mock entry</button>`}
        ${addPairBtn(p.legs.map((l) => l.bet_key))}</div>
    </article>`;
  }

  function agentHtml(c, i) {
    const p = c.pick || {};
    const when = p.logged_at ? new Date(p.logged_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
    return `<article class="pp-card pair agent ${c.edge_gone ? "gone" : ""}">
      <div class="pp-head"><span class="pill gold">Agent entry #${esc(String(p.seq))}</span>
        <span class="pp-head-note small">Re-priced now</span>${saveBtn(c.id, saved.has(c.id))}</div>
      <ul class="legs">${c.legs.map(legHtml).join("")}</ul>
      ${pairSum(c.ev_per_100, c.hit_prob, c.flex_ev_per_100)}
      <div class="sub small muted">Logged ${esc(when)}, at ${money(p.ev_per_100, { sign: true })} per $100. Ledger <span class="num">${esc(p.hash || "")}</span>.</div>
      ${c.edge_gone ? `<div class="edge-note">${esc(c.edge_note || "Edge gone")}</div>` : ""}
      <div class="acts"><button class="btn small primary" type="button" data-agent="${i}">Mock entry</button></div>
    </article>`;
  }

  function altPairHtml(p, i) {
    return `<article class="pp-card pair">
      <div class="pp-head"><span class="pill">Likeliest #${i + 1}</span>
        <span class="pp-head-note small">Hits <b class="num">${pct(p.hit_prob, 0)}</b> of the time</span></div>
      <ul class="legs">${p.legs.map(legHtml).join("")}</ul>
      ${p.same_game ? `<div class="sub small muted">Same game, opposite teams. The chance both hit is an estimate: players in one game can move together.</div>` : ""}
      <div class="sub">Worth playing only if PrizePicks pays more than <b class="num">${mult(p.break_even_payout)}</b> for this pair. Below that, it loses on average.</div>
      <div class="acts">${addPairBtn(p.legs.map((l) => l.bet_key))}</div></article>`;
  }

  // --- sections --------------------------------------------------------------------------------------------------

  // "Show 8 more" and "Show fewer" under a list. `key`: which list (shown[key] is how many are open).
  function moreBtns(key, total, noun) {
    const open = Math.min(shown[key], total), step = STEPS[key];
    const more = Math.min(step, total - open);
    if (total <= step) return "";
    return `<div class="pp-more">${more > 0 ? `<button class="btn small" type="button" data-more="${key}">Show ${more} more ${noun}</button>` : ""}
      ${open > step ? `<button class="btn small" type="button" data-fewer="${key}">Show fewer</button>` : ""}
      <span class="small muted">${open} of ${total}</span></div>`;
  }

  const sportName = () => ((data.sport_options || []).find((s) => s.key === sport) || {}).name || "";

  // Why a list is empty for this sport filter, in plain words.
  function noPairsNote() {
    const games = (data.games || []).filter((g) => sport === "all" || g.sport === sport);
    const who = sport === "all" ? "" : `${sportName()} `;
    if (!games.length) return `No ${who}lines right now, so no pairs either.`;
    if (games.length === 1) return `Only one ${who}game is on the board (${esc(short(games[0].away_team))} at ${esc(short(games[0].home_team))}), and we can't tell which team some players are on yet. Pairs need two games, or one player from each team. You can still build a lineup from All lines below.`;
    return `No ${who}pairs right now: there aren't enough priced lines in different games.`;
  }

  function altSection() {
    const alt = data.alt;
    if (!data.legs.length) return "";
    const mine = alt ? alt.legs.filter((l) => sport === "all" || l.sport === sport) : [];
    const gob = mine.filter((l) => l.kind === "goblin"), dem = mine.filter((l) => l.kind === "demon");
    const pairs = altPairsFor(sport);
    const head = `<h2 class="sb-h" id="pp-alt-h">Goblins and demons ${q("goblins", "What are goblins and demons?")}</h2>`;
    if (!mine.length) {
      const who = sport === "all" ? "" : `${sportName()} `;
      return `<section class="pp-sec" id="pp-alt" aria-labelledby="pp-alt-h">${head}
        <p class="small muted">No ${who}goblins or demons right now. They come with the prop pull about 3 hours before each game (NBA also in the morning), along with the sportsbooks' alternate lines that price them. Check back closer to the start.</p></section>`;
    }
    const list = (xs, key) => xs.slice(0, shown[key]).map((l) => lineRow(l, { noSnap: true })).join("");
    return `<section class="pp-sec" id="pp-alt" aria-labelledby="pp-alt-h">${head}
      <p class="small muted">Lines away from the standard one, "More" only. A goblin is easier and pays less. A demon is harder and pays more. PrizePicks sets each payout in its app, so we show each line's chance from the sportsbooks. Put them in your lineup and type the payout you see.</p>
      ${pairs.length ? `<p class="label" data-anchor="altPairs">Likeliest pairs</p>${reel(pairs.slice(0, shown.altPairs).map(altPairHtml), "Likeliest goblin and demon pairs")}${moreBtns("altPairs", pairs.length, "pairs")}` : ""}
      <p class="label" data-anchor="goblins">Goblins, likeliest first (${gob.length})</p>${gob.length ? `<ul class="lines">${list(gob, "goblins")}</ul>${moreBtns("goblins", gob.length, "goblins")}` : `<p class="small muted">None right now.</p>`}
      <p class="label" data-anchor="demons">Demons, likeliest first (${dem.length})</p>${dem.length ? `<ul class="lines">${list(dem, "demons")}</ul>${moreBtns("demons", dem.length, "demons")}` : `<p class="small muted">None right now.</p>`}
      <p class="tiny muted">Each chance is the median of at least ${alt.min_books} sportsbooks' own lines at that number (their alternate lines, with each book's cut removed), read between their two nearest lines when none sits exactly there. Whole-number lines aren't priced, because a tie's payout isn't published.</p>
    </section>`;
  }

  function gameChips(legsAll) {
    const games = (data.games || []).filter((g) => sport === "all" || g.sport === sport);
    if (games.length < 2) return "";
    const n = (id) => legsAll.filter((l) => l.event_id === id).length;
    return `<div class="chips pp-games" role="group" aria-label="Game">
      <button class="chip" type="button" data-game="all" aria-pressed="${game === "all"}">All games</button>
      ${games.map((g) => `<button class="chip" type="button" data-game="${esc(g.event_id)}" aria-pressed="${game === g.event_id}">${esc(short(g.away_team))} at ${esc(short(g.home_team))} <span class="muted">${n(g.event_id)}</span></button>`).join("")}</div>`;
  }

  function payoutTable() {
    const rows = Object.entries(data.power_payouts || {}).map(([n, x]) => `<tr><td>${n} picks</td><td class="num">${mult(x)}</td><td class="num">${pct(Math.pow(1 / x, 1 / Number(n)), 1)}</td></tr>`).join("");
    return `<table class="pp-pay"><thead><tr><th>Power Play</th><th>Pays</th><th>Each pick needs</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function navHtml(agent, alt) {
    const items = [
      agent.length ? ["pp-agent", "Agent entries"] : null,
      ["pp-pairs", "Best pairs"],
      alt ? ["pp-alt", "Goblins and demons"] : null,
      ["pp-lines", "All lines"],
      ["pp-math", "How it works"],
    ].filter(Boolean);
    return `<nav class="pp-nav" aria-label="Sections">${items.map(([id, name]) => `<a class="chip" href="#${id}" data-jump="${id}">${esc(name)}</a>`).join("")}</nav>`;
  }

  function paint() {
    const { legs, pairs, agent } = filtered();
    const best = pairs[0];
    const sports = data.sport_options;
    const over = legs.filter((l) => l.fair_prob >= be()).length;
    const hasAlt = true;
    const nGames = new Set(legs.map((l) => l.event_id)).size;
    const body = !data.legs.length ? emptyHtml(data) : `
      ${navHtml(agent, hasAlt)}
      <p class="small muted pp-status">${legs.length} PrizePicks line${legs.length === 1 ? "" : "s"} in ${nGames} game${nGames === 1 ? "" : "s"}. Lines checked ${esc(ago((Date.now() - new Date(data.lines_at)) / 60000))}.</p>
      <div class="stats">
        <div class="stat"><b class="num">${pct(be(), 1)}</b><span>Each pick needs in a 2-pick ${q("breakeven", "Why 57.7%?")}</span></div>
        <div class="stat"><b class="num">${over} of ${legs.length}</b><span>Lines over ${pct(be(), 1)}</span></div>
        <div class="stat"><b class="num ${best ? evClass(best.ev_per_100) : ""}">${best ? money(best.ev_per_100, { sign: true }) : "n/a"}</b><span>Best pair, per $100</span></div>
        <div class="stat"><b class="num down">${money(data.random_per_100, { sign: true })}</b><span>Two coin flips, per $100 ${q("coinflip", "Why do two coin flips lose?")}</span></div>
      </div>
      ${agent.length ? `<section class="pp-sec" id="pp-agent"><h2 class="sb-h">The agent's entries</h2><p class="small muted">Logged before the games by the pick'em agent, after its checks.</p>${reel(agent.map(agentHtml), "The agent's entries")}</section>` : ""}
      <section class="pp-sec" id="pp-pairs" aria-labelledby="pp-pairs-h">
        <h2 class="sb-h" id="pp-pairs-h" data-anchor="pairs">Best pairs right now</h2>
        <p class="small muted">2-pick Power Plays, best value first, from different games${pairs.some((p) => p.same_game) ? " (or opposite teams, when a sport has only one game)" : ""}. Tap a pick for its details. Save a pair to follow it in My bets. ${best && best.ev_per_100 < 0 ? "Even the best pair loses on average right now: PrizePicks' lines sit close to the sportsbooks'." : ""}</p>
        ${pairs.length ? reel(pairs.slice(0, shown.pairs).map((p, i) => pairHtml(p, i, saved.has(p.card && p.card.id))), "Best pairs") + moreBtns("pairs", pairs.length, "pairs") : `<p class="small muted">${noPairsNote()}</p>`}
      </section>
      ${altSection()}
      <section class="pp-sec" id="pp-lines" aria-labelledby="pp-lines-h">
        <h2 class="sb-h" id="pp-lines-h">All lines</h2>
        <p class="small muted">Each line shows the side the sportsbooks favor, its chance, and squares for the player's last games against it. Tap a line for details. Tap <b>+</b> to build a lineup of 2 to ${maxPicks()} picks. Picks from one game are fine when the players are on different teams.</p>
        ${gameChips(data.legs.filter((l) => sport === "all" || l.sport === sport))}
        <ul class="lines">${(showAll || game !== "all" ? legs : legs.filter((l) => l.top !== false).slice(0, SHOW)).map((l) => lineRow(l)).join("")}</ul>
        ${!showAll && game === "all" && legs.length > legs.filter((l) => l.top !== false).slice(0, SHOW).length ? `<button class="btn small" type="button" data-all>Show all ${legs.length} lines</button>` : ""}
      </section>
      <section class="pp-sec" id="pp-math" aria-labelledby="pp-math-h">
        <h2 class="sb-h" id="pp-math-h">How it works</h2>
        <p class="small">PrizePicks has no odds. A Power Play pays a fixed multiple of your entry if every pick hits, and nothing otherwise. So a pick is only as good as its chance. We take the sportsbooks' over and under prices for the same player, stat and line, remove each book's cut, and average them (3 or more books on the exact line). Otherwise the props model, fitted to the books' lines, gives the chance.</p>
        ${payoutTable()}
        <p class="small">A lineup is worth payout × (chance 1 × chance 2 × …) − 1. For picks in different games the chances multiply exactly. For picks in one game it's an estimate, because players in one game can move together. A whole-number line can tie: a tie (or a player who doesn't play) takes that pick out and the lineup is paid as a smaller one. In a 2-pick, a hit and a tie pay 1.5x and a player who doesn't play refunds it. A 2-pick Flex (2x if both hit, 0.5x if one does) needs ${pct(data.flex_break_even, 1)} per pick.</p>
        <p class="small">Payouts are PrizePicks' standard Power Play table (their September 2026 update). They can differ by state and promotion, and goblins and demons change them pick by pick, so check the app. Computed by code from the newest prop pull of each game, not by a language model.</p>
      </section>
      <p class="card-foot" style="margin:14px 0 0">Paper bets only. 21+. Gambling problem? Call ${HELP}.</p>`;
    view.innerHTML = `<div class="page pp">
      <h1>PrizePicks</h1>
      <p class="lede">PrizePicks has no odds, so we price each pick with the sportsbooks' lines for the same player and stat. Build a lineup and see what it's worth.</p>
      ${sports.length > 1 && data.legs.length ? `<div class="seg sb-filter" role="group" aria-label="Sport">${[{ key: "all", name: "All" }, ...sports].map((s) => `<button type="button" data-sport="${esc(s.key)}" aria-pressed="${s.key === sport}">${esc(s.name)}</button>`).join("")}</div>` : ""}
      ${body}
    </div>
    ${data.legs.length ? `<div class="tray slip${slipOpen ? " open" : ""}" role="region" aria-label="Your lineup" aria-live="polite"${lineup.length ? "" : " hidden"}>${slipHtml()}</div>` : ""}`;
  }

  // "2 of 8" under each row of cards, following the swipe
  function wireReels() {
    for (const r of view.querySelectorAll(".pp-reel")) {
      const at = r.nextElementSibling && r.nextElementSibling.querySelector("[data-at]");
      if (!at) continue;
      r.addEventListener("scroll", () => {
        const w = r.firstElementChild ? r.firstElementChild.getBoundingClientRect().width + 12 : 1;
        at.textContent = String(Math.min(r.children.length, Math.round(r.scrollLeft / w) + 1));
      }, { passive: true });
    }
  }
  const paintAll = () => { paint(); wireReels(); };
  // Repaint after "Show more" or "Show fewer", keeping that list's buttons where they were on screen (after "Show
  // fewer" the list gets shorter, so the page scrolls back to the list's heading instead).
  function paintKeep(btn, how) {
    const key = btn.dataset.more || btn.dataset.fewer;
    const top = btn.getBoundingClientRect().top;
    paintAll();
    const again = view.querySelector(`[data-more="${key}"], [data-fewer="${key}"]`);
    if (how === "more" && again) window.scrollBy(0, again.getBoundingClientRect().top - top);
    else if (how === "fewer") {
      const anchor = view.querySelector(`[data-anchor="${key}"]`);
      if (anchor && anchor.getBoundingClientRect().top < 0) {
        anchor.scrollIntoView({ block: "start", behavior: "instant" });
        window.scrollBy(0, -110);                         // below the top bar and the sticky section menu
      }
    }
  }
  paintAll();

  // The lineup changed: redraw the slip and the "+" buttons, without touching the rest of the page.
  function repaintLineup() {
    const t = view.querySelector(".tray");
    if (t) {
      t.innerHTML = slipHtml();
      t.hidden = !lineup.length;
      t.classList.toggle("open", slipOpen);
    }
    for (const b of view.querySelectorAll("[data-add]")) {
      const on = lineup.includes(b.dataset.add);
      const l = legsBy.get(b.dataset.add);
      b.setAttribute("aria-pressed", String(on));
      b.textContent = on ? "✓" : "+";
      if (l) b.setAttribute("aria-label", on ? `Take ${l.pick} out of your lineup` : `Add ${l.pick} to your lineup`);
      const row = b.closest(".line-row");
      if (row) row.classList.toggle("in", on);
    }
    const pop = document.querySelector(".sheet [data-pop-add]");
    if (pop) {
      const on = lineup.includes(pop.dataset.popAdd);
      pop.textContent = on ? "Take out of my lineup" : "Add to my lineup";
      pop.classList.toggle("primary", !on);
    }
  }

  // --- the popup for one line ---------------------------------------------------------------------------------------

  function openInfo(key) {
    const l = legsBy.get(key);
    if (!l) return;
    const alt = isAlt(l);
    const others = [
      ...data.legs.filter((x) => x.event_id === l.event_id && x.player === l.player && x.bet_key !== l.bet_key),
      ...((data.alt && data.alt.legs) || []).filter((x) => x.event_id === l.event_id && x.player === l.player && x.market === l.market
        && x.bet_key !== l.bet_key && x.fair_prob != null),
    ].sort((a, b) => (a.market === b.market ? a.point - b.point : a.market < b.market ? -1 : 1));
    const how = alt
      ? `The median of ${l.n_books} sportsbooks' own lines at ${fmtN(l.point)} (their alternate lines), with each book's cut removed. PrizePicks' standard line is ${l.standard_point == null ? "not listed" : fmtN(l.standard_point)}. ${l.kind === "goblin" ? "This easier line pays less than a standard pick." : "This harder line pays more than a standard pick."} PrizePicks shows the payout in its app.`
      : esc(l.fair_note || "");
    const verdict = alt ? ""
      : `<p class="small" style="margin:6px 0 0">${l.fair_prob >= be()
        ? `Above the ${pct(be(), 1)} each pick needs in a 2-pick.`
        : `Below the ${pct(be(), 1)} each pick needs in a 2-pick, so on its own it pulls a lineup down.`}</p>`;
    const on = lineup.includes(key);
    const why = on ? "" : addProblem(l);
    const sheet = openSheet(`
      <div class="label">${esc(l.league)} player prop · PrizePicks ${alt ? `<span class="pill ${l.kind}">${KIND[l.kind]}</span>` : ""}</div>
      <h2>${esc(l.pick)}</h2>
      <p class="small muted" style="margin:0 0 10px">${l.team ? `Plays for the ${esc(l.team)}. ` : ""}${esc(l.away_team)} at ${esc(l.home_team)} · ${esc(startTime(l.commence_time))}</p>
      <div class="stats">
        <div class="stat"><b class="num ${!alt && l.fair_prob >= be() ? "up" : ""}">${pct(l.fair_prob, 1)}</b><span>Fair chance ${q("fair", "What is a fair chance?")}</span></div>
        <div class="stat"><b class="num">${alt ? `${l.n_books}` : l.fair_source === "model" ? "Model" : `${l.n_books}`}</b><span>${alt || l.fair_source !== "model" ? "Sportsbooks behind it" : "Props model"}</span></div>
      </div>
      ${alt ? "" : `<div class="meter" role="img" aria-label="Fair chance ${pct(l.fair_prob, 1)}, break-even ${pct(be(), 1)}"><span class="fill ${l.fair_prob >= be() ? "good" : ""}" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span><span class="tick" style="left:${(100 * be()).toFixed(1)}%"></span></div>`}
      ${verdict}
      <h3 class="small">Last games against this line</h3>
      ${barsHtml(l.snap, l.point)}
      <h3 class="small">Where the chance comes from</h3>
      <p class="small">${how}</p>
      ${l.gradeable === false ? `<p class="small down">Kalshi doesn't list this player and stat, so a mock entry with this pick couldn't be graded.</p>` : ""}
      ${others.length ? `<h3 class="small">${esc(l.player)}'s other lines</h3>
        <ul class="pop-lines">${others.map((x) => `<li><button type="button" class="pop-line" data-other="${esc(x.bet_key)}">${isAlt(x) ? `<span class="pill ${x.kind}">${KIND[x.kind]}</span> ` : ""}${esc(x.pick)}<b class="num">${pct(x.fair_prob, 1)}</b></button></li>`).join("")}</ul>` : ""}
      ${why ? `<p class="small muted">${esc(why)}</p>` : ""}
      <div class="actions"><button class="btn" type="button" data-close>Close</button>
        <button class="btn${on ? "" : " primary"}" type="button" data-pop-add="${esc(key)}" ${why ? "disabled" : ""}>${on ? "Take out of my lineup" : "Add to my lineup"}</button></div>`,
    { label: l.pick, stacked: !!document.querySelector(".sheet") });
    sheet.addEventListener("click", (e) => {
      const t = e.target.closest("button");
      if (!t) return;
      if (t.dataset.explain) return explain(t.dataset.explain);
      if ("close" in t.dataset) return closeSheet();
      if (t.dataset.popAdd) {
        const was = lineup.includes(t.dataset.popAdd);
        toggle(t.dataset.popAdd);
        if (!was && lineup.includes(t.dataset.popAdd)) { closeSheet(); toast(`Added to your lineup (${lineup.length} pick${lineup.length === 1 ? "" : "s"})`); }
        return;
      }
      if (t.dataset.other) { closeSheet(); openInfo(t.dataset.other); }
    });
  }

  // --- saving a pair -------------------------------------------------------------------------------------------------

  // Save or unsave a pair: it goes to My bets → Saved, where it's followed and graded like a saved feed card.
  async function toggleSave(btn) {
    const id = btn.dataset.save;
    const card = [...allPairs().map((p) => p.card), ...data.agent_entries].find((c) => c && c.id === id);
    if (!card) return;
    const was = saved.has(id);
    const set = (on) => {
      if (on) saved.add(id); else saved.delete(id);
      for (const b of view.querySelectorAll(`[data-save="${CSS.escape(id)}"]`)) {
        b.setAttribute("aria-pressed", String(on));
        b.setAttribute("aria-label", on ? "Saved. Tap to unsave" : "Save this pair");
        b.querySelector("span").textContent = on ? "Saved" : "Save";
      }
    };
    set(!was);
    try {
      if (was) await api.undo(id);
      else {
        await api.swipe(card, "save");
        toast("Saved to My bets.");
      }
    } catch (err) {
      set(was);
      toast(err.message || "Couldn't save. Try again.");
    }
  }

  function addPair(keys) {
    let added = 0;
    const skipped = [];
    for (const k of keys) {
      const l = legsBy.get(k);
      if (!l || lineup.includes(k)) continue;
      const why = addProblem(l);
      if (why) { skipped.push(why); continue; }
      lineup = [...lineup, k];
      added += 1;
    }
    slipOpen = true;
    repaintLineup();
    toast(added ? `Added ${added} pick${added === 1 ? "" : "s"} to your lineup${skipped.length ? `. ${skipped[0]}` : ""}` : (skipped[0] || "Already in your lineup."));
  }

  function jump(id) {
    const el = view.querySelector(`#${CSS.escape(id)}`);
    if (el) el.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
  }

  function onClick(e) {
    const a = e.target.closest("a[data-jump]");
    if (a) { e.preventDefault(); return jump(a.dataset.jump); }
    const t = e.target.closest("button");
    const leg = !t && e.target.closest("[data-info]");
    if (leg) return openInfo(leg.dataset.info);
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.sport) { sport = t.dataset.sport; game = "all"; shown = { ...STEPS }; return paintAll(); }
    if (t.dataset.more) { shown[t.dataset.more] += STEPS[t.dataset.more]; return paintKeep(t, "more"); }
    if (t.dataset.fewer) { shown[t.dataset.fewer] = STEPS[t.dataset.fewer]; return paintKeep(t, "fewer"); }
    if (t.dataset.game) { game = t.dataset.game; return paintAll(); }
    if (t.dataset.save) return toggleSave(t);
    if (t.dataset.all !== undefined) { showAll = true; return paintAll(); }
    if (t.dataset.info) return openInfo(t.dataset.info);
    if (t.dataset.add) return toggle(t.dataset.add);
    if (t.dataset.addPair) return addPair(t.dataset.addPair.split(","));
    if (t.dataset.remove) { lineup = lineup.filter((k) => k !== t.dataset.remove); if (!lineup.length) typedPayout = ""; return repaintLineup(); }
    if ("slip" in t.dataset) { slipOpen = !slipOpen; return repaintLineup(); }
    if (t.dataset.clear !== undefined) {
      lineup = [];
      typedPayout = "";
      slipOpen = false;
      return repaintLineup();
    }
    if (t.dataset.mock !== undefined) return openMockEntry(allPairs().find((p) => p.id === t.dataset.mock));
    if (t.dataset.agent !== undefined) {
      const c = filtered().agent[Number(t.dataset.agent)];
      return openMockEntry(c, { pickSeq: c.pick_seq });
    }
    if (t.dataset.mockMine !== undefined) {
      const m = lineupMath();
      return openMockEntry({ legs: m.legs, payout: m.pay, hit_prob: m.hit, ev_per_100: m.ev, custom: m.custom },
        { onPlaced: () => { lineup = []; typedPayout = ""; slipOpen = false; repaintLineup(); } });
    }
  }
  view.addEventListener("click", onClick);
  const onKey = (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches("li[data-info]")) {
      e.preventDefault();
      openInfo(e.target.dataset.info);
    }
  };
  view.addEventListener("keydown", onKey);
  // the payout box: update the value line as the user types, without redrawing the box (keeps focus)
  const onInput = (e) => {
    if (!e.target.matches || !e.target.matches("[data-payout]")) return;
    typedPayout = e.target.value;
    const m = lineupMath();
    const out = view.querySelector("[data-payout-out]");
    if (out) out.innerHTML = payoutLine(m);
    const bar = view.querySelector(".slip-bar .slip-right");
    if (bar) bar.innerHTML = m.ev != null ? `Worth <b class="num ${evClass(m.ev)}">${money(m.ev, { sign: true })}</b> per $100` : `Worth it above <b class="num">${mult(m.needs)}</b>`;
    const mock = view.querySelector("[data-mock-mine]");
    if (mock) mock.disabled = !(m.n >= 2 && !m.problems.length && m.pay != null);
  };
  view.addEventListener("input", onInput);
  // coming back after a couple of minutes: new lines quietly, keeping the filter, the lineup and the scroll
  onShow(async () => {
    if (Date.now() - fetchedAt < 120000) return;
    fetchedAt = Date.now();
    try {
      const fresh = await api.pickem();
      if (!isCurrent()) return;
      const y = window.scrollY;
      data = fresh;
      saved = new Set(data.saved || []);
      index();
      lineup = lineup.filter((k) => legsBy.has(k));
      paintAll();
      if (!view.hidden) window.scrollTo(0, y);
    } catch { /* keep what's on screen */ }
  });
  return () => { view.removeEventListener("click", onClick); view.removeEventListener("input", onInput); view.removeEventListener("keydown", onKey); };
}
