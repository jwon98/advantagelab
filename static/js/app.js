// Hash router. Each page module exports render(view) and may return a cleanup function.
import { closeSheet } from "./sheet.js";

const PAGES = {
  feed: () => import("./feed.js"),
  bets: () => import("./bets.js"),
  pickem: () => import("./pickem.js"),
  scoreboard: () => import("./scoreboard.js"),
  ask: () => import("./ask.js"),
  how: () => import("./how.js"),
};

const view = document.getElementById("view");
const actions = document.getElementById("topbar-actions");
let cleanup = null;
let token = 0;

async function route() {
  let name = (location.hash.replace(/^#\/?/, "").split("?")[0] || "feed");
  if (name === "saved") {                    // Saved is now a list inside My bets
    history.replaceState(null, "", "#/bets?tab=saved");
    name = "bets";
  }
  const page = PAGES[name] ? name : "feed";
  const mine = ++token;
  closeSheet();
  if (cleanup) { try { cleanup(); } catch { /* ignore */ } cleanup = null; }
  actions.innerHTML = "";
  document.body.dataset.page = page;
  for (const a of document.querySelectorAll(".tabbar a")) {
    if (a.dataset.tab === page) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  view.innerHTML = `<div class="page"><p class="muted">Loading…</p><p class="small muted" data-slow hidden>Still loading. The first visit after a quiet spell takes up to half a minute while the server starts.</p></div>`;
  const slow = setTimeout(() => { const el = view.querySelector("[data-slow]"); if (el) el.hidden = false; }, 4000);
  try {
    const mod = await PAGES[page]();
    if (mine !== token) return;
    const done = await mod.render(view, { actions, isCurrent: () => mine === token });
    if (mine !== token) { if (typeof done === "function") done(); return; }
    cleanup = typeof done === "function" ? done : null;
  } catch (err) {
    if (mine !== token) return;
    view.innerHTML = `<div class="empty"><h2>Something went wrong</h2><p>${String(err.message || err)
      .replace(/[<>&]/g, "")}</p><button class="btn" type="button" id="retry">Try again</button></div>`;
    view.querySelector("#retry").addEventListener("click", route);
  } finally {
    clearTimeout(slow);
  }
}

window.addEventListener("hashchange", route);
route();
