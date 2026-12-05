// Saved cards with live status: the price now at your books, started, or the result at the saved price.
import { api } from "./api.js";
import { american, countdown, esc, evClass, money, startTime } from "./format.js";
import { openMockBet } from "./mockbet.js";
import { toast } from "./sheet.js";

const RESULT = { win: "Won", loss: "Lost", push: "Push" };

function itemHtml(it, i) {
  const c = it.card;
  const venue = c.venue_name || c.venue;
  let status = "";
  if (it.state === "upcoming") {
    const now = it.now;
    status = `<span class="pill">${esc(countdown(c.commence_time))}</span>`;
    const nowLine = now
      ? `Best at your books now: <b>${esc(now.venue_name)} ${american(now.price_american)}</b>, <span class="${evClass(now.ev_per_100)}">${now.ev_per_100 == null ? "" : money(now.ev_per_100, { sign: true }) + " per $100"}</span>`
      : "Not offered at your books right now.";
    return `<div class="item">
      <div class="top"><div class="title">${esc(c.bet)}</div>${status}</div>
      <div class="sub">${esc(c.away_team)} at ${esc(c.home_team)} · ${esc(startTime(c.commence_time))}</div>
      <div class="sub">Saved at ${esc(venue)} ${american(c.price_american)}${it.note ? `. <span class="down">${esc(it.note)}</span>` : ""}</div>
      <div class="sub">${nowLine}</div>
      <div class="acts">${now ? `<button class="btn primary small" type="button" data-mock="${i}">Mock bet</button>` : ""}
        <button class="btn small" type="button" data-remove="${i}">Remove</button></div></div>`;
  }
  if (it.state === "final") {
    const pill = `<span class="pill ${it.result}">${RESULT[it.result] || esc(it.result)}</span>`;
    return `<div class="item">
      <div class="top"><div class="title">${esc(c.bet)}</div>${pill}</div>
      <div class="sub">${it.home_score != null ? `${esc(c.away_team)} ${it.away_score} at ${esc(c.home_team)} ${it.home_score} · final`
        : `${esc(c.away_team)} at ${esc(c.home_team)} · settled by Kalshi`}</div>
      <div class="sub">At the saved price (${esc(venue)} ${american(c.price_american)}), $100 would have
        ${it.profit_per_100 > 0 ? "made" : it.profit_per_100 < 0 ? "lost" : "returned"}
        <b class="${evClass(it.profit_per_100)}">${money(Math.abs(it.profit_per_100))}</b>.</div>
      <div class="acts"><button class="btn small" type="button" data-remove="${i}">Remove</button></div></div>`;
  }
  return `<div class="item">
    <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill">Started</span></div>
    <div class="sub">${esc(c.away_team)} at ${esc(c.home_team)} · ${esc(startTime(c.commence_time))}</div>
    <div class="sub">Saved at ${esc(venue)} ${american(c.price_american)}. ${esc(it.note)}</div></div>`;
}

export async function render(view, { isCurrent }) {
  const data = await api.saved();
  if (!isCurrent()) return;
  const items = data.items.slice().sort((a, b) => (a.saved_at < b.saved_at ? 1 : -1));
  const draw = () => {
    const upcoming = items.filter((it) => it.state === "upcoming");
    const done = items.filter((it) => it.state !== "upcoming");
    view.innerHTML = `<div class="page">
      <h1>Saved</h1>
      <p class="lede">Bets you swiped right on. Prices update after each scheduled price check. Results show after the final score.</p>
      ${items.length ? "" : `<div class="empty"><h2>Nothing saved yet</h2><p>Swipe right on a card in the feed, or tap Save.</p><a class="btn" href="#/feed">Open the feed</a></div>`}
      ${upcoming.length ? `<p class="section-title">Upcoming</p>${upcoming.map((it) => itemHtml(it, items.indexOf(it))).join("")}` : ""}
      ${done.length ? `<p class="section-title">Started and finished</p>${done.map((it) => itemHtml(it, items.indexOf(it))).join("")}` : ""}
    </div>`;
  };
  draw();
  const onClick = async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.mock) {
      const it = items[Number(t.dataset.mock)];
      openMockBet(it.now, { pickSeq: it.card.pick_seq });
    } else if (t.dataset.remove) {
      const it = items[Number(t.dataset.remove)];
      t.disabled = true;
      try {
        await api.undo(it.card.id);
        items.splice(items.indexOf(it), 1);
        draw();
        toast("Removed from Saved");
      } catch (err) {
        t.disabled = false;
        toast(err.message);
      }
    }
  };
  view.addEventListener("click", onClick);
  return () => view.removeEventListener("click", onClick);
}
