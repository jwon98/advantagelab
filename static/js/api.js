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

export const api = {
  feed: () => call("GET", "/api/feed"),
  settings: (values) => call("PUT", "/api/settings", values),
  swipe: (card, action) => call("POST", "/api/swipes", { card, action }),
  undo: (cardId) => call("DELETE", `/api/swipes/${encodeURIComponent(cardId)}`),
  saved: () => call("GET", "/api/saved"),
  quote: (betKey, venue) => call("GET", `/api/quote?bet_key=${encodeURIComponent(betKey)}` + (venue ? `&venue=${encodeURIComponent(venue)}` : "")),
  placeMockBet: (body) => call("POST", "/api/mock-bets", body),
  placeMockEntry: (body) => call("POST", "/api/mock-entries", body),
  mockBets: () => call("GET", "/api/mock-bets"),
  scoreboard: () => call("GET", "/api/scoreboard"),
  cancelMockBet: (id) => call("POST", `/api/mock-bets/${encodeURIComponent(id)}/cancel`),
  removeMockBets: (body) => call("POST", "/api/mock-bets/remove", body),
  removeSaved: (body) => call("POST", "/api/saved/remove", body),
  askInfo: () => call("GET", "/api/ask"),
  forecast: (eventId) => call("GET", `/api/forecasts/${encodeURIComponent(eventId)}`),
  resetFeed: () => call("POST", "/api/feed/reset"),
  cardInfo: (c) => call("GET", "/api/card-info?" + new URLSearchParams(Object.entries({
    event_id: c.event_id, market: c.market, side: c.side, point: c.point, player: c.player,
  }).filter(([, v]) => v != null && v !== "")).toString()),
  pickem: () => call("GET", "/api/pickem"),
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
