// Small fetch helpers. Errors carry the server's plain-words message (and any extra JSON, like a new quote).
export class ApiError extends Error {
  constructor(message, status, data) { super(message); this.status = status; this.data = data; }
}

async function call(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(url, opts); }
  catch { throw new ApiError("Can't reach the server. Check your connection and try again.", 0, null); }
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new ApiError((data && data.error) || `Something went wrong (${res.status}).`, res.status, data);
  return data;
}

// Data prefetched in the background (app.js warms the other tabs once the first page is up). A page's first load
// takes it if it's under a minute old. Anything the user changes clears it, so nothing stale is ever shown.
const early = new Map();     // url → { at, promise }
const PREFETCH = ["/api/saved", "/api/mock-bets", "/api/scoreboard", "/api/pickem", "/api/ask"];

export function prefetch() {
  for (const url of PREFETCH) {
    if (early.has(url)) continue;
    const promise = call("GET", url);
    promise.catch(() => early.delete(url));
    early.set(url, { at: Date.now(), promise });
  }
}

function get(url) {
  const e = early.get(url);
  early.delete(url);
  if (e && Date.now() - e.at < 60000) return e.promise;
  return call("GET", url);
}

async function change(method, url, body) {
  early.clear();
  return call(method, url, body);
}

export const api = {
  feed: () => get("/api/feed"),
  status: () => call("GET", "/api/status"),
  settings: (values) => change("PUT", "/api/settings", values),
  swipe: (card, action) => change("POST", "/api/swipes", { card, action }),
  undo: (cardId) => change("DELETE", `/api/swipes/${encodeURIComponent(cardId)}`),
  saved: () => get("/api/saved"),
  quote: (betKey, venue) => call("GET", `/api/quote?bet_key=${encodeURIComponent(betKey)}` + (venue ? `&venue=${encodeURIComponent(venue)}` : "")),
  placeMockBet: (body) => change("POST", "/api/mock-bets", body),
  placeMockEntry: (body) => change("POST", "/api/mock-entries", body),
  mockBets: () => get("/api/mock-bets"),
  scoreboard: () => get("/api/scoreboard"),
  cancelMockBet: (id) => change("POST", `/api/mock-bets/${encodeURIComponent(id)}/cancel`),
  removeMockBets: (body) => change("POST", "/api/mock-bets/remove", body),
  removeSaved: (body) => change("POST", "/api/saved/remove", body),
  askInfo: () => get("/api/ask"),
  forecast: (eventId) => call("GET", `/api/forecasts/${encodeURIComponent(eventId)}`),
  resetFeed: () => change("POST", "/api/feed/reset"),
  cardInfo: (c) => call("GET", "/api/card-info?" + new URLSearchParams(Object.entries({
    event_id: c.event_id, market: c.market, side: c.side, point: c.point, player: c.player,
  }).filter(([, v]) => v != null && v !== "")).toString()),
  pickem: () => get("/api/pickem"),
  card: (id, betKey) => call("GET", `/api/card?id=${encodeURIComponent(id || "")}&bet_key=${encodeURIComponent(betKey || "")}`),
};

// Ask streams one JSON object per line as each step finishes.
export async function askStream(question, onEvent) {
  let res;
  try {
    res = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question }) });
  } catch { throw new ApiError("Can't reach the server. Check your connection and try again.", 0, null); }
  if (!res.ok || !res.body) {
    let data = null;
    try { data = await res.json(); } catch { /* empty body */ }
    throw new ApiError((data && typeof data.error === "string" && data.error) || `Something went wrong (${res.status}).`, res.status, data);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  const flush = (final) => {
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line) onEvent(JSON.parse(line));
    }
    if (final && buf.trim()) { onEvent(JSON.parse(buf)); buf = ""; }
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    flush(false);
  }
  buf += decoder.decode();
  flush(true);
}
