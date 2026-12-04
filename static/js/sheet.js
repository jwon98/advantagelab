// Bottom sheet (one at a time), toast, and the "?" explanations. Esc or a tap on the backdrop closes a sheet.
let current = null;

export function openSheet(html, { label = "Dialog", onClose } = {}) {
  closeSheet();
  const root = document.getElementById("sheet-root");
  const back = document.createElement("div");
  back.className = "sheet-backdrop";
  back.innerHTML = `<div class="sheet" role="dialog" aria-modal="true" aria-label="${label}"><div class="grab" aria-hidden="true"></div>${html}</div>`;
  const opener = document.activeElement;
  const sheet = back.firstElementChild;
  sheet.tabIndex = -1;
  back.addEventListener("click", (e) => { if (e.target === back) closeSheet(); });
  const onKey = (e) => { if (e.key === "Escape") closeSheet(); };
  document.addEventListener("keydown", onKey);
  root.appendChild(back);
  current = { back, onClose, opener, onKey };
  const first = sheet.querySelector("input, button:not(.q), [href]");
  (first || sheet).focus({ preventScroll: true });
  return sheet;
}

export function closeSheet() {
  if (!current) return;
  const { back, onClose, opener, onKey } = current;
  current = null;
  document.removeEventListener("keydown", onKey);
  back.remove();
  if (opener && opener.focus && document.contains(opener)) opener.focus({ preventScroll: true });
  if (onClose) onClose();
}

export const sheetOpen = () => current !== null;

let toastTimer = null;
export function toast(message, action) {
  const el = document.getElementById("toast");
  el.innerHTML = "";
  const span = document.createElement("span");
  span.textContent = message;
  el.appendChild(span);
  if (action) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = action.label;
    b.addEventListener("click", () => { el.hidden = true; action.run(); });
    el.appendChild(b);
  }
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, action ? 6000 : 3500);
}

const GLOSSARY = {
  ev: ["Expected value", "What a bet makes or loses on average, per $100, if the fair chance is right. +$4 per $100 means that over many bets like this you'd expect to make about $4 for every $100 bet. It's an average, not a promise. Any single bet still wins or loses."],
  fair: ["Fair chance", "Our estimate of the real chance. Each sportsbook builds a cut into its prices, so we remove each book's cut and average the books. Pinnacle and the offshore books count here too. Kalshi is never part of this average."],
  implied: ["Chance the price implies", "The chance you'd need for this price to break even. If it's higher than the fair chance, the bet loses money on average."],
  best: ["Best price card", "No agent found an edge on this game. This card shows the best price at your books, and what it's worth on average. That's usually a small loss: the books' cut. You can still mock-bet it to see how it would turn out."],
  edgecard: ["Edge found", "An agent found a price that pays more than the fair chance says it should. The pick was logged with a timestamp before the game started. It will be graded after the game whether or not anyone bets it."],
  mock: ["Mock bet", "A play-money bet. Nothing is placed anywhere and no money moves. We record the price you confirmed and grade it after the game, so you can see how it would have turned out."],
};

export function explain(key) {
  const [title, text] = GLOSSARY[key] || ["", ""];
  const sheet = openSheet(`<h2>${title}</h2><p class="prose">${text}</p><div class="actions"><button class="btn" type="button" data-close>Got it</button></div>`,
    { label: title });
  sheet.querySelector("[data-close]").addEventListener("click", closeSheet);
}
