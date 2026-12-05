// My bets: the user's mock bets, open and settled, with their record. Graded by the same referee code as
// the agents' picks, after each scores check.
import { api } from "./api.js";
import { american, countdown, esc, evClass, money, pct, startTime } from "./format.js";
import { toast } from "./sheet.js";

const RESULT = { win: "Won", loss: "Lost", push: "Push", void: "Void" };

const ENTRY_RESULT = { win: "Won", loss: "Lost", partial: "Paid 1.5x", void: "Refunded" };
const LEG_RESULT = { win: "hit", loss: "miss", tie: "tie", dnp: "didn't play" };

function entryOpenHtml(b) {
  const started = new Date(b.commence_time) <= new Date();
  return `<div class="item">
    <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill">${started ? "Started" : esc(countdown(b.commence_time))}</span></div>
    <div class="sub">PrizePicks 2-pick · first game ${esc(startTime(b.commence_time))}</div>
    <div class="sub"><b>${money(b.stake)}</b> entry. Pays <b class="up">${money(b.to_win, { sign: true })}</b> if both hit.
      Chance it loses ${pct(b.prob_lose)}. Expected result <span class="${evClass(b.expected_profit)}">${money(b.expected_profit, { sign: true })}</span>.</div>
    ${started ? "" : `<div class="acts"><button class="btn small" type="button" data-cancel="${esc(b.id)}">Cancel entry</button></div>`}
  </div>`;
}

function entrySettledHtml(b) {
  const legs = (b.leg_results || []).map((l) => `${esc(l.pick)}: ${l.value == null ? "" : `${l.value}, `}${LEG_RESULT[l.result] || esc(l.result)}`).join(". ");
  return `<div class="item">
    <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill ${b.result === "partial" ? "win" : b.result}">${ENTRY_RESULT[b.result] || esc(b.result)}</span></div>
    <div class="sub">${legs ? `${legs}. ` : ""}Settled by Kalshi's player stats.</div>
    <div class="sub">${money(b.stake)} entry: <b class="${evClass(b.profit)}">${money(b.profit, { sign: true })}</b>${b.note ? `. ${esc(b.note)}` : ""}</div>
  </div>`;
}

function openHtml(b) {
  if (b.kind === "entry") return entryOpenHtml(b);
  const started = new Date(b.commence_time) <= new Date();
  return `<div class="item">
    <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill">${started ? "Started" : esc(countdown(b.commence_time))}</span></div>
    <div class="sub">${esc(b.away_team)} at ${esc(b.home_team)} · ${esc(startTime(b.commence_time))}</div>
    <div class="sub"><b>${money(b.stake)}</b> at ${esc(b.venue_name || b.venue)} ${american(b.price_american)}. Wins <b class="up">${money(b.to_win, { sign: true })}</b>.
      Chance it loses ${pct(b.prob_lose)}. Expected result <span class="${evClass(b.expected_profit)}">${b.expected_profit == null ? "n/a" : money(b.expected_profit, { sign: true })}</span>.</div>
    ${started ? "" : `<div class="acts"><button class="btn small" type="button" data-cancel="${esc(b.id)}">Cancel bet</button></div>`}
  </div>`;
}

function settledHtml(b) {
  if (b.kind === "entry") return entrySettledHtml(b);
  const score = b.home_score != null ? ` · final ${esc(b.away_team)} ${b.away_score}, ${esc(b.home_team)} ${b.home_score}`
    : String(b.market || "").startsWith("player_") && b.status === "settled" ? " · settled by Kalshi" : "";
  return `<div class="item">
    <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill ${b.result}">${RESULT[b.result] || esc(b.result)}</span></div>
    <div class="sub">${esc(b.away_team)} at ${esc(b.home_team)}${score}</div>
    <div class="sub">${money(b.stake)} at ${american(b.price_american)}: <b class="${evClass(b.profit)}">${money(b.profit, { sign: true })}</b>${b.result === "void" ? `. ${esc(b.note || "No final score was found, so the bet was voided.")}` : ""}</div>
  </div>`;
}

export async function render(view, { isCurrent }) {
  let data = await api.mockBets();
  if (!isCurrent()) return;
  const draw = () => {
    const bets = data.bets.slice().sort((a, b) => (a.placed_at < b.placed_at ? 1 : -1));
    const open = bets.filter((b) => b.status === "open");
    const settled = bets.filter((b) => b.status === "settled");
    const s = data.summary;
    const record = `${s.wins}–${s.losses}${s.pushes ? `–${s.pushes}` : ""}`;
    view.innerHTML = `<div class="page">
      <h1>My bets</h1>
      <p class="lede">Your mock bets. Play money only. Each is graded after the final score, at the price you confirmed.</p>
      ${bets.length ? `<div class="stats">
        <div class="stat"><b>${s.settled ? record : "0–0"}</b><span>Won–lost${s.pushes ? "–push" : ""}</span></div>
        <div class="stat"><b class="${evClass(s.profit)}">${money(s.profit, { sign: true })}</b><span>Profit on ${money(s.staked)} settled</span></div>
        <div class="stat"><b>${s.roi == null ? "n/a" : pct(s.roi, 1)}</b><span>Return on settled bets</span></div>
        <div class="stat"><b class="${evClass(s.expected_profit)}">${money(s.expected_profit, { sign: true })}</b><span>Expected profit on those bets</span></div>
      </div>
      <p class="small muted">Expected profit is what those bets were worth on average at the fair chance when you placed them. Over a few bets, luck swamps it. Over hundreds, results drift toward it.</p>` :
      `<div class="empty"><h2>No mock bets yet</h2><p>Tap Mock bet on any card to see how a bet would turn out, without real money.</p><a class="btn" href="#/feed">Open the feed</a></div>`}
      ${open.length ? `<p class="section-title">Open (${open.length}, ${money(s.open_stake)} at stake)</p>${open.map(openHtml).join("")}` : ""}
      ${settled.length ? `<p class="section-title">Settled</p>${settled.map(settledHtml).join("")}` : ""}
    </div>`;
  };
  draw();
  const onClick = async (e) => {
    const t = e.target.closest("button[data-cancel]");
    if (!t) return;
    t.disabled = true;
    try {
      await api.cancelMockBet(t.dataset.cancel);
      data = await api.mockBets();
      draw();
      toast("Mock bet cancelled");
    } catch (err) {
      t.disabled = false;
      toast(err.message);
    }
  };
  view.addEventListener("click", onClick);
  return () => view.removeEventListener("click", onClick);
}
