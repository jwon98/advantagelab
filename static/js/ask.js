// Ask: plain-English questions about the record, answered with a read-only SQL query that's shown in full.
// The server streams each step as it really happens (writing the query, running it, writing the answer,
// checking its numbers). Charts and tables are drawn from the query result only.
import { askStream, api } from "./api.js";
import { esc } from "./format.js";
import { explain } from "./sheet.js";

// What there is to ask about: one tile per table. A tap puts a starter question in the box, ready to edit or send.
const TOPICS = [
  { t: "picks", name: "Agent picks", unit: "picks", d: "Every pick in the ledger and how it did",
    q: "Which agent has the best average closing line value so far?" },
  { t: "baseline_bets", name: "Baselines", unit: "bets", d: "Simple strategies on the same games",
    q: "How did each baseline strategy do, by sport?" },
  { t: "forecasts", name: "Forecasts", unit: "games", d: "The Forecaster next to the market",
    q: "How often was the Forecaster's chance closer to the result than the market's?" },
  { t: "team_games", name: "Game results", unit: "games", d: "NFL and NBA scores this season",
    q: "Which NFL teams covered the spread most often at home this season?" },
  { t: "logic_checks", name: "Linked markets", unit: "checks", d: "Kalshi prices that disagree",
    q: "How many market pairs did the Logic agent check of each type, and did any pay after fees?" },
  { t: "pickem_entries", name: "PrizePicks entries", unit: "entries", d: "The agent's 2-pick entries",
    q: "How many PrizePicks entries has the agent made, and how did they do?" },
  { t: "my_mock_bets", name: "Your mock bets", unit: "bets", d: "Only yours, nobody else's", mine: true,
    q: "How are my mock bets doing so far?" },
  { t: "my_swipes", name: "Your swipes", unit: "swipes", d: "Your saves and passes", mine: true,
    q: "Did the cards I saved do better than the ones I passed?" },
];
const topicHtml = (x, counts) => `<button class="topic${x.mine ? " mine" : ""}" type="button" data-topic="${esc(x.t)}">
    <span class="topic-n num">${(counts[x.t] ?? 0).toLocaleString("en-US")} <small>${esc(x.unit)}</small></span>
    <span class="topic-name">${esc(x.name)}</span>
    <span class="topic-d">${esc(x.d)}</span></button>`;
const history = [];          // this visit's answers, newest first (kept while the app is open)
const redraws = new Set();   // every place Ask is drawn (the tab, the side pane): a run keeps going if you switch
let busy = false;
const redrawAll = () => { for (const fn of redraws) fn(); };

const fmt = (v) => (v == null ? "—" : typeof v === "number"
  ? v.toLocaleString("en-US", { maximumFractionDigits: 2 }) : String(v));
const label = (col) => col.replace(/_/g, " ");

function barChart(c) {
  const vals = c.points.map((p) => p.value);
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  const span = hi - lo || 1;
  const zero = ((0 - lo) / span) * 100;
  const rows = c.points.map((p) => {
    const left = ((Math.min(p.value, 0) - lo) / span) * 100;
    const width = (Math.abs(p.value) / span) * 100;
    const text = `${p.label}: ${fmt(p.value)} ${label(c.y)}`;
    return `<div class="ab-row" tabindex="0" role="img" aria-label="${esc(text)}" title="${esc(text)}">
      <span class="ab-label">${esc(p.label)}</span>
      <span class="ab-plot"><span class="ab-zero" style="left:${zero}%"></span><span class="ab-bar${p.value < 0 ? " neg" : ""}" style="left:${left}%;width:${Math.max(width, 0.6)}%"></span></span>
      <span class="ab-value num">${esc(fmt(p.value))}</span></div>`;
  }).join("");
  return `<div class="ab" aria-label="Bar chart of ${esc(label(c.y))} by ${esc(label(c.x))}">
    <div class="ab-head small muted"><span>${esc(label(c.x))}</span><span>${esc(label(c.y))}</span></div>${rows}</div>`;
}

function lineChart(c) {
  const W = 320, H = 180, L = 44, R = 12, T = 12, B = 30;
  const vals = c.points.map((p) => p.value);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (lo === hi) { lo -= 1; hi += 1; }
  const sx = (i) => L + (c.points.length === 1 ? 0 : (i / (c.points.length - 1)) * (W - L - R));
  const sy = (v) => H - B - ((v - lo) / (hi - lo)) * (H - B - T);
  const path = c.points.map((p, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)},${sy(p.value).toFixed(1)}`).join(" ");
  const zero = lo < 0 && hi > 0 ? `<line class="al-zero" x1="${L}" x2="${W - R}" y1="${sy(0)}" y2="${sy(0)}"/>` : "";
  const dots = c.points.map((p, i) => `<circle class="al-dot" cx="${sx(i)}" cy="${sy(p.value)}" r="4" tabindex="0"
    aria-label="${esc(`${p.label}: ${fmt(p.value)}`)}"><title>${esc(`${p.label}: ${fmt(p.value)}`)}</title></circle>`).join("");
  const first = c.points[0].label, last = c.points[c.points.length - 1].label;
  return `<svg class="al" viewBox="0 0 ${W} ${H}" role="img" aria-label="Line chart of ${esc(label(c.y))} over ${esc(label(c.x))}">
    <line class="al-axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>${zero}
    <text x="${L - 6}" y="${sy(hi) + 4}" text-anchor="end">${esc(fmt(hi))}</text>
    <text x="${L - 6}" y="${sy(lo) + 4}" text-anchor="end">${esc(fmt(lo))}</text>
    <text x="${L}" y="${H - 10}">${esc(first)}</text><text x="${W - R}" y="${H - 10}" text-anchor="end">${esc(last)}</text>
    <path class="al-line" d="${path}"/>${dots}</svg>`;
}

function tableHtml(r) {
  if (!r.rows.length) return `<p class="small muted">The query returned no rows.</p>`;
  return `<div class="table-scroll"><table class="num ask-table"><thead><tr>${r.columns.map((c) => `<th scope="col">${esc(label(c))}</th>`).join("")}</tr></thead>
    <tbody>${r.rows.map((row) => `<tr>${row.map((v) => `<td>${esc(fmt(v))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
    ${r.truncated ? `<p class="tiny muted">Showing the first ${r.rows.length} rows.</p>` : ""}`;
}

// --- one question's panel, updated as events arrive ------------------------------------------------------

function stepText(s) {
  if (s.step === "sql") return `${s.attempt > 1 ? "Fixing the query" : "Writing the query"} <span class="pill">reasoning: ${esc(s.thinking)}</span>`;
  return esc(s.text);
}

function panelHtml(run) {
  const steps = run.steps.map((s, i) => {
    const done = i < run.steps.length - 1 || run.finished;
    return `<li class="${done ? "done" : "now"}"><span class="mark" aria-hidden="true">${done ? "✓" : ""}</span><span>${s.html}</span></li>`;
  }).join("");
  const a = run.answer;
  let answer = "";
  if (a && a.text) {
    answer = a.kind && a.kind !== "sql"
      ? `<div class="notice">${esc(a.text)}</div>`
      : `<p class="ask-answer">${esc(a.text)}</p>${a.checked ? `<p class="tiny ok">✓ Every number above was checked against the query result.</p>` : ""}`;
  } else if (a && a.dropped) {
    answer = `<div class="notice warn small">The written answer was left out because ${esc(a.dropped)}. The result below is exact.</div>`;
  }
  if (run.error) answer += `<div class="notice warn">${esc(run.error)}</div>`;
  const r = run.result;
  const body = r ? `
    ${run.title ? `<h3 class="ask-title">${esc(run.title)}</h3>` : ""}
    ${r.chart ? (r.chart.type === "line" ? lineChart(r.chart) : barChart(r.chart)) : ""}
    <details class="table-view" ${r.chart ? "" : "open"}><summary>${r.chart ? "Show as a table" : "Result table"}</summary>${tableHtml(r)}</details>
    <details class="table-view"><summary>How we got this</summary>
      <p class="small muted">The model wrote this query. Code checked it's a single read-only SELECT, then ran it on a database that holds the shared tables and only your own bets.</p>
      <pre class="sql">${esc(run.sql)}</pre>
      ${run.refused.map((f) => `<p class="small">A first query was refused (${esc(f.reason)}), so the model tried again with more reasoning:</p><pre class="sql muted">${esc(f.sql)}</pre>`).join("")}
      <p class="tiny muted">${r.rows.length} row${r.rows.length === 1 ? "" : "s"} in ${r.ms} ms.${run.done ? ` Answered in ${run.done.seconds} s, ${(run.done.tokens.input || 0).toLocaleString("en-US")} tokens in, ${(run.done.tokens.output || 0).toLocaleString("en-US")} out.${run.done.cached ? " Answered from a cache of the same question on the same data." : ""}${run.done.trace_id ? ` Trace <span class="num">${esc(run.done.trace_id.slice(0, 12))}</span> in Cloud Trace.` : ""}` : ""}</p>
    </details>` : "";
  return `<article class="ask-run" aria-busy="${!run.finished}">
    <h2 class="ask-q">${esc(run.question)}</h2>
    <ol class="ask-steps small" aria-label="Steps">${steps}</ol>
    <div aria-live="polite">${answer}</div>${body}</article>`;
}

function onEvent(run, e) {
  if (e.type === "step") run.steps.push({ html: stepText(e) });
  else if (e.type === "tables") run.steps[run.steps.length - 1].html = `Loaded the ledger, baselines and your bets`;
  else if (e.type === "refused") { run.refused.push(e); run.steps.push({ html: `Query refused: ${esc(e.reason)}` }); }
  else if (e.type === "sql") { run.sql = e.sql; run.title = e.title; run.steps.push({ html: "Checked: one read-only query" }); }
  else if (e.type === "result") { run.result = e; run.steps.push({ html: `Ran it: ${e.rows.length} row${e.rows.length === 1 ? "" : "s"}` }); }
  else if (e.type === "answer") run.answer = e;
  else if (e.type === "error") run.error = e.message;
  else if (e.type === "done") run.done = e;
}

export async function render(view, { isCurrent, pane = false }) {
  const info = await api.askInfo();
  if (!isCurrent()) return;
  const id = pane ? "ask-input-pane" : "ask-input";
  view.innerHTML = `<div class="page ask${pane ? " in-pane" : ""}">
    ${pane ? "" : "<h1>Ask</h1>"}
    <p class="lede">${pane ? "Ask about the agents' record, game results, who played, or your own bets, while you browse." : "Questions about the agents' record, the baselines, game results, who played, or your own bets."} Each answer comes from a database query you can read <button class="q" type="button" data-explain="ask" aria-label="How does Ask work?">?</button>.</p>
    <form class="ask-form" autocomplete="off">
      <label class="sr" for="${id}">Your question</label>
      <input id="${id}" name="q" type="text" maxlength="300" placeholder="${pane ? "Ask a question" : "Which agent has the best average closing line value?"}" required>
      <button class="btn primary" type="submit">Ask</button>
    </form>
    <div class="chips ask-examples" aria-label="Example questions">${info.examples.map((q) => `<button class="chip" type="button" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>
    <div class="ask-runs"></div>
    <h2 class="sb-h">What you can ask about</h2>
    <p class="small muted topics-lede">Tap one for a starter question.</p>
    <div class="topics">${TOPICS.map((x) => topicHtml(x, info.counts)).join("")}</div>
    <p class="tiny muted">Read-only. Nobody else's bets or swipes are ever loaded. Answers describe the past and never predict a game.</p>
  </div>`;

  const runs = view.querySelector(".ask-runs");
  const form = view.querySelector("form");
  const input = view.querySelector(`#${id}`);
  const button = form.querySelector("button[type=submit]");
  const drawAll = () => { runs.innerHTML = history.map(panelHtml).join(""); button.disabled = busy; };
  redraws.add(drawAll);
  drawAll();

  const ask = async (question) => {
    question = question.trim();
    if (!question || busy) return;
    busy = true;
    const run = { question, steps: [], refused: [], sql: "", title: "", result: null, answer: null, error: null, done: null, finished: false };
    history.unshift(run);
    if (history.length > 6) history.pop();
    redrawAll();
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    view.querySelector(".ask-run")?.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
    try {
      await askStream(question, (e) => { onEvent(run, e); redrawAll(); });
    } catch (err) {
      run.error = err.message || "Something went wrong. Try again.";
    }
    run.finished = true;
    busy = false;
    redrawAll();
  };

  form.addEventListener("submit", (e) => { e.preventDefault(); ask(input.value); });
  view.addEventListener("click", (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.q) { input.value = t.dataset.q; ask(t.dataset.q); }
    else if (t.dataset.topic) {
      input.value = TOPICS.find((x) => x.t === t.dataset.topic)?.q || "";
      input.focus();
      input.scrollIntoView({ block: "center", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
    else if (t.dataset.explain) explain(t.dataset.explain);
  });
  return () => { redraws.delete(drawAll); };
}
