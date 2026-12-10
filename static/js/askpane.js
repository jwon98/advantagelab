// Ask as a side pane on wide screens: open it next to whatever tab you're on, ask as you go, then snap it away to
// the right. The page beside it narrows instead of being covered, so the feed and its buttons keep working.
// Phones and narrow windows keep Ask as an ordinary tab (#/ask): there isn't room for both.
// Opened from the Ask tab, the handle on the right edge, or #/ask. Closed with its » button or Esc.
// Remembers open or closed between visits (localStorage).

export const WIDE = window.matchMedia("(min-width: 1100px)");
const KEY = "advantagelab.askPane";

let pane = null;
let body = null;
let handle = null;
let built = false;

function store(open) {
  try { localStorage.setItem(KEY, open ? "open" : "closed"); } catch { /* private mode */ }
}

function stored() {
  try { return localStorage.getItem(KEY) === "open"; } catch { return false; }
}

export const isOpen = () => document.body.classList.contains("ask-open");

function sync() {
  const open = isOpen();
  pane.setAttribute("aria-hidden", String(!open));
  pane.inert = !open;
  handle.hidden = open;
  handle.setAttribute("aria-expanded", String(open));
  const tab = document.querySelector('.tabbar a[data-tab="ask"]');
  if (tab) {
    if (WIDE.matches) tab.setAttribute("aria-expanded", String(open)); else tab.removeAttribute("aria-expanded");
    tab.classList.toggle("pane-on", WIDE.matches && open);
  }
}

async function buildOnce() {
  if (built) return;
  built = true;
  try {
    const mod = await import("./ask.js");
    await mod.render(body, { isCurrent: () => true, isActive: () => isOpen(), onShow() {}, onHide() {}, reload() {}, pane: true });
  } catch (err) {
    built = false;
    body.innerHTML = `<div class="page"><p class="muted">Ask couldn't load. ${String(err.message || err).replace(/[<>&]/g, "")}</p></div>`;
  }
}

export function openPane({ focus = true } = {}) {
  if (!pane || !WIDE.matches) return false;
  document.body.classList.add("ask-open");
  store(true);
  sync();
  buildOnce().then(() => {
    if (focus && isOpen()) body.querySelector("#ask-input-pane")?.focus({ preventScroll: true });
  });
  return true;
}

export function closePane() {
  if (!pane) return;
  const had = pane.contains(document.activeElement);
  document.body.classList.remove("ask-open");
  store(false);
  sync();
  if (had) handle.focus({ preventScroll: true });
}

export function togglePane() {
  if (isOpen()) closePane(); else openPane();
}

export function initPane() {
  pane = document.createElement("aside");
  pane.className = "ask-pane";
  pane.id = "ask-pane";
  pane.setAttribute("aria-label", "Ask");
  pane.innerHTML = `<div class="ask-pane-head">
      <h2>Ask</h2>
      <button class="icon-btn" type="button" data-close-pane aria-label="Close Ask" title="Close (Esc)">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 6l6 6-6 6M13 6l6 6-6 6"/></svg></button>
    </div>
    <div class="ask-pane-body"></div>`;
  body = pane.querySelector(".ask-pane-body");
  handle = document.createElement("button");
  handle.type = "button";
  handle.className = "ask-handle";
  handle.setAttribute("aria-controls", "ask-pane");
  handle.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg><span>Ask</span>`;
  handle.title = "Open Ask";
  document.body.append(pane, handle);

  pane.querySelector("[data-close-pane]").addEventListener("click", closePane);
  handle.addEventListener("click", () => openPane());
  pane.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !document.querySelector(".sheet-backdrop")) { e.stopPropagation(); closePane(); }
  });
  // The Ask tab toggles the pane on wide screens, and is an ordinary link on narrow ones.
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest('.tabbar a[data-tab="ask"]');
    if (!a || !WIDE.matches || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    togglePane();
  });
  WIDE.addEventListener("change", () => {
    if (WIDE.matches && stored()) openPane({ focus: false });
    sync();
  });
  if (WIDE.matches && stored()) openPane({ focus: false });
  sync();
}
