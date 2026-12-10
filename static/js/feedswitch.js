// The switch at the top of the Feed tab: sportsbook cards (#/feed) or the PrizePicks board (#/pickem). Both are
// views of one tab, so the tab bar keeps "Feed" lit on either, and the Feed tab goes back to the view used last.
const KEY = "advantagelab.feedView";

export const FEED_VIEWS = ["feed", "pickem"];

export function lastFeedView() {
  try { return localStorage.getItem(KEY) === "pickem" ? "pickem" : "feed"; } catch { return "feed"; }
}

export function rememberFeedView(page) {
  if (!FEED_VIEWS.includes(page)) return;
  try { localStorage.setItem(KEY, page); } catch { /* private mode: the Feed tab just opens the cards */ }
}

// Put the switch into a page's slot in the top bar (CSS centers it in the bar).
export function feedSwitch(actions, current) {
  const nav = document.createElement("nav");
  nav.className = "feed-switch";
  nav.setAttribute("aria-label", "Feed view");
  nav.innerHTML = [["feed", "Sportsbooks"], ["pickem", "PrizePicks"]].map(([page, label]) =>
    `<a href="#/${page}"${page === current ? ' aria-current="page"' : ""}>${label}</a>`).join("");
  actions.prepend(nav);
}
