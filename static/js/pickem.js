// PrizePicks: every PrizePicks line priced with the sportsbooks' own lines, the best 2-pick Power Plays you
// could build from them, goblins and demons with the payout a pair of them needs, and a builder for your own pair.
// All chances come from the server's code. This page only multiplies two chances (3 x p1 x p2 - 1, or the payout
// you type for goblins and demons) so the builder can answer as you tap.
import { api } from "./api.js";
import { ago, esc, evClass, money, pct, startTime } from "./format.js";
import { openMockEntry } from "./mockbet.js";
import { explain } from "./sheet.js";

const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;
const SHOW = 40;
const SHOW_ALT = 10;
const KIND = { goblin: "Goblin", demon: "Demon" };
const isAlt = (l) => l.kind === "goblin" || l.kind === "demon";
const allLegs = (d) => [...d.legs, ...((d.alt && d.alt.legs) || []).filter((l) => l.fair_prob != null)];
const mult = (x) => `${x.toFixed(2)}x`;

const power = (p1, p2, pay) => 100 * (pay * p1 * p2 - 1);
const flex = (p1, p2) => 100 * (2 * p1 * p2 + 0.5 * (p1 * (1 - p2) + p2 * (1 - p1)) - 1);
const nameKey = (leg) => `${leg.sport}|${String(leg.player).toLowerCase().replace(/[^a-z ]/g, "").trim()}`;

// One pick: what it is, its game, and its fair chance on a meter with the 57.7% break-even marked.
function legHtml(leg, be) {
  const good = leg.fair_prob >= be;
  return `<li class="leg">
    <div class="leg-top"><b>${esc(leg.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(leg.fair_prob, 1)}</span></div>
    <div class="leg-sub">${esc(leg.league)} · ${esc(leg.away_team)} at ${esc(leg.home_team)} · ${esc(startTime(leg.commence_time))}</div>
    <div class="meter" role="img" aria-label="Fair chance ${pct(leg.fair_prob, 1)}. Each pick needs ${pct(be, 1)} to break even.">
      <span class="fill ${good ? "good" : ""}" style="width:${(100 * leg.fair_prob).toFixed(1)}%"></span>
      <span class="tick" style="left:${(100 * be).toFixed(1)}%"></span></div>
  </li>`;
}

function pairHtml(p, i, be, label) {
  return `<article class="item pair">
    <div class="top"><span class="pill">${esc(label || `#${i + 1}`)}</span>
      <span class="pair-ev"><b class="num ${evClass(p.ev_per_100)}">${money(p.ev_per_100, { sign: true })}</b> <span class="muted small">per $100</span></span></div>
    <ul class="legs">${p.legs.map((l) => legHtml(l, be)).join("")}</ul>
    <div class="sub">Both hit: <b class="num">${pct(p.hit_prob, 1)}</b> · Pays ${p.payout}x <button class="q" type="button" data-explain="power" aria-label="What is a Power Play?">?</button> · Flex instead <button class="q" type="button" data-explain="flex" aria-label="What is Flex?">?</button>: <b class="num ${evClass(p.flex_ev_per_100)}">${money(p.flex_ev_per_100, { sign: true })}</b></div>
    ${p.edge_note ? `<div class="edge-note" style="margin-top:8px">${esc(p.edge_note)}</div>` : ""}
    <div class="acts">${p.gradeable === false
      ? `<span class="small muted">Kalshi doesn't list one of these players, so a mock entry couldn't be graded.</span>`
      : `<button class="btn small primary" type="button" data-mock="${i}">Mock entry</button>`}
      <button class="btn small" type="button" data-use="${i}">Put in the builder</button></div>
  </article>`;
}

function agentHtml(c, i, be) {
  const p = c.pick || {};
  const when = p.logged_at ? new Date(p.logged_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
  return `<article class="item pair agent ${c.edge_gone ? "gone" : ""}">
    <div class="top"><span class="pill gold">Agent entry #${esc(String(p.seq))}</span>
      <span class="pair-ev"><b class="num ${evClass(c.ev_per_100)}">${money(c.ev_per_100, { sign: true })}</b> <span class="muted small">per $100 now</span></span></div>
    <ul class="legs">${c.legs.map((l) => legHtml(l, be)).join("")}</ul>
    <div class="sub">Logged ${esc(when)}, at ${money(p.ev_per_100, { sign: true })} per $100. Ledger <span class="num">${esc(p.hash || "")}</span>.</div>
    ${c.edge_gone ? `<div class="edge-note" style="margin-top:8px">${esc(c.edge_note || "Edge gone")}</div>` : ""}
    <div class="acts"><button class="btn small primary" type="button" data-agent="${i}">Mock entry</button></div>
  </article>`;
}

function emptyHtml(data) {
  const n = data.next_lines;
  const next = !n ? "There are no upcoming games in our schedule yet."
    : n.paused ? n.paused
    : `The next lines should arrive around <b>${esc(new Date(n.at).toLocaleString("en-US", { weekday: "short", hour: "numeric", minute: "2-digit" }))}</b> (${esc(n.league)}).`;
  return `<div class="empty"><h2>No PrizePicks lines right now</h2>
    <p>PrizePicks lines come with our player prop pulls: one in the morning for the day's games, and one about 3 hours before each game. Once a game starts, its lines leave the board.</p>
    <p>${next}</p>
    <a class="btn" href="#/scoreboard">See how past entries did</a></div>`;
}

export async function render(view, { isCurrent, onShow }) {
  let data = await api.pickem();
  if (!isCurrent()) return;
  let fetchedAt = Date.now();
  const be = data.break_even, pay = data.payout;
  let sport = "all";
  let picked = [];            // up to two bet_keys in the builder
  let showAll = false;
  let legsBy = new Map(allLegs(data).map((l) => [l.bet_key, l]));
  let showAllAlt = false;
  let typedPayout = "";       // the payout the user reads in the PrizePicks app, for a pair with a goblin or demon

  function filtered() {
    const legs = data.legs.filter((l) => sport === "all" || l.sport === sport);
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
      ${pairs.length ? `<p class="label">Likeliest pairs</p><div class="alt-pairs">${pairs.map((p, i) => `<article class="item pair">
          <div class="top"><span class="pill">#${i + 1}</span><span class="pair-ev small">Needs <b class="num">${mult(p.break_even_payout)}</b> or more</span></div>
          <ul class="legs">${p.legs.map((l) => `<li class="leg"><div class="leg-top"><b>${l.kind === "standard" ? "" : `<span class="pill ${l.kind}">${KIND[l.kind]}</span> `}${esc(l.pick)}</b><span class="leg-p">${pct(l.fair_prob, 1)}</span></div>
            <div class="leg-sub">${esc(l.league)} · ${esc(l.away_team)} at ${esc(l.home_team)}</div></li>`).join("")}</ul>
          <div class="sub">Both hit: <b class="num">${pct(p.hit_prob, 1)}</b>. If PrizePicks pays less than ${mult(p.break_even_payout)} for this pair, it loses on average.</div>
          <div class="acts"><button class="btn small" type="button" data-use-alt="${alt.pairs.indexOf(p)}">Put in the builder</button></div></article>`).join("")}</div>` : ""}
      <p class="label">Goblins, likeliest first (${gob.length})</p><ul class="lines">${list(gob)}</ul>
      <p class="label">Demons, likeliest first (${dem.length})</p><ul class="lines">${list(dem)}</ul>
      ${!showAllAlt && (gob.length > SHOW_ALT || dem.length > SHOW_ALT) ? `<button class="btn small" type="button" data-all-alt>Show every goblin and demon</button>` : ""}
      <p class="tiny muted">Each chance is the median of at least ${alt.min_books} sportsbooks' own lines at that number (their alternate lines, with each book's cut removed), read between their two nearest lines when none sits exactly there. Whole-number lines aren't priced, because a tie's payout isn't published.</p>`;
  }

  function lineRow(l) {
    const on = picked.includes(l.bet_key);
    const good = l.fair_prob >= be;
    return `<li><button type="button" class="line-btn" data-pick="${esc(l.bet_key)}" aria-pressed="${on}">
      <span class="lb-top"><b>${esc(l.pick)}</b><span class="leg-p ${good ? "up" : ""}">${pct(l.fair_prob, 1)}</span></span>
      <span class="leg-sub">${esc(l.league)} · ${esc(l.away_team)} at ${esc(l.home_team)} · ${esc(startTime(l.commence_time))} · ${l.fair_source === "model" ? "props model" : `${l.n_books} books`}${l.gradeable ? "" : " · not on Kalshi"}</span>
      <span class="meter" aria-hidden="true"><span class="fill ${good ? "good" : ""}" style="width:${(100 * l.fair_prob).toFixed(1)}%"></span><span class="tick" style="left:${(100 * be).toFixed(1)}%"></span></span>
    </button></li>`;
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
      ${agent.length ? `<h2 class="sb-h">The agent's entries</h2><p class="small muted">Logged before the games by the pick'em agent, after its checks. Re-priced with the newest lines.</p>${agent.map((c, i) => agentHtml(c, i, be)).join("")}` : ""}
      <h2 class="sb-h">Best pairs right now</h2>
      <p class="small muted">The likeliest picks, paired across different games, as 2-pick Power Plays <button class="q" type="button" data-explain="power" aria-label="What is a Power Play?">?</button>. ${best && best.ev_per_100 < 0 ? "Even the best pair loses on average right now: PrizePicks' lines sit close to the sportsbooks'." : ""}</p>
      ${pairs.length ? pairs.map((p, i) => pairHtml(p, data.pairs.indexOf(p), be, `#${i + 1}`)).join("") : `<p class="small muted">Pairs need lines from at least two games.</p>`}
      ${altSection()}
      <h2 class="sb-h">Build your own</h2>
      <p class="small muted">Every PrizePicks line on the board, likeliest first. Each shows the side the sportsbooks favor. Tap two.</p>
      <ul class="lines">${(showAll ? legs : legs.slice(0, SHOW)).map(lineRow).join("")}</ul>
      ${!showAll && legs.length > SHOW ? `<button class="btn small" type="button" data-all>Show all ${legs.length} lines</button>` : ""}
      <details class="table-view"><summary>How the math works</summary>
        <p class="small">PrizePicks has no odds. A 2-pick Power Play pays ${pay}x your entry if both picks hit, and nothing otherwise. So a pick is only as good as its chance. We take the sportsbooks' over and under prices for the same player, stat and line, remove each book's cut, and average them (3 or more books on the exact line). Otherwise the props model, fitted to the books' lines, gives the chance.</p>
        <p class="small">Two picks from different games multiply: ${pay} × chance 1 × chance 2 − 1 is what the entry is worth. With two equal picks, each needs ${pct(be, 1)}. A whole-number line can tie, and a hit plus a tie pays half, so ties count as half a hit. A Flex play (2x if both hit, 0.5x if one does) needs ${pct(data.flex_break_even, 1)} per pick.</p>
        <p class="small">Computed by code from the newest prop pull of each game, not by a language model. Payouts can differ by state and promotion, so check the app.</p></details>
      <p class="card-foot" style="margin:14px 0 0">Paper bets only. 21+. Gambling problem? Call ${HELP}.</p>`;
    view.innerHTML = `<div class="page pp">
      <h1>PrizePicks 2-pick</h1>
      <p class="lede">PrizePicks has no odds, so we price each pick with the sportsbooks' own lines for the same player and stat, then pair the best two from different games.</p>
      ${sports.length > 1 && data.legs.length ? `<div class="seg sb-filter" role="group" aria-label="Sport">${[{ key: "all", name: "All" }, ...sports].map((s) => `<button type="button" data-sport="${esc(s.key)}" aria-pressed="${s.key === sport}">${esc(s.name)}</button>`).join("")}</div>` : ""}
      ${body}
    </div>
    ${data.legs.length ? `<div class="tray" role="region" aria-label="Your pair" aria-live="polite"${picked.length ? "" : " hidden"}>${trayHtml()}</div>` : ""}`;
  }
  paint();

  const repaintTray = () => { const t = view.querySelector(".tray"); if (t) { t.innerHTML = trayHtml(); t.hidden = !picked.length; } };

  function onClick(e) {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.sport) { sport = t.dataset.sport; picked = []; return paint(); }
    if (t.dataset.all !== undefined) { showAll = true; return paint(); }
    if (t.dataset.allAlt !== undefined) { showAllAlt = true; return paint(); }
    if (t.dataset.useAlt !== undefined) {
      const p = data.alt.pairs[Number(t.dataset.useAlt)];
      picked = p.legs.map((l) => l.bet_key).filter((k) => legsBy.has(k));
      showAllAlt = true; showAll = true;
      paint();
      return;
    }
    if (t.dataset.pick) {
      const k = t.dataset.pick;
      if (picked.includes(k)) picked = picked.filter((x) => x !== k);
      else picked = [...picked, k].slice(-2);
      for (const b of view.querySelectorAll("[data-pick]")) b.setAttribute("aria-pressed", String(picked.includes(b.dataset.pick)));
      return repaintTray();
    }
    if (t.dataset.clear !== undefined) {
      picked = [];
      typedPayout = "";
      for (const b of view.querySelectorAll("[data-pick]")) b.setAttribute("aria-pressed", "false");
      return repaintTray();
    }
    if (t.dataset.use !== undefined) {
      const p = data.pairs[Number(t.dataset.use)];
      picked = p.legs.map((l) => l.bet_key).filter((k) => legsBy.has(k));
      showAll = true;
      paint();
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
      legsBy = new Map(allLegs(data).map((l) => [l.bet_key, l]));
      picked = picked.filter((k) => legsBy.has(k));
      paint();
      if (!view.hidden) window.scrollTo(0, y);
    } catch { /* keep what's on screen */ }
  });
  return () => { view.removeEventListener("click", onClick); view.removeEventListener("input", onInput); };
}
