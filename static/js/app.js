// Hash router that keeps each tab alive. A tab is built once, then hidden and shown again as the user moves around,
// so it comes back exactly where they left it (scroll position, open sections, filters, the feed card on screen).
// Each page module exports render(view, ctx) and may return a cleanup function. ctx gives it:
//   actions        its own slot in the top bar
//   isCurrent()    false once the page has been thrown away (a reload), so late results are dropped
//   isActive()     true while the page is the one on screen (for global key handlers)
//   onShow(fn)     called each time the user comes back to the tab, to refresh its data quietly
//   onHide(fn)     called when the user leaves the tab
//   reload()       rebuild the page from scratch (after the user changes the feed's settings)
import { prefetch } from "./api.js";
import { closeAllSheets } from "./sheet.js";
import { FEED_VIEWS, lastFeedView, rememberFeedView } from "./feedswitch.js";
import { initPane, openPane, WIDE } from "./askpane.js";

const PAGES = {
  home: () => import("./home.js"),
  feed: () => import("./feed.js"),
  bets: () => import("./bets.js"),
  pickem: () => import("./pickem.js"),
  scoreboard: () => import("./scoreboard.js"),
  ask: () => import("./ask.js"),
  how: () => import("./how.js"),
};

const view = document.getElementById("view");
const actions = document.getElementById("topbar-actions");
const pages = new Map();      // name → { el, bar, cleanup, show[], hide[], scrollY, alive }
let active = null;

const LOADING = `<div class="page"><p class="muted">Loading…</p><p class="small muted" data-slow hidden>Still loading. The first visit after a quiet spell takes up to half a minute while the server starts.</p></div>`;

function setVisible(name, on) {
  const p = pages.get(name);
  if (!p) return;
  p.el.hidden = !on;
  p.bar.hidden = !on;
}

async function build(name) {
  const el = document.createElement("div");
  el.className = "tab-page";
  el.dataset.view = name;
  el.innerHTML = LOADING;
  const bar = document.createElement("div");
  bar.className = "tab-actions";
  view.appendChild(el);
  actions.appendChild(bar);
  const p = { el, bar, cleanup: null, show: [], hide: [], scrollY: 0, alive: true };
  pages.set(name, p);
  const slow = setTimeout(() => { const s = el.querySelector("[data-slow]"); if (s) s.hidden = false; }, 4000);
  const ctx = {
    actions: bar,
    isCurrent: () => p.alive,
    isActive: () => p.alive && active === name,
    onShow: (fn) => p.show.push(fn),
    onHide: (fn) => p.hide.push(fn),
    reload: () => rebuild(name),
  };
  try {
    const mod = await PAGES[name]();
    const done = await mod.render(el, ctx);
    if (!p.alive) { if (typeof done === "function") done(); return; }
    p.cleanup = typeof done === "function" ? done : null;
  } catch (err) {
    if (!p.alive) return;
    el.innerHTML = `<div class="empty"><h2>Something went wrong</h2><p>${String(err.message || err)
      .replace(/[<>&]/g, "")}</p><button class="btn" type="button" data-retry>Try again</button></div>`;
    el.querySelector("[data-retry]").addEventListener("click", () => rebuild(name));
    p.failed = true;
  } finally {
    clearTimeout(slow);
  }
}

function destroy(name) {
  const p = pages.get(name);
  if (!p) return;
  p.alive = false;
  if (p.cleanup) { try { p.cleanup(); } catch { /* ignore */ } }
  p.el.remove();
  p.bar.remove();
  pages.delete(name);
}

async function rebuild(name) {
  destroy(name);
  await build(name);
  setVisible(name, active === name);
}

async function route() {
  let name = (location.hash.replace(/^#\/?/, "").split("?")[0] || "home");
  if (name === "saved") {                    // Saved is a list inside My bets
    history.replaceState(null, "", "#/bets?tab=saved");
    name = "bets";
  }
  if (name === "ask" && WIDE.matches) {      // wide screens: Ask opens beside the page instead of replacing it
    openPane();
    name = active || "home";
    history.replaceState(null, "", `#/${name}`);
  }
  const page = PAGES[name] ? name : "home";
  closeAllSheets();
  if (active === page) return;
  const prev = active ? pages.get(active) : null;
  if (prev) {
    prev.scrollY = window.scrollY;
    for (const fn of prev.hide) { try { fn(); } catch { /* ignore */ } }
  }
  if (active) setVisible(active, false);
  const from = active;
  active = page;
  document.body.dataset.page = page;
  // PrizePicks is a view inside the Feed tab: the tab stays lit, and it goes back to whichever view was used last
  rememberFeedView(page);
  const tab = FEED_VIEWS.includes(page) ? "feed" : page;
  const feedTab = document.querySelector('.tabbar a[data-tab="feed"]');
  if (feedTab) feedTab.setAttribute("href", `#/${lastFeedView()}`);
  for (const a of document.querySelectorAll(".tabbar a")) {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  const p = pages.get(page);
  if (p && !p.failed) {
    setVisible(page, true);
    slide(p.el, from, page);
    window.scrollTo(0, p.scrollY);
    for (const fn of p.show) { try { fn(); } catch { /* ignore */ } }
    return;
  }
  if (p) destroy(page);                       // it failed last time: try again
  window.scrollTo(0, 0);
  const building = build(page);
  setVisible(page, true);
  slide(pages.get(page).el, from, page);
  await building;
  warmUp();
}

// Home sits above the feed: going to the feed slides up, coming back home slides down.
function slide(el, from, to) {
  const dir = from === "home" && to === "feed" ? "enter-up" : from === "feed" && to === "home" ? "enter-down" : "";
  el.classList.remove("enter-up", "enter-down");
  if (!dir || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  void el.offsetWidth;                       // restart the animation
  el.classList.add(dir);
  el.addEventListener("animationend", () => el.classList.remove(dir), { once: true });
}

// After the first page is up, load the other tabs' code and data in the background, so a first visit is instant.
// Skipped in data-saver mode, or with ?noprefetch in the address (the browser tests use it).
const SAVE_DATA = new URLSearchParams(location.search).has("noprefetch") || Boolean(navigator.connection && navigator.connection.saveData);
let warmed = false;
function warmUp() {
  if (warmed) return;
  warmed = true;
  const go = () => {
    for (const load of Object.values(PAGES)) load().catch(() => {});
    if (!SAVE_DATA) prefetch();
  };
  let started = false;
  const once = () => { if (!started) { started = true; go(); } };
  if ("requestIdleCallback" in window) requestIdleCallback(once, { timeout: 2500 });
  setTimeout(once, 2500);                    // a backstop where idle callbacks don't run
}

// Tapping the tab (or the Sportsbooks/PrizePicks switch) you're already on goes back to the top: the first card on
// the feed, the top of the page anywhere else. The link points at the current page, so no hashchange would fire.
document.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest(".tabbar a, .feed-switch a");
  if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
  const page = (a.getAttribute("href") || "").replace(/^#\//, "").split("?")[0];
  if (page !== active) return;
  e.preventDefault();
  window.scrollTo({ top: 0, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  window.dispatchEvent(new CustomEvent("page:top", { detail: { page } }));
});

window.addEventListener("hashchange", route);
initPane();
route();
