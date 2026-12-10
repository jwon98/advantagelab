// PrizePicks: every PrizePicks line priced with the sportsbooks' own lines, the best 2-pick Power Plays you
// could build from them as swipeable cards (save one to My bets, or mock-enter it), goblins and demons with the
// payout a pair of them needs, and a builder for your own pair (lines mixed across games, one game greyed out
// once you've picked from it).
// All chances come from the server's code. This page only multiplies two chances (3 x p1 x p2 - 1, or the payout
// you type for goblins and demons) so the builder can answer as you tap.
import { api } from "./api.js";
import { feedSwitch } from "./feedswitch.js";
import { ago, esc, evClass, money, pct, startTime } from "./format.js";
import { openMockEntry } from "./mockbet.js";
import { explain, toast } from "./sheet.js";

const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;
const SHOW = 24;
const SHOW_ALT = 10;
const KIND = { goblin: "Goblin", demon: "Demon" };
const isAlt = (l) => l.kind === "goblin" || l.kind === "demon";
const allLegs = (d) => [...d.legs, ...((d.alt && d.alt.legs) || []).filter((l) => l.fair_prob != null)];
const mult = (x) => `${x.toFixed(2)}x`;

const power = (p1, p2, pay) => 100 * (pay * p1 * p2 - 1);
const flex = (p1, p2) => 100 * (2 * p1 * p2 + 0.5 * (p1 * (1 - p2) + p2 * (1 - p1)) - 1);
const nameKey = (leg) => `${leg.sport}|${String(leg.player).toLowerCase().replace(/[^a-z ]/g, "").trim()}`;

const short = (team) => String(team || "").split(" ").slice(-1)[0];
const fmtN = (x) => (x == null ? "n/a" : Number.isInteger(x) ? String(x) : x.toFixed(1));
const mark = (h) => (h === true ? "hit" : h === false ? "miss" : "push");

// A pick's last games against its own line: one square per game (green = it would have hit), oldest first.
function snapHtml(s) {
  if (!s) return `<div class="pp-snap muted">No recent games on record for this player.</div>`;
  const marks = s.marks.map((h, i) => `<i class="${mark(h)}" title="${esc(fmtN(s.values[i]))}"></i>`).join("");
  return `<div class="pp-snap"><span class="hstrip" aria-hidden="true">${marks}</span>
    <span class="pp-snap-text">${esc(s.headline)}. Season average ${esc(fmtN(s.season_avg))}${s.n_season > 5 ? `, last 5 ${esc(fmtN(s.last5_avg))}` : ""}.</span></div>`;
}

// One pick: what it is, its game, its fair chance on a meter with the 57.7% break-even marked, and its recent games.
function legHtml(leg, be) {
  const good = leg.fair_prob >= be;
  return `<li class="leg">
    <div class="leg-top"><b>${esc(leg.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(leg.fair_prob, 1)}</span></div>
    <div class="leg-sub">${esc(leg.league)} · ${esc(short(leg.away_team))} at ${esc(short(leg.home_team))} · ${esc(startTime(leg.commence_time))}</div>
    <div class="meter" role="img" aria-label="Fair chance ${pct(leg.fair_prob, 1)}. Each pick needs ${pct(be, 1)} to break even.">
      <span class="fill ${good ? "good" : ""}" style="width:${(100 * leg.fair_prob).toFixed(1)}%"></span>
      <span class="tick" style="left:${(100 * be).toFixed(1)}%"></span></div>
    ${"snap" in leg ? snapHtml(leg.snap) : ""}
  </li>`;
}

const saveBtn = (id, saved) => `<button class="pp-save" type="button" data-save="${esc(id)}" aria-pressed="${saved}" aria-label="${saved ? "Saved. Tap to unsave" : "Save this pair"}">
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h12v18l-6-4.5L6 21z"/></svg><span>${saved ? "Saved" : "Save"}</span></button>`;

// The numbers under a pair: what a $100 entry is worth, the chance both hit, and Flex for comparison.
const pairSum = (ev, hit, flexEv) => `<div class="pp-sum">
    <div><b class="num ${evClass(ev)}">${money(ev, { sign: true })}</b><span>per $100</span></div>
    <div><b class="num">${pct(hit, 1)}</b><span>both hit</span></div>
    <div><b class="num ${evClass(flexEv)}">${money(flexEv, { sign: true })}</b><span>as Flex <button class="q" type="button" data-explain="flex" aria-label="What is Flex?">?</button></span></div>
  </div>`;

function pairHtml(p, i, be, label, saved) {
  return `<article class="pp-card pair">
    <div class="pp-head"><span class="pill">${esc(label || `#${i + 1}`)}</span>
      <span class="pp-head-note small">Pays ${p.payout}x <button class="q" type="button" data-explain="power" aria-label="What is a Power Play?">?</button></span>
      ${p.card ? saveBtn(p.card.id, saved) : ""}</div>
    <ul class="legs">${p.legs.map((l) => legHtml(l, be)).join("")}</ul>
    ${pairSum(p.ev_per_100, p.hit_prob, p.flex_ev_per_100)}
    ${p.edge_note ? `<div class="edge-note">${esc(p.edge_note)}</div>` : ""}
    <div class="acts">${p.gradeable === false
      ? `<span class="small muted">Kalshi doesn't list one of these players, so a mock entry couldn't be graded.</span>`
      : `<button class="btn small primary" type="button" data-mock="${i}">Mock entry</button>`}
      <button class="btn small" type="button" data-use="${i}">Edit in the builder</button></div>
  </article>`;
}

// A row of cards that swipes sideways on a phone (a grid on a wide screen), with a "2 of 12" count under it.
const reel = (cards, label) => cards.length ? `<div class="pp-reel" role="region" aria-label="${esc(label)}" tabindex="0">${cards.join("")}</div>
  ${cards.length > 1 ? `<p class="pp-count small muted" aria-hidden="true"><span data-at>1</span> of ${cards.length}. Swipe for more.</p>` : ""}` : "";

function agentHtml(c, i, be, saved) {
  const p = c.pick || {};
  const when = p.logged_at ? new Date(p.logged_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
  return `<article class="pp-card pair agent ${c.edge_gone ? "gone" : ""}">
    <div class="pp-head"><span class="pill gold">Agent entry #${esc(String(p.seq))}</span>
      <span class="pp-head-note small">Re-priced now</span>${saveBtn(c.id, saved)}</div>
    <ul class="legs">${c.legs.map((l) => legHtml(l, be)).join("")}</ul>
    ${pairSum(c.ev_per_100, c.hit_prob, c.flex_ev_per_100)}
    <div class="sub small muted">Logged ${esc(when)}, at ${money(p.ev_per_100, { sign: true })} per $100. Ledger <span class="num">${esc(p.hash || "")}</span>.</div>
    ${c.edge_gone ? `<div class="edge-note">${esc(c.edge_note || "Edge gone")}</div>` : ""}
    <div class="acts"><button class="btn small primary" type="button" data-agent="${i}">Mock entry</button></div>
  </article>`;
}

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

export async function render(view, { actions, isCurrent, onShow }) {
  let data = await api.pickem();
  if (!isCurrent()) return;
  feedSwitch(actions, "pickem");
  let fetchedAt = Date.now();
  const be = data.break_even, pay = data.payout;
  let sport = "all";
  let picked = [];            // up to two bet_keys in the builder
  let showAll = false;
  let legsBy = new Map(allLegs(data).map((l) => [l.bet_key, l]));
  let showAllAlt = false;
  let typedPayout = "";       // the payout the user reads in the PrizePicks app, for a pair with a goblin or demon
  let game = "all";           // the builder's game filter
  let saved = new Set(data.saved || []);

  function filtered() {
    const legs = data.legs.filter((l) => (sport === "all" || l.sport === sport) && (game === "all" || l.event_id === game));
    const pairs = data.pairs.filter((p) => sport === "all" || p.sports.every((s) => s === sport));
    const agent = data.agent_entries.filter((c) => sport === "all" || (c.sports || []).every((s) => s === sport));
    return { legs, pairs, agent };
  }

  function trayHtml() {
    const legs = picked.map((k) => legsBy.get(k)).filter(Boolean);
    if (!legs.length) return `<p class="small" style="margin:0">Tap two picks from different games to price your own pair.</p>`;
    const names = legs.map((l) => `<span class="tray-leg">${esc(l.pick)} <b class="num">${pct(l.fair_prob, 1)}</b></span>`).join("");
    if (legs.length === 1) return `<div class="tray-legs">${names}</div><p class="small muted" style="margin:4px 0 0">Pick one more.</p>`;
    const [a, b] = legs;
    if (isAlt(a) || isAlt(b)) return altTrayHtml(names, a, b);
    let warn = "";
    if (a.event_id === b.event_id) warn = "These two are in the same game. Players in one game move together, so the simple math doesn't hold and mock entries need two games.";
    else if (nameKey(a) === nameKey(b)) warn = "That's the same player twice. Pick two different players.";
    else if (!a.gradeable || !b.gradeable) warn = "Kalshi doesn't list one of these players, so a mock entry couldn't be graded.";
    const ev = power(a.fair_prob, b.fair_prob, pay);
    return `<div class="tray-legs">${names}</div>
      <div class="tray-sum"><span>Both hit <b class="num">${pct(a.fair_prob * b.fair_prob, 1)}</b></span>
        <span>Worth <b class="num ${evClass(ev)}">${money(ev, { sign: true })}</b> per $100</span>
        <span class="muted">Flex <button class="q" type="button" data-explain="flex" aria-label="What is Flex?">?</button> ${money(flex(a.fair_prob, b.fair_prob), { sign: true })}</span></div>
      ${warn ? `<p class="small down" style="margin:4px 0 0">${esc(warn)}</p>` : ""}
      <div class="acts"><button class="btn small primary" type="button" data-mock-mine ${warn ? "disabled" : ""}>Mock entry</button>
        <button class="btn small" type="button" data-clear>Clear</button></div>`;
  }

  // A pair with a goblin or demon: PrizePicks sets its payout in the app, so we show what it needs, and its value
  // at the payout you type in.
  function altTrayHtml(names, a, b) {
    let warn = "";
    if (a.event_id === b.event_id) warn = "These two are in the same game, so their chances don't simply multiply. Pick two games.";
    else if (nameKey(a) === nameKey(b)) warn = "That's the same player twice. Pick two different players.";
    const hit = a.fair_prob * b.fair_prob;
    const x = Number(typedPayout);
    const ev = typedPayout !== "" && x > 0 ? 100 * (x * hit - 1) : null;
    return `<div class="tray-legs">${names}</div>
      <div class="tray-sum"><span>Both hit <b class="num">${pct(hit, 1)}</b></span>
        <span>Needs at least <b class="num">${mult(1 / hit)}</b> to break even</span></div>
      ${warn ? `<p class="small down" style="margin:4px 0 0">${esc(warn)}</p>` : `<label class="payout small">Payout PrizePicks shows for this pair
        <span class="payout-in"><input type="number" inputmode="decimal" min="1" max="100" step="0.01" data-payout value="${esc(typedPayout)}" placeholder="e.g. 1.5"><span>x</span></span></label>
      <p class="small" style="margin:4px 0 0" data-payout-out>${ev == null ? "Type the payout to see what the pair is worth." : `At ${esc(String(x))}x it's worth <b class="num ${evClass(ev)}">${money(ev, { sign: true })}</b> per $100.`}</p>`}
      <p class="tiny muted" style="margin:4px 0 0">Mock entries use standard lines at the fixed ${pay}x for now, because goblin and demon payouts vary pick by pick.</p>
      <div class="acts"><button class="btn small" type="button" data-clear>Clear</button></div>`;
  }

  function altRow(l) {
    const on = picked.includes(l.bet_key);
    const priced = l.fair_prob != null;
    return `<li><button type="button" class="line-btn ${l.kind}" data-pick="${esc(l.bet_key)}" aria-pressed="${on}" ${priced ? "" : "disabled"}>
      <span class="lb-top"><b><span class="pill ${l.kind}">${KIND[l.kind]}</span> ${esc(l.pick)}</b><span class="leg-p">${priced ? pct(l.fair_prob, 1) : "n/a"}</span></span>
      <span class="leg-sub">${esc(l.league)} · ${esc(l.away_team)} at ${esc(l.home_team)} · standard line ${l.standard_point == null ? "n/a" : esc(String(l.standard_point))}${priced ? ` · ${l.n_books} books` : ` · ${esc(l.note || "not priced")}`}</span>
      ${priced ? `<span class="meter" aria-hidden="true"><span class="fill" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span></span>` : ""}
    </button></li>`;
  }

  function altSection() {
    const alt = data.alt;
    if (!alt || !alt.legs.length) return "";
    const mine = alt.legs.filter((l) => sport === "all" || l.sport === sport);
    const gob = mine.filter((l) => l.kind === "goblin"), dem = mine.filter((l) => l.kind === "demon");
    const pairs = alt.pairs.filter((p) => sport === "all" || p.legs.every((l) => l.sport === sport));
    const list = (xs) => (showAllAlt ? xs : xs.slice(0, SHOW_ALT)).map(altRow).join("");
    return `<h2 class="sb-h">Goblins and demons <button class="q" type="button" data-explain="goblins" aria-label="What are goblins and demons?">?</button></h2>
      <p class="small muted">Lines away from the standard one, "More" only. A goblin is easier and pays less, a demon is harder and pays more. PrizePicks sets each payout in its app, so we show each line's chance from the sportsbooks and what a pair needs to pay. Tap two to check a payout you see.</p>
      ${pairs.length ? `<p class="label">Likeliest pairs</p>${reel(pairs.map((p, i) => `<article class="pp-card pair">
          <div class="pp-head"><span class="pill">#${i + 1}</span><span class="pp-head-note small">Needs <b class="num">${mult(p.break_even_payout)}</b> or more</span></div>
          <ul class="legs">${p.legs.map((l) => `<li class="leg"><div class="leg-top"><b>${l.kind === "standard" ? "" : `<span class="pill ${l.kind}">${KIND[l.kind]}</span> `}${esc(l.pick)}</b><span class="leg-p">${pct(l.fair_prob, 1)}</span></div>
            <div class="leg-sub">${esc(l.league)} · ${esc(short(l.away_team))} at ${esc(short(l.home_team))}</div></li>`).join("")}</ul>
          <div class="sub">Both hit: <b class="num">${pct(p.hit_prob, 1)}</b>. If PrizePicks pays less than ${mult(p.break_even_payout)} for this pair, it loses on average.</div>
          <div class="acts"><button class="btn small" type="button" data-use-alt="${alt.pairs.indexOf(p)}">Put in the builder</button></div></article>`), "Likeliest goblin and demon pairs")}` : ""}
      <p class="label">Goblins, likeliest first (${gob.length})</p><ul class="lines">${list(gob)}</ul>
      <p class="label">Demons, likeliest first (${dem.length})</p><ul class="lines">${list(dem)}</ul>
      ${!showAllAlt && (gob.length > SHOW_ALT || dem.length > SHOW_ALT) ? `<button class="btn small" type="button" data-all-alt>Show every goblin and demon</button>` : ""}
      <p class="tiny muted">Each chance is the median of at least ${alt.min_books} sportsbooks' own lines at that number (their alternate lines, with each book's cut removed), read between their two nearest lines when none sits exactly there. Whole-number lines aren't priced, because a tie's payout isn't published.</p>`;
  }

  // With one pick in the builder, lines from its game (or the same player) can't make a fair pair: grey them out.
  function blockedBy(l) {
    if (picked.length !== 1 || picked[0] === l.bet_key) return "";
    const a = legsBy.get(picked[0]);
    if (!a) return "";
    if (a.event_id === l.event_id) return "Same game as your first pick";
    if (nameKey(a) === nameKey(l)) return "Same player as your first pick";
    return "";
  }

  function lineRow(l) {
    const on = picked.includes(l.bet_key);
    const good = l.fair_prob >= be;
    const blocked = blockedBy(l);
    const s = l.snap;
    return `<li><button type="button" class="line-btn${blocked ? " blocked" : ""}" data-pick="${esc(l.bet_key)}" aria-pressed="${on}" ${blocked ? "aria-disabled=\"true\"" : ""}>
      <span class="lb-top"><b>${esc(l.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(l.fair_prob, 1)}</span></span>
      <span class="leg-sub">${blocked ? esc(blocked) : `${esc(short(l.away_team))} at ${esc(short(l.home_team))} · ${esc(startTime(l.commence_time))} · ${l.fair_source === "model" ? "props model" : `${l.n_books} books`}${l.gradeable ? "" : " · not on Kalshi"}`}</span>
      <span class="meter" aria-hidden="true"><span class="fill ${good ? "good" : ""}" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span><span class="tick" style="left:${(100 * be).toFixed(1)}%"></span></span>
      ${s ? `<span class="lb-snap"><span class="hstrip" aria-hidden="true">${s.marks.map((h) => `<i class="${mark(h)}"></i>`).join("")}</span><span class="num">${s.hits}/${s.n_last}</span></span>` : ""}
    </button></li>`;
  }

  function gameChips(legsAll) {
    const games = (data.games || []).filter((g) => sport === "all" || g.sport === sport);
    if (games.length < 2) return "";
    const n = (id) => legsAll.filter((l) => l.event_id === id).length;
    return `<div class="chips pp-games" role="group" aria-label="Game">
      <button class="chip" type="button" data-game="all" aria-pressed="${game === "all"}">All games</button>
      ${games.map((g) => `<button class="chip" type="button" data-game="${esc(g.event_id)}" aria-pressed="${game === g.event_id}">${esc(short(g.away_team))} at ${esc(short(g.home_team))} <span class="muted">${n(g.event_id)}</span></button>`).join("")}</div>`;
  }

  function paint() {
    const { legs, pairs, agent } = filtered();
    const best = pairs[0];
    const sports = data.sport_options;
    const counts = { over: legs.filter((l) => l.fair_prob >= be).length };
    const body = !data.legs.length ? emptyHtml(data) : `
      <p class="small muted pp-status">${legs.length} PrizePicks line${legs.length === 1 ? "" : "s"} in ${new Set(legs.map((l) => l.event_id)).size} game${new Set(legs.map((l) => l.event_id)).size === 1 ? "" : "s"}. Lines checked ${esc(ago((Date.now() - new Date(data.lines_at)) / 60000))}.</p>
      <div class="stats">
        <div class="stat"><b class="num">${pct(be, 1)}</b><span>Each pick needs <button class="q" type="button" data-explain="breakeven" aria-label="Why 57.7%?">?</button></span></div>
        <div class="stat"><b class="num">${counts.over} of ${legs.length}</b><span>Lines over ${pct(be, 1)}</span></div>
        <div class="stat"><b class="num ${best ? evClass(best.ev_per_100) : ""}">${best ? money(best.ev_per_100, { sign: true }) : "n/a"}</b><span>Best pair, per $100</span></div>
        <div class="stat"><b class="num down">${money(data.random_per_100, { sign: true })}</b><span>Two coin flips, per $100 <button class="q" type="button" data-explain="coinflip" aria-label="Why do two coin flips lose?">?</button></span></div>
      </div>
      ${agent.length ? `<h2 class="sb-h">The agent's entries</h2><p class="small muted">Logged before the games by the pick'em agent, after its checks.</p>${reel(agent.map((c, i) => agentHtml(c, i, be, saved.has(c.id))), "The agent's entries")}` : ""}
      <h2 class="sb-h">Best pairs right now</h2>
      <p class="small muted">The likeliest picks, paired across different games. Save one to follow it in My bets. ${best && best.ev_per_100 < 0 ? "Even the best pair loses on average right now: PrizePicks' lines sit close to the sportsbooks'." : ""}</p>
      ${pairs.length ? reel(pairs.map((p, i) => pairHtml(p, data.pairs.indexOf(p), be, `Best 2-pick #${i + 1}`, saved.has(p.card && p.card.id))), "Best pairs") : `<p class="small muted">Pairs need lines from at least two games.</p>`}
      ${altSection()}
      <h2 class="sb-h">Build your own</h2>
      <p class="small muted">Each game's likeliest lines first, games taking turns. Each shows the side the sportsbooks favor, and squares for the player's last games against that line. Tap two from different games.</p>
      ${gameChips(data.legs.filter((l) => sport === "all" || l.sport === sport))}
      <ul class="lines">${(showAll || game !== "all" ? legs : legs.filter((l) => l.top !== false).slice(0, SHOW)).map(lineRow).join("")}</ul>
      ${!showAll && game === "all" && legs.length > legs.filter((l) => l.top !== false).slice(0, SHOW).length ? `<button class="btn small" type="button" data-all>Show all ${legs.length} lines</button>` : ""}
      <details class="table-view"><summary>How the math works</summary>
        <p class="small">PrizePicks has no odds. A 2-pick Power Play pays ${pay}x your entry if both picks hit, and nothing otherwise. So a pick is only as good as its chance. We take the sportsbooks' over and under prices for the same player, stat and line, remove each book's cut, and average them (3 or more books on the exact line). Otherwise the props model, fitted to the books' lines, gives the chance.</p>
        <p class="small">Two picks from different games multiply: ${pay} × chance 1 × chance 2 − 1 is what the entry is worth. With two equal picks, each needs ${pct(be, 1)}. A whole-number line can tie, and a hit plus a tie pays half, so ties count as half a hit. A Flex play (2x if both hit, 0.5x if one does) needs ${pct(data.flex_break_even, 1)} per pick.</p>
        <p class="small">Computed by code from the newest prop pull of each game, not by a language model. Payouts can differ by state and promotion, so check the app.</p></details>
      <p class="card-foot" style="margin:14px 0 0">Paper bets only. 21+. Gambling problem? Call ${HELP}.</p>`;
    view.innerHTML = `<div class="page pp">
      <h1>PrizePicks 2-pick</h1>
      <p class="lede">PrizePicks has no odds, so we price each pick with the sportsbooks' lines for the same player and stat, then pair picks from different games.</p>
      ${sports.length > 1 && data.legs.length ? `<div class="seg sb-filter" role="group" aria-label="Sport">${[{ key: "all", name: "All" }, ...sports].map((s) => `<button type="button" data-sport="${esc(s.key)}" aria-pressed="${s.key === sport}">${esc(s.name)}</button>`).join("")}</div>` : ""}
      ${body}
    </div>
    ${data.legs.length ? `<div class="tray" role="region" aria-label="Your pair" aria-live="polite"${picked.length ? "" : " hidden"}>${trayHtml()}</div>` : ""}`;
  }
  // "2 of 12" under each row of cards, following the swipe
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
  paintAll();

  const repaintTray = () => { const t = view.querySelector(".tray"); if (t) { t.innerHTML = trayHtml(); t.hidden = !picked.length; } };
  // the builder's lines: pressed state, and greyed out lines from the first pick's game
  const repaintLines = () => {
    for (const b of view.querySelectorAll("[data-pick]")) {
      b.setAttribute("aria-pressed", String(picked.includes(b.dataset.pick)));
      const l = legsBy.get(b.dataset.pick);
      if (!l || isAlt(l)) continue;
      const why = blockedBy(l);
      b.classList.toggle("blocked", !!why);
      if (why) b.setAttribute("aria-disabled", "true"); else b.removeAttribute("aria-disabled");
      const sub = b.querySelector(".leg-sub");
      if (sub) sub.textContent = why || `${short(l.away_team)} at ${short(l.home_team)} · ${startTime(l.commence_time)} · ${l.fair_source === "model" ? "props model" : `${l.n_books} books`}${l.gradeable ? "" : " · not on Kalshi"}`;
    }
    repaintTray();
  };

  // Save or unsave a pair: it goes to My bets → Saved, where it's followed and graded like a saved feed card.
  async function toggleSave(btn) {
    const id = btn.dataset.save;
    const card = [...data.pairs.map((p) => p.card), ...data.agent_entries].find((c) => c && c.id === id);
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

  function onClick(e) {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.sport) { sport = t.dataset.sport; game = "all"; picked = []; return paintAll(); }
    if (t.dataset.game) { game = t.dataset.game; return paintAll(); }
    if (t.dataset.save) return toggleSave(t);
    if (t.dataset.all !== undefined) { showAll = true; return paintAll(); }
    if (t.dataset.allAlt !== undefined) { showAllAlt = true; return paintAll(); }
    if (t.dataset.useAlt !== undefined) {
      const p = data.alt.pairs[Number(t.dataset.useAlt)];
      picked = p.legs.map((l) => l.bet_key).filter((k) => legsBy.has(k));
      showAllAlt = true; showAll = true;
      paintAll();
      return;
    }
    if (t.dataset.pick) {
      const k = t.dataset.pick;
      if (t.classList.contains("blocked")) return toast("Pick from a different game: players in one game move together.");
      if (picked.includes(k)) picked = picked.filter((x) => x !== k);
      else picked = [...picked, k].slice(-2);
      return repaintLines();
    }
    if (t.dataset.clear !== undefined) {
      picked = [];
      typedPayout = "";
      return repaintLines();
    }
    if (t.dataset.use !== undefined) {
      const p = data.pairs[Number(t.dataset.use)];
      picked = p.legs.map((l) => l.bet_key).filter((k) => legsBy.has(k));
      showAll = true;
      paintAll();
      return;
    }
    if (t.dataset.mock !== undefined) return openMockEntry(data.pairs[Number(t.dataset.mock)]);
    if (t.dataset.agent !== undefined) {
      const c = filtered().agent[Number(t.dataset.agent)];
      return openMockEntry(c, { pickSeq: c.pick_seq });
    }
    if (t.dataset.mockMine !== undefined) {
      const legs = picked.map((k) => legsBy.get(k));
      const [a, b] = legs;
      return openMockEntry({ legs, payout: pay, hit_prob: a.fair_prob * b.fair_prob, ev_per_100: power(a.fair_prob, b.fair_prob, pay) });
    }
  }
  view.addEventListener("click", onClick);
  // the payout box: update the value line as the user types, without redrawing the box (keeps focus)
  const onInput = (e) => {
    if (!e.target.matches || !e.target.matches("[data-payout]")) return;
    typedPayout = e.target.value;
    const legs = picked.map((k) => legsBy.get(k)).filter(Boolean);
    const out = view.querySelector("[data-payout-out]");
    if (legs.length !== 2 || !out) return;
    const hit = legs[0].fair_prob * legs[1].fair_prob, x = Number(typedPayout);
    const ev = typedPayout !== "" && x > 0 ? 100 * (x * hit - 1) : null;
    out.innerHTML = ev == null ? "Type the payout to see what the pair is worth."
      : `At ${esc(String(x))}x it's worth <b class="num ${evClass(ev)}">${money(ev, { sign: true })}</b> per $100.`;
  };
  view.addEventListener("input", onInput);
  // coming back after a couple of minutes: new lines quietly, keeping the filter, the builder and the scroll
  onShow(async () => {
    if (Date.now() - fetchedAt < 120000) return;
    fetchedAt = Date.now();
    try {
      const fresh = await api.pickem();
      if (!isCurrent()) return;
      const y = window.scrollY;
      data = fresh;
      saved = new Set(data.saved || []);
      legsBy = new Map(allLegs(data).map((l) => [l.bet_key, l]));
      picked = picked.filter((k) => legsBy.has(k));
      paintAll();
      if (!view.hidden) window.scrollTo(0, y);
    } catch { /* keep what's on screen */ }
  });
  return () => { view.removeEventListener("click", onClick); view.removeEventListener("input", onInput); };
}
