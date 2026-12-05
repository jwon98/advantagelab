// Formatting in plain words. Every number shown comes from the server; this only formats it.
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const american = (a) => (a > 0 ? `+${a}` : `${a}`);
export const pct = (p, digits = 0) => (p == null ? "n/a" : `${(p * 100).toFixed(digits)}%`);

export function money(v, { sign = false } = {}) {
  if (v == null || Number.isNaN(v)) return "n/a";
  const abs = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (v < 0) return `−$${abs}`;
  return `${sign && v > 0 ? "+" : ""}$${abs}`;
}

export const evClass = (ev) => (ev == null ? "" : ev > 0 ? "up" : ev < 0 ? "down" : "");

export function startTime(iso) {
  const d = new Date(iso);
  const now = new Date();
  const time = d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }).toLowerCase();
  const tomorrow = new Date(now); tomorrow.setDate(now.getDate() + 1);
  const yesterday = new Date(now); yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) {
    if (d <= now) return `Started ${time}`;
    return `${d.getHours() >= 17 ? "Tonight" : "Today"} ${time}`;
  }
  if (d.toDateString() === tomorrow.toDateString()) return `Tomorrow ${time}`;
  if (d.toDateString() === yesterday.toDateString()) return `Yesterday ${time}`;
  return `${d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" })} ${time}`;
}

export function countdown(iso) {
  const mins = Math.round((new Date(iso) - Date.now()) / 60000);
  if (mins <= 0) return "started";
  if (mins < 60) return `starts in ${mins} min`;
  const h = Math.floor(mins / 60), m = mins % 60;
  if (h < 24) return `starts in ${h} h ${m} min`;
  return `starts in ${Math.floor(h / 24)} d ${h % 24} h`;
}

export function ago(minutes) {
  if (minutes == null) return "";
  if (minutes < 1) return "just now";
  if (minutes < 90) return `${Math.round(minutes)} min ago`;
  const h = minutes / 60;
  return h < 36 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
}

export function contractLine(card) {
  const r = card.venue_ref;
  if (!r || card.venue !== "kalshi") return "";
  const fee = r.fee_per_100 != null ? `, fee of $${r.fee_per_100.toFixed(2)} per 100 contracts included` : "";
  let s = `On Kalshi: buy ${r.contract.toUpperCase()} on ${r.ticker} at ${Math.round(r.ask * 100)}¢${fee}.`;
  if (r.maker_price) s += ` A limit order at ${Math.round(r.maker_price * 100)}¢ pays a lower fee if it fills.`;
  return s;
}
