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
  mockBets: () => call("GET", "/api/mock-bets"),
  scoreboard: () => call("GET", "/api/scoreboard"),
  cancelMockBet: (id) => call("POST", `/api/mock-bets/${encodeURIComponent(id)}/cancel`),
};
