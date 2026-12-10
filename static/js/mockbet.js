// The mock bet sheet, shared by the feed and Saved. It always places at the newest recorded price.
// If the price changed since the user looked, the server refuses (409) and we show the new price to confirm.
import { api } from "./api.js";
import { american, ago, esc, money, pct } from "./format.js";
import { closeSheet, explain, openSheet, toast } from "./sheet.js";

const AMOUNTS = [10, 25, 50, 100];

function toWin(stake, d) { return stake * (d - 1); }

// q: a quote (bet_key, venue, venue_name, price_decimal, price_american, fair_prob, bet, teams, commence_time,
// age_minutes). opts: { books: [{venue, venue_name, price_american}], other: {bet_key, bet}, pickSeq, cardId }
// cardId: the feed card the bet came from. That card leaves the feed and Saved once it has a mock bet.
export function openMockBet(q, opts = {}) {
  let quote = q;
  let side = "this";
  const original = { quote: q, books: opts.books || [] };
  let stake = 25;

  const sheet = openSheet(`
    <div class="label">Mock bet <button class="q" type="button" data-explain="mock" aria-label="What is a mock bet?">?</button></div>
    <h2 data-f="bet"></h2>
    <p class="muted small" data-f="matchup"></p>
    ${opts.other ? `<div class="seg" role="group" aria-label="Side">
        <button type="button" data-side="this" aria-pressed="true"></button>
        <button type="button" data-side="other" aria-pressed="false"></button></div>` : ""}
    <div data-f="books"></div>
    <label class="amount"><span>$</span><input type="text" inputmode="decimal" autocomplete="off" aria-label="Amount" value="${stake}"></label>
    <div class="chips" role="group" aria-label="Quick amounts">${AMOUNTS.map((a) => `<button class="chip" type="button" data-amt="${a}">$${a}</button>`).join("")}</div>
    <div style="margin-top:10px" data-f="rows"></div>
    <div data-f="notice"></div>
    <div class="actions">
      <button class="btn" type="button" data-cancel>Cancel</button>
      <button class="btn primary" type="button" data-place>Place mock bet</button>
    </div>
    <p class="tiny muted" style="text-align:center;margin:10px 0 0">Play money. Nothing is placed anywhere and no money moves.</p>`,
  { label: "Mock bet" });

  const $ = (sel) => sheet.querySelector(sel);
  const input = $("input");
  const notice = $("[data-f=notice]");
  const place = $("[data-place]");

  function setNotice(text, kind = "warn") {
    notice.innerHTML = text ? `<div class="notice ${kind}" role="alert">${esc(text)}</div>` : "";
  }

  function parseStake() {
    const v = Number(String(input.value).replace(/[$,\s]/g, ""));
    return Number.isFinite(v) ? Math.floor(v * 100) / 100 : NaN;
  }

  function draw() {
    $("[data-f=bet]").textContent = quote.bet;
    $("[data-f=matchup]").textContent = `${quote.away_team} at ${quote.home_team}`;
    if (opts.other) {
      $("[data-side=this]").textContent = original.quote.bet;
      $("[data-side=other]").textContent = opts.other.bet;
    }
    const books = side === "this" ? original.books : [];
    $("[data-f=books]").innerHTML = books.length > 1
      ? `<fieldset><legend>Book</legend><div class="chips" role="group" aria-label="Book">${books.map((b) =>
          `<button class="chip" type="button" data-venue="${esc(b.venue)}" aria-pressed="${b.venue === quote.venue}">${esc(b.venue_name)} ${american(b.price_american)}</button>`).join("")}</div></fieldset>`
      : "";
    const s = parseStake();
    const ok = s >= 0.01 && s <= 100000;
    const d = quote.price_decimal;
    const fair = quote.fair_prob;
    const exp = fair == null || !ok ? null : s * (fair * d - 1);
    $("[data-f=rows]").innerHTML = `
      <div class="row"><span>Price at ${esc(quote.venue_name)}</span><b>${american(quote.price_american)}</b></div>
      <div class="row"><span>If it wins, you make</span><b class="up">${ok ? money(toWin(s, d), { sign: true }) : "n/a"}</b></div>
      <div class="row"><span>If it loses, you lose</span><b class="down">${ok ? money(-s) : "n/a"}</b></div>
      <div class="row"><span>Chance this loses</span><b>${fair == null ? "n/a" : pct(1 - fair)}</b></div>
      <div class="row"><span>Expected result <button class="q" type="button" data-explain="ev" aria-label="What is expected result?">?</button></span>
        <b class="${exp == null ? "" : exp >= 0 ? "up" : "down"}">${exp == null ? "n/a" : money(exp, { sign: true })}</b></div>
      <p class="tiny muted" style="margin:6px 0 0">Odds checked ${esc(ago(quote.age_minutes))}. Expected result is the average over many bets like this, if the fair chance is right.</p>`;
    place.disabled = !ok;
    if (!ok && String(input.value).trim() !== "") setNotice("Enter an amount from $0.01 to $100,000.", "bad");
    else if (notice.querySelector(".bad") && ok) setNotice("");
    for (const c of sheet.querySelectorAll("[data-amt]")) c.setAttribute("aria-pressed", String(Number(c.dataset.amt) === s));
  }

  async function switchTo(betKey, venue) {
    try {
      quote = await api.quote(betKey, venue);
      setNotice("");
    } catch (err) {
      setNotice(err.message, "bad");
    }
    draw();
  }

  sheet.addEventListener("click", async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.amt) { input.value = t.dataset.amt; stake = Number(t.dataset.amt); draw(); return; }
    if (t.dataset.venue) return switchTo(original.quote.bet_key, t.dataset.venue);
    if (t.dataset.side) {
      if (t.dataset.side === side) return;
      side = t.dataset.side;
      for (const b of sheet.querySelectorAll("[data-side]")) b.setAttribute("aria-pressed", String(b.dataset.side === side));
      if (side === "this") { quote = original.quote; draw(); return; }
      return switchTo(opts.other.bet_key, null);       // best price for the other side at the user's books
    }
    if ("cancel" in t.dataset) return closeSheet();
    if ("place" in t.dataset) {
      const s = parseStake();
      place.disabled = true;
      place.textContent = "Placing…";
      try {
        const bet = await api.placeMockBet({
          bet_key: quote.bet_key, venue: quote.venue, stake: s, price_decimal: quote.price_decimal,
          pick_seq: side === "this" && opts.pickSeq != null ? opts.pickSeq : null, card_id: opts.cardId || null,
        });
        closeSheet();
        toast(`Mock bet placed: ${money(bet.stake)} on ${bet.bet}`, { label: "See it", run: () => { location.hash = "#/bets?tab=open"; } });
        window.dispatchEvent(new CustomEvent("mockbet:placed", { detail: { cardId: opts.cardId || null, betKey: bet.bet_key } }));
        if (opts.onPlaced) opts.onPlaced(bet);
      } catch (err) {
        place.textContent = "Place mock bet";
        if (err.status === 409 && err.data && err.data.quote) {
          const before = quote.price_american;
          quote = err.data.quote;
          if (side === "this") original.quote = quote;
          draw();
          setNotice(`The price changed from ${american(before)} to ${american(quote.price_american)}. Check it and confirm again.`);
        } else {
          draw();
          setNotice(err.message, "bad");
        }
      }
    }
  });
  input.addEventListener("input", draw);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !place.disabled) place.click(); });
  draw();
  input.focus({ preventScroll: true });
  input.select();
}

// A mock PrizePicks Power Play of 2 to 6 picks. The standard payout is fixed by the number of picks (3x for 2, up to
// 37.5x for 6), so there's no price to change: the server only checks that every pick is still at the same line, and
// says which one moved if not. With a goblin or demon in it (e.custom), the payout is the one the user typed.
// e: an entry card, Saved item or lineup ({legs, payout, hit_prob, ev_per_100, custom}). opts: { pickSeq, cardId, onPlaced }
export function openMockEntry(e, opts = {}) {
  const n = e.legs.length;
  const both = n === 2 ? "both hit" : `all ${n} hit`;
  const note = e.custom
    ? "If a pick ties or a player doesn't play, this lineup is refunded (the smaller payouts for goblins and demons aren't published)."
    : n === 2 ? "If a player doesn't play, the entry is refunded. A hit and a tie pay 1.5x."
    : "If a pick ties or a player doesn't play, the lineup is paid as a smaller one. Fewer than 2 picks left: refunded.";
  const sheet = openSheet(`
    <div class="label">Mock entry <button class="q" type="button" data-explain="mock" aria-label="What is a mock bet?">?</button></div>
    <h2>${n}-pick Power Play at PrizePicks</h2>
    <ul class="legs small">${e.legs.map((l) => `<li>${esc(l.pick)} <span class="muted">(${pct(l.fair_prob)})</span></li>`).join("")}</ul>
    <label class="amount"><span>$</span><input type="text" inputmode="decimal" autocomplete="off" aria-label="Amount" value="10"></label>
    <div class="chips" role="group" aria-label="Quick amounts">${[5, 10, 20, 50].map((a) => `<button class="chip" type="button" data-amt="${a}">$${a}</button>`).join("")}</div>
    <div style="margin-top:10px" data-f="rows"></div>
    <div data-f="notice"></div>
    <div class="actions">
      <button class="btn" type="button" data-cancel>Cancel</button>
      <button class="btn primary" type="button" data-place>Place mock entry</button>
    </div>
    <p class="tiny muted" style="text-align:center;margin:10px 0 0">Play money. Nothing is placed anywhere and no money moves.</p>`,
  { label: "Mock entry" });
  const $ = (sel) => sheet.querySelector(sel);
  const input = $("input");
  const notice = $("[data-f=notice]");
  const place = $("[data-place]");
  const parseStake = () => {
    const v = Number(String(input.value).replace(/[$,\s]/g, ""));
    return Number.isFinite(v) ? Math.floor(v * 100) / 100 : NaN;
  };
  const setNotice = (text, kind = "warn") => { notice.innerHTML = text ? `<div class="notice ${kind}" role="alert">${esc(text)}</div>` : ""; };
  function draw() {
    const s = parseStake();
    const ok = s >= 0.01 && s <= 100000;
    const exp = ok ? (s * e.ev_per_100) / 100 : null;
    $("[data-f=rows]").innerHTML = `
      <div class="row"><span>If ${both} (${e.payout}x${e.custom ? ", the payout you typed" : ""}), you make</span><b class="up">${ok ? money(s * (e.payout - 1), { sign: true }) : "n/a"}</b></div>
      <div class="row"><span>If ${n === 2 ? "either" : "any"} misses, you lose</span><b class="down">${ok ? money(-s) : "n/a"}</b></div>
      <div class="row"><span>Chance this loses</span><b>${pct(1 - e.hit_prob)}</b></div>
      <div class="row"><span>Expected result <button class="q" type="button" data-explain="ev" aria-label="What is expected result?">?</button></span>
        <b class="${exp == null ? "" : exp >= 0 ? "up" : "down"}">${exp == null ? "n/a" : money(exp, { sign: true })}</b></div>
      <p class="tiny muted" style="margin:6px 0 0">${note}</p>`;
    place.disabled = !ok;
    if (!ok && String(input.value).trim() !== "") setNotice("Enter an amount from $0.01 to $100,000.", "bad");
    else if (notice.querySelector(".bad") && ok) setNotice("");
    for (const c of sheet.querySelectorAll("[data-amt]")) c.setAttribute("aria-pressed", String(Number(c.dataset.amt) === s));
  }
  sheet.addEventListener("click", async (ev) => {
    const t = ev.target.closest("button");
    if (!t) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.amt) { input.value = t.dataset.amt; draw(); return; }
    if ("cancel" in t.dataset) return closeSheet();
    if ("place" in t.dataset) {
      place.disabled = true;
      place.textContent = "Placing…";
      try {
        const bet = await api.placeMockEntry({ leg_keys: e.legs.map((l) => l.bet_key), stake: parseStake(),
          payout: e.custom ? e.payout : null,
          pick_seq: opts.pickSeq != null ? opts.pickSeq : null, card_id: opts.cardId || null });
        closeSheet();
        toast(`Mock entry placed: ${money(bet.stake)} on a ${n}-pick`, { label: "See it", run: () => { location.hash = "#/bets?tab=open"; } });
        window.dispatchEvent(new CustomEvent("mockbet:placed", { detail: { cardId: opts.cardId || null, betKey: bet.bet_key } }));
        if (opts.onPlaced) opts.onPlaced(bet);
      } catch (err) {
        place.textContent = "Place mock entry";
        draw();
        setNotice(err.message, "bad");
      }
    }
  });
  input.addEventListener("input", draw);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !place.disabled) place.click(); });
  draw();
  input.focus({ preventScroll: true });
  input.select();
}
