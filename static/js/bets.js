// My bets: everything the user kept, in three lists. Saved: cards swiped right, with live status (tap an upcoming one
// for the full details). Open: mock bets waiting for their games. Settled: graded mock bets, with the record. Each list
// can be cleared. A cleared save still counts as a save on the Scoreboard. A cleared mock bet leaves the record too,
// so the record always matches the list. Open bets whose games haven't started are cancelled. A card with a mock bet
// leaves Saved and shows under Open.
import { api } from "./api.js";
import { american, countdown, esc, evClass, money, pct, startTime } from "./format.js";
import { openCardDetails } from "./feed.js";
import { openMockBet, openMockEntry } from "./mockbet.js";
import { closeSheet, explain, openSheet, toast } from "./sheet.js";

const LISTS = ["saved", "open", "settled"];
const LIST_NAMES = { saved: "Saved", open: "Open", settled: "Settled" };
const RESULT = { win: "Won", loss: "Lost", push: "Push", void: "Void" };
const ENTRY_RESULT = { win: "Won", loss: "Lost", partial: "Paid less", void: "Refunded" };
const entryPill = (b) => (b.result === "partial" && b.multiple ? `Paid ${Number(b.multiple).toFixed(2).replace(/\.?0+$/, "")}x` : ENTRY_RESULT[b.result] || esc(b.result));
const picks = (b) => (b.legs && b.legs.length) || b.picks || 2;
const xBtn = (b) => `<button class="item-x" type="button" data-remove-bet="${esc(b.id)}" aria-label="Remove ${esc(b.bet)} from this list">×</button>`;
const xSave = (c) => `<button class="item-x" type="button" data-remove-save="${esc(c.id)}" aria-label="Remove ${esc(c.bet)} from Saved">×</button>`;
const LEG_RESULT = { win: "hit", loss: "miss", tie: "tie", dnp: "didn't play" };
const q = (key, label) => `<button class="q" type="button" data-explain="${key}" aria-label="${esc(label)}">?</button>`;
const started = (iso) => new Date(iso) <= new Date();

// --- Saved ---------------------------------------------------------------------------------------------------

function savedEntryHtml(it, i) {
  const c = it.card;
  if (it.state === "upcoming") {
    const now = it.now;
    return `<div class="item has-x">${xSave(c)}
      <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill">${esc(countdown(c.commence_time))}</span></div>
      <div class="sub">PrizePicks ${(c.legs || []).length || 2}-pick, pays ${c.payout || 3}x if ${(c.legs || []).length > 2 ? "all" : "both"} hit · first game ${esc(startTime(c.commence_time))}</div>
      <div class="sub">${now ? `Worth now: <span class="${evClass(now.ev_per_100)}">${money(now.ev_per_100, { sign: true })} per $100</span>, both hit ${pct(now.hit_prob)}`
        : `<span class="down">${esc(it.note || "Not available at the same lines now.")}</span>`}</div>
      ${now ? `<div class="acts"><button class="btn primary small" type="button" data-mock="${i}">Mock entry</button></div>` : ""}</div>`;
  }
  if (it.state === "final") {
    const legs = (it.leg_results || []).map((l) => `${esc(l.pick)}: ${l.value == null ? "" : `${l.value}, `}${LEG_RESULT[l.result] || esc(l.result)}`).join(". ");
    return `<div class="item has-x">${xSave(c)}
      <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill ${it.result === "partial" ? "win" : it.result}">${entryPill(it)}</span></div>
      <div class="sub">${legs}. Settled by Kalshi's player stats.</div>
      <div class="sub">A $100 entry would have ${it.profit_per_100 > 0 ? "made" : it.profit_per_100 < 0 ? "lost" : "returned"}
        <b class="${evClass(it.profit_per_100)}">${money(Math.abs(it.profit_per_100))}</b>.</div></div>`;
  }
  return `<div class="item has-x">${xSave(c)}
    <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill">Started</span></div>
    <div class="sub">PrizePicks 2-pick · first game ${esc(startTime(c.commence_time))}. ${esc(it.note)}</div></div>`;
}

function savedHtml(it, i) {
  const c = it.card;
  if (c.market === "pickem") return savedEntryHtml(it, i);
  const venue = c.venue_name || c.venue;
  const game = `${esc(c.away_team)} at ${esc(c.home_team)}`;
  if (it.state === "upcoming") {
    const now = it.now;
    const nowLine = now
      ? `Best at your books now: <b>${esc(now.venue_name)} ${american(now.price_american)}</b>, <span class="${evClass(now.ev_per_100)}">${now.ev_per_100 == null ? "" : money(now.ev_per_100, { sign: true }) + " per $100"}</span>`
      : "Not offered at your books right now.";
    return `<div class="item tap has-x" role="button" tabindex="0" data-open="${i}" aria-label="${esc(c.bet)}: open the details">${xSave(c)}
      <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill">${esc(countdown(c.commence_time))}</span></div>
      <div class="sub">${game} · ${esc(startTime(c.commence_time))}</div>
      <div class="sub">Saved at ${esc(venue)} ${american(c.price_american)}${it.note ? `. <span class="down">${esc(it.note)}</span>` : ""}</div>
      <div class="sub">${nowLine}</div>
      <div class="acts"><button class="btn small" type="button" data-open="${i}">Details</button>${now ? `<button class="btn primary small" type="button" data-mock="${i}">Mock bet</button>` : ""}</div></div>`;
  }
  if (it.state === "final") {
    return `<div class="item has-x">${xSave(c)}
      <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill ${it.result}">${RESULT[it.result] || esc(it.result)}</span></div>
      <div class="sub">${it.home_score != null ? `${esc(c.away_team)} ${it.away_score} at ${esc(c.home_team)} ${it.home_score} · final` : `${game} · settled by Kalshi`}</div>
      <div class="sub">At the saved price (${esc(venue)} ${american(c.price_american)}), $100 would have
        ${it.profit_per_100 > 0 ? "made" : it.profit_per_100 < 0 ? "lost" : "returned"}
        <b class="${evClass(it.profit_per_100)}">${money(Math.abs(it.profit_per_100))}</b>.</div></div>`;
  }
  return `<div class="item has-x">${xSave(c)}
    <div class="top"><div class="title">${esc(c.bet)}</div><span class="pill">Started</span></div>
    <div class="sub">${game} · ${esc(startTime(c.commence_time))}</div>
    <div class="sub">Saved at ${esc(venue)} ${american(c.price_american)}. ${esc(it.note)}</div></div>`;
}

// --- Open and Settled mock bets --------------------------------------------------------------------------------

function openHtml(b) {
  const going = started(b.commence_time);
  const pill = `<span class="pill">${going ? "Started" : esc(countdown(b.commence_time))}</span>`;
  if (b.kind === "entry") {
    const n = picks(b);
    return `<div class="item has-x">${xBtn(b)}
      <div class="top"><div class="title">${esc(b.bet)}</div>${pill}</div>
      <div class="sub">PrizePicks ${n}-pick${b.custom_payout ? `, ${b.payout}x (your payout)` : `, ${b.payout || 3}x`} · first game ${esc(startTime(b.commence_time))}</div>
      <div class="sub"><b>${money(b.stake)}</b> entry. Pays <b class="up">${money(b.to_win, { sign: true })}</b> if ${n === 2 ? "both" : `all ${n}`} hit.
        Chance it loses ${pct(b.prob_lose)}. Expected result <span class="${evClass(b.expected_profit)}">${money(b.expected_profit, { sign: true })}</span>.</div></div>`;
  }
  return `<div class="item has-x">${xBtn(b)}
    <div class="top"><div class="title">${esc(b.bet)}</div>${pill}</div>
    <div class="sub">${esc(b.away_team)} at ${esc(b.home_team)} · ${esc(startTime(b.commence_time))}</div>
    <div class="sub"><b>${money(b.stake)}</b> at ${esc(b.venue_name || b.venue)} ${american(b.price_american)}. Wins <b class="up">${money(b.to_win, { sign: true })}</b>.
      Chance it loses ${pct(b.prob_lose)}. Expected result <span class="${evClass(b.expected_profit)}">${b.expected_profit == null ? "n/a" : money(b.expected_profit, { sign: true })}</span>.</div></div>`;
}

function settledHtml(b) {
  if (b.kind === "entry") {
    const legs = (b.leg_results || []).map((l) => `${esc(l.pick)}: ${l.value == null ? "" : `${l.value}, `}${LEG_RESULT[l.result] || esc(l.result)}`).join(". ");
    return `<div class="item">
      <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill ${b.result === "partial" ? "win" : b.result}">${entryPill(b)}</span></div>
      <div class="sub">${legs ? `${legs}. ` : ""}Settled by Kalshi's player stats.</div>
      <div class="sub">${money(b.stake)} entry: <b class="${evClass(b.profit)}">${money(b.profit, { sign: true })}</b>${b.note ? `. ${esc(b.note)}` : ""}</div></div>`;
  }
  const score = b.home_score != null ? ` · final ${esc(b.away_team)} ${b.away_score}, ${esc(b.home_team)} ${b.home_score}`
    : String(b.market || "").startsWith("player_") ? " · settled by Kalshi" : "";
  return `<div class="item">
    <div class="top"><div class="title">${esc(b.bet)}</div><span class="pill ${b.result}">${RESULT[b.result] || esc(b.result)}</span></div>
    <div class="sub">${esc(b.away_team)} at ${esc(b.home_team)}${score}</div>
    <div class="sub">${money(b.stake)} at ${american(b.price_american)}: <b class="${evClass(b.profit)}">${money(b.profit, { sign: true })}</b>${b.result === "void" ? `. ${esc(b.note || "No final score was found, so the bet was voided.")}` : ""}</div></div>`;
}

function recordHtml(s) {
  const record = `${s.wins}–${s.losses}${s.pushes ? `–${s.pushes}` : ""}`;
  return `<div class="stats">
      <div class="stat"><b>${s.settled ? record : "0–0"}</b><span>Won–lost${s.pushes ? `–push ${q("push", "What is a push?")}` : ""}</span></div>
      <div class="stat"><b class="${evClass(s.profit)}">${money(s.profit, { sign: true })}</b><span>Profit on ${money(s.staked)} settled</span></div>
      <div class="stat"><b>${s.roi == null ? "n/a" : pct(s.roi, 1)}</b><span>Return on settled <span class="nw">bets ${q("roi", "What is return?")}</span></span></div>
      <div class="stat"><b class="${evClass(s.expected_profit)}">${money(s.expected_profit, { sign: true })}</b><span>Expected <span class="nw">profit ${q("expprofit", "What is expected profit?")}</span></span></div>
    </div>
    <p class="small muted">Over a few bets, luck swamps expected profit. Over hundreds, results drift toward it.</p>`;
}

// --- the page --------------------------------------------------------------------------------------------------

const EMPTY = {
  saved: `<div class="empty"><h2>Nothing saved yet</h2><p>Swipe right on a card in the feed, or tap Save.</p><a class="btn" href="#/feed">Open the feed</a></div>`,
  open: `<div class="empty"><h2>No open mock bets</h2><p>Tap Mock bet on any card to see how a bet would turn out, without real money.</p><a class="btn" href="#/feed">Open the feed</a></div>`,
  settled: `<div class="empty"><h2>Nothing settled yet</h2><p>Mock bets show here with their result after the final score.</p></div>`,
};

const CLEAR = {
  saved: (n) => [`Clear all ${n} saved card${n === 1 ? "" : "s"}?`, "They leave this list and stay out of the feed until you bring back passed cards. They still count as saves on the Scoreboard."],
  open: (n) => [`Clear all ${n} open bet${n === 1 ? "" : "s"}?`, "Bets whose games haven't started are cancelled. Bets already under way leave this list and won't count in your record."],
  settled: (n) => [`Clear all ${n} settled bet${n === 1 ? "" : "s"}?`, "They leave this list and your record, here and on the Scoreboard. Your record starts again from zero. The agents' ledger isn't affected."],
};

function pickList() {
  const m = location.hash.match(/[?&]tab=(\w+)/);
  if (m && LISTS.includes(m[1])) return m[1];
  const last = sessionStorage.getItem("bets-tab");
  return LISTS.includes(last) ? last : "saved";
}

export async function render(view, { isCurrent, onShow }) {
  let [saved, mine] = await Promise.all([api.saved(), api.mockBets()]);
  if (!isCurrent()) return;
  let list = pickList();

  const draw = () => {
    const items = saved.items.slice().sort((a, b) => (a.saved_at < b.saved_at ? 1 : -1));
    const bets = mine.bets.slice().sort((a, b) => (a.placed_at < b.placed_at ? 1 : -1));
    const open = bets.filter((b) => b.status === "open");
    const settled = bets.filter((b) => b.status === "settled");
    const counts = { saved: items.length, open: open.length, settled: settled.length };
    const s = mine.summary;
    let body;
    if (list === "saved") {
      const upcoming = items.filter((it) => it.state === "upcoming");
      const rest = items.filter((it) => it.state !== "upcoming");
      body = `<p class="small muted">Cards you swiped right on. Tap an upcoming one for the full details. Tap × to remove one. Prices update after each scheduled price check. Results show after the final score, at the price you saved.</p>
        ${items.length ? "" : EMPTY.saved}
        ${upcoming.length ? `<p class="section-title">Upcoming</p>${upcoming.map((it) => savedHtml(it, items.indexOf(it))).join("")}` : ""}
        ${rest.length ? `<p class="section-title">Started and finished</p>${rest.map((it) => savedHtml(it, items.indexOf(it))).join("")}` : ""}`;
    } else if (list === "open") {
      body = `<p class="small muted">Mock bets ${q("mock", "What is a mock bet?")} waiting for their games${open.length ? `: ${money(s.open_stake)} at stake` : ""}. Each one is graded after the final score. Tap × to remove one: it won't count in your record. Removing a bet whose game hasn't started cancels it.</p>
        ${open.length ? open.map(openHtml).join("") : EMPTY.open}`;
    } else {
      body = `${settled.length ? recordHtml(s) : ""}
        <p class="small muted">Graded after the final score, at the price you confirmed, by the same referee code as the agents' picks.${settled.length ? " The record above counts the bets listed here." : ""}</p>
        ${settled.length ? settled.map(settledHtml).join("") : EMPTY.settled}`;
    }
    view.innerHTML = `<div class="page bets">
      <h1>My bets</h1>
      <p class="lede">Your saved cards and mock bets, kept for your account.</p>
      <div class="seg three" role="tablist" aria-label="My bets lists">${LISTS.map((k) => `<button type="button" role="tab" data-list="${k}" aria-selected="${k === list}" aria-pressed="${k === list}">${LIST_NAMES[k]} <span class="count">${counts[k]}</span></button>`).join("")}</div>
      <div class="list-head">${counts[list] ? `<button class="btn small" type="button" data-clear>Clear all</button>` : ""}</div>
      <div role="tabpanel" aria-label="${LIST_NAMES[list]}">${body}</div>
    </div>`;
  };
  draw();

  const reload = async (which) => {
    if (which !== "bets") saved = await api.saved();
    if (which !== "saved") mine = await api.mockBets();
    if (!isCurrent()) return;
    const y = window.scrollY;
    draw();
    if (!view.hidden) window.scrollTo(0, y);
  };
  // coming back to the tab: show the list asked for (a "See it" link), and fetch the latest quietly
  onShow(() => {
    const want = pickList();
    if (want !== list) { list = want; draw(); }
    reload("all").catch(() => {});
  });

  function confirmClear() {
    const n = list === "saved" ? saved.items.length : mine.bets.filter((b) => b.status === list).length;
    const [title, text] = CLEAR[list](n);
    const sheet = openSheet(`<h2>${esc(title)}</h2><p class="prose">${esc(text)}</p>
      <div class="actions"><button class="btn" type="button" data-close>Keep them</button><button class="btn primary" type="button" data-go>Clear all</button></div>`,
    { label: title });
    sheet.addEventListener("click", async (e) => {
      const t = e.target.closest("button");
      if (!t) return;
      if ("close" in t.dataset) return closeSheet();
      if (!("go" in t.dataset)) return;
      t.disabled = true;
      try {
        if (list === "saved") {
          const r = await api.removeSaved({ all: true });
          toast(`Cleared ${r.removed} saved card${r.removed === 1 ? "" : "s"}`);
          closeSheet();
          await reload("saved");
        } else {
          const r = await api.removeMockBets({ status: list });
          toast(r.cancelled ? `Cleared ${r.removed}, cancelled ${r.cancelled} before the start` : `Cleared ${r.removed}`);
          closeSheet();
          await reload("bets");
        }
      } catch (err) {
        t.disabled = false;
        toast(err.message);
      }
    });
  }

  // The "x" on one bet. A settled bet, or one under way, only leaves the list (it still counts). An open bet whose
  // game hasn't started is cancelled too, so that one asks first.
  async function removeOne(id) {
    const b = mine.bets.find((x) => x.id === id);
    if (!b) return;
    const go = async () => {
      try {
        const r = await api.removeMockBets({ ids: [id] });
        toast(r.cancelled ? "Mock bet cancelled and removed" : "Removed");
        await reload("bets");
      } catch (err) { toast(err.message); }
    };
    if (b.status !== "open" || started(b.commence_time)) return go();
    const sheet = openSheet(`<h2>Cancel this mock bet?</h2><p class="prose">${esc(b.bet)}. Its game hasn't started, so removing it cancels it.</p>
      <div class="actions"><button class="btn" type="button" data-close>Keep it</button><button class="btn primary" type="button" data-go>Cancel and remove</button></div>`,
    { label: "Cancel this mock bet?" });
    sheet.addEventListener("click", async (e) => {
      const t = e.target.closest("button");
      if (!t) return;
      if ("close" in t.dataset) return closeSheet();
      if ("go" in t.dataset) { t.disabled = true; closeSheet(); await go(); }
    });
  }

  const sortedSaved = () => saved.items.slice().sort((a, b) => (a.saved_at < b.saved_at ? 1 : -1));
  const onClick = async (e) => {
    const t = e.target.closest("button");
    if (!t || t.dataset.open) return;
    if (t.dataset.explain) return explain(t.dataset.explain);
    if (t.dataset.list) {
      list = t.dataset.list;
      sessionStorage.setItem("bets-tab", list);
      history.replaceState(null, "", `#/bets?tab=${list}`);
      draw();
      view.querySelector(`[data-list="${list}"]`).focus({ preventScroll: true });
      return;
    }
    if ("clear" in t.dataset) return confirmClear();
    if (t.dataset.removeBet) return removeOne(t.dataset.removeBet);
    if (t.dataset.removeSave) {
      try {
        await api.removeSaved({ card_ids: [t.dataset.removeSave] });
        toast("Removed from Saved");
        await reload("saved");
      } catch (err) { toast(err.message); }
      return;
    }
    if (t.dataset.mock) {
      const it = sortedSaved()[Number(t.dataset.mock)];
      if (it.card.market === "pickem") openMockEntry(it.now, { pickSeq: it.card.pick_seq, cardId: it.card.id });
      else openMockBet(it.now, { pickSeq: it.card.pick_seq, cardId: it.card.id });
    }
  };
  // an upcoming saved card (or its Details button) opens the back of the card as a popup
  const openFrom = (el) => {
    const it = sortedSaved()[Number(el.dataset.open)];
    if (it) openCardDetails(it.card);
  };
  const onTap = (e) => {
    if (e.target.closest("button:not([data-open]), a")) return;
    const el = e.target.closest("[data-open]");
    if (el) openFrom(el);
  };
  const onKeyOpen = (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches(".item[data-open]")) {
      e.preventDefault();
      openFrom(e.target);
    }
  };
  view.addEventListener("click", onClick);
  view.addEventListener("click", onTap);
  view.addEventListener("keydown", onKeyOpen);
  // a mock bet (from Saved or the feed) moves to Open, and its card leaves Saved
  const onPlaced = () => reload("all");
  window.addEventListener("mockbet:placed", onPlaced);
  return () => {
    view.removeEventListener("click", onClick); view.removeEventListener("click", onTap); view.removeEventListener("keydown", onKeyOpen);
    window.removeEventListener("mockbet:placed", onPlaced);
  };
}
