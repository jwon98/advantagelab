// Home: the name, big, and one line on what this is. Reached from the wordmark in the top bar, or by pulling down on
// the first card of the feed. Scrolling or swiping up (or the arrow) goes to the feed.
import { api } from "./api.js";
import { ago, esc } from "./format.js";

const HELP = `<a href="https://www.ncpgambling.org/help-treatment/national-problem-gambling-helpline/" target="_blank" rel="noopener">1-800-MY-RESET</a>`;

export async function render(view, { isActive, onShow }) {
  view.innerHTML = `<section class="home" aria-labelledby="home-title">
    <p class="home-kicker">Sports betting, measured</p>
    <h1 class="home-title" id="home-title"><span>Advantage</span> <span class="lab">Lab</span></h1>
    <p class="home-motto">Your home for betting edges that are proven.</p>
    <p class="home-sub">A team of agents checks ten sportsbooks, Kalshi and PrizePicks for prices that are out of line with the rest of the market. Every pick is locked in before the game and graded after.</p>
    <div class="home-cta">
      <a class="btn primary large" href="#/feed">Open the feed</a>
      <a class="btn glass large" href="#/scoreboard">See the scoreboard</a>
    </div>
    <p class="home-live" data-live></p>
    <p class="home-foot">Paper bets only. 21+. Gambling problem? Call ${HELP}.</p>
    <button class="home-down" type="button" data-down aria-label="Go to the feed">Swipe up for the feed
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></button>
  </section>`;

  const live = view.querySelector("[data-live]");
  async function loadLive() {
    try {
      const s = await api.status();
      const games = Object.values(s.upcoming_games || {}).reduce((a, b) => a + b, 0);
      const mins = s.last_run ? (Date.now() - new Date(s.last_run)) / 60000 : null;
      live.innerHTML = [
        mins != null ? `<span>Prices checked <b>${esc(ago(mins))}</b></span>` : "",
        `<span><b>${games}</b> ${games === 1 ? "game" : "games"} coming up</span>`,
      ].join("");
    } catch { live.textContent = ""; }
  }
  loadLive();
  onShow(loadLive);

  const toFeed = () => { if (isActive()) location.hash = "#/feed"; };
  view.querySelector("[data-down]").addEventListener("click", toFeed);

  // Scroll or swipe up to go to the feed (home is one screen, so any downward scroll means "next").
  let wheel = 0, wheelAt = 0;
  // Only once the page can't scroll any further (a short screen may need a little scroll to show everything).
  const atBottom = () => window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
  const onWheel = (e) => {
    if (!isActive() || e.deltaY <= 0 || !atBottom()) return;
    const now = performance.now();
    if (now - wheelAt > 400) wheel = 0;
    wheelAt = now;
    wheel += e.deltaY;
    if (wheel > 60) { wheel = 0; toFeed(); }
  };
  let startY = null;
  const onTouchStart = (e) => { startY = isActive() && e.touches.length === 1 ? e.touches[0].clientY : null; };
  const onTouchEnd = (e) => {
    if (startY == null) return;
    const dy = startY - e.changedTouches[0].clientY;
    startY = null;
    if (dy > 60 && atBottom() && !e.target.closest("a, button")) toFeed();
  };
  const onKey = (e) => {
    if (!isActive() || e.target.closest("input, textarea")) return;
    if (e.key === "ArrowDown" || e.key === "PageDown" || e.key === " ") { e.preventDefault(); toFeed(); }
  };
  window.addEventListener("wheel", onWheel, { passive: true });
  view.addEventListener("touchstart", onTouchStart, { passive: true });
  view.addEventListener("touchend", onTouchEnd, { passive: true });
  window.addEventListener("keydown", onKey);
  return () => {
    window.removeEventListener("wheel", onWheel);
    window.removeEventListener("keydown", onKey);
  };
}
