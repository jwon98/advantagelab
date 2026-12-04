// Scoreboard: the referee's grades. A first version that shows the collector's status until grading data is wired in.
import { esc } from "./format.js";

export async function render(view, { isCurrent }) {
  const s = await fetch("/api/status").then((r) => r.json()).catch(() => ({}));
  if (!isCurrent()) return;
  const games = Object.values(s.upcoming_games || {}).reduce((a, b) => a + b, 0);
  view.innerHTML = `<div class="page">
    <h1>Scoreboard</h1>
    <p class="lede">How the agents' picks did, graded by code after each game. This tab is being built.</p>
    <div class="stats">
      <div class="stat"><b>${s.last_run ? esc(new Date(s.last_run).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })) : "n/a"}</b><span>Last price check</span></div>
      <div class="stat"><b>${games}</b><span>Upcoming games tracked</span></div>
      <div class="stat"><b>${s.credits_left ?? "n/a"}</b><span>Odds API credits left</span></div>
    </div>
  </div>`;
}
