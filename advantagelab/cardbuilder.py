"""The card builder: the words on a card, written by a small team of agents and checked by code.

For each bet the feed shows (agent picks, and the "Best price" side of every upcoming game and bet type):
1. Fact sheet (code). Every number the writers may use, each fact with an id: the price, the fair chance,
   expected value, prices at each book, line movement, the agent pick, and verified stat trends.
2. Trend agent (LLM, Text2SQL). Once per game, it writes read-only SQL over team_games plus a sentence
   whose numbers are {placeholders}. Code runs each query, fills the placeholders from the result, checks
   the sample size, then re-runs the query on a fresh cursor and compares. A trend that fails any check is
   dropped. The sentence can't contain a number the query didn't return.
3. Advocate (LLM) makes the case for the bet. Skeptic (LLM) makes the case against it and critiques the
   Advocate's points. Editor (LLM) writes the final summary, pros and cons. Every point cites fact ids, and
   code checks that each number in it appears in the facts it cites (generator/critic, then guardrails).
   Points that fail are dropped and logged with the reason. If the Editor's output fails, the card falls
   back to the checked Advocate and Skeptic points.
Cards are built ahead of time by the collector job, within a time budget, and stored in Firestore keyed
by bet. A card is rebuilt only when its facts change (new prices, new results).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo

from advantagelab import config, llm, oddsmath, tracing
from advantagelab.kalshi_venue import NBA as NBA_TEAMS, NFL as NFL_TEAMS
from advantagelab.timeutil import iso, parse

log = logging.getLogger("advantagelab.cardbuilder")
ET = ZoneInfo("America/New_York")
CARD_VERSION = 4                    # 2: trends must state the threshold they compare against (evals/judge_trends.py)
#                                     4: the Editor keeps points to 14 words and the summary to 20
                                    # 3: only this bet type's trends, rates on trend facts, trend direction checked
CARD_MIN_LEAD_MINUTES = 15          # no rewrites for games about to start
TEAM_NAMES = sorted(set(NBA_TEAMS.values()) | set(NFL_TEAMS.values()), key=len, reverse=True)
NUMBER = re.compile(r"(?<![\w.])[-+−]?\$?\d+(?:,\d{3})*(?:\.\d+)?%?")
BANNED = re.compile(r"\b(locks?|guarantee\w*|sure thing|can'?t lose|cannot lose|free money|easy money|no[- ]brainer|"
                    r"bet the house|max bet|hammer|must bet|slam dunk)\b", re.I)
PREDICTS = re.compile(r"\b(will|should|expect\w*|predict\w*|bound to|due to)\b", re.I)
MAX_POINT_CHARS = 200
MARKET_WORDS = {"h2h": "moneyline (who wins)", "spreads": "point spread", "totals": "total points (over/under)"}


# --- numbers and checks --------------------------------------------------------------------------------------

def strip_team_names(text: str) -> str:
    for name in TEAM_NAMES:                      # "San Francisco 49ers" must not count as the number 49
        text = text.replace(name, " ")
    return re.sub(r"\b(?:49|76)ers\b", " ", text)   # nor the short "49ers" / "76ers"


def numbers_in(text: str) -> list[tuple[float, int]]:
    """(value, decimals) for every number in the text, team names ignored. "$7.96" → (7.96, 2)."""
    out = []
    for m in NUMBER.finditer(strip_team_names(text or "")):
        raw = m.group(0).replace("−", "-").replace("$", "").replace(",", "").rstrip("%")
        try:
            out.append((float(raw), len(raw.split(".")[1]) if "." in raw else 0))
        except ValueError:
            continue
    return out


def number_supported(value: float, decimals: int, pool: list[float]) -> bool:
    """True if a fact holds this number, allowing for rounding to the precision written."""
    tol = 0.5 * 10 ** -decimals + 1e-9
    return any(abs(abs(value) - abs(p)) <= tol for p in pool)


def check_point(point: dict, facts: dict[str, dict]) -> str | None:
    """None if the point is fine, else why it was dropped."""
    text = (point.get("text") or "").strip()
    cited = [f for f in point.get("facts") or [] if f in facts]
    if not text:
        return "empty"
    if len(text) > MAX_POINT_CHARS:
        return "too long"
    if not cited:
        return "cites no fact from the sheet"
    m = BANNED.search(text)
    if m:
        return f"banned wording: '{m.group(0)}'"
    pool = [v for f in cited for v in facts[f]["values"]]
    for value, decimals in numbers_in(text):
        if not number_supported(value, decimals, pool):
            return f"the number {value:g} isn't in the cited facts ({', '.join(cited)})"
    return None


def check_summary(text: str, facts: dict[str, dict]) -> str | None:
    if not text or len(text) > 240:
        return "missing or too long"
    m = BANNED.search(text)
    if m:
        return f"banned wording: '{m.group(0)}'"
    pool = [v for f in facts.values() for v in f["values"]]
    for value, decimals in numbers_in(text):
        if not number_supported(value, decimals, pool):
            return f"the number {value:g} isn't in the facts"
    return None


# --- the fact sheet ---------------------------------------------------------------------------------------

def _money(v: float) -> str:
    return f"{'+' if v >= 0 else '-'}${abs(v):.2f}"


def _american(a) -> str:
    a = int(round(a))
    return f"+{a}" if a > 0 else str(a)


def _et(ts: str) -> str:
    """"Sun Dec 6, 1:00 PM ET" (no leading zeros, on any OS)."""
    text = parse(ts).astimezone(ET).strftime("%a %b %d, %I:%M %p ET")
    return re.sub(r"(?<= )0(?=[0-9])", "", text)


def fact(fid: str, text: str, *extra: float) -> dict:
    return {"id": fid, "text": text, "values": [v for v, _ in numbers_in(text)] + [float(x) for x in extra]}


def fact_sheet(card: dict, book, now: datetime) -> list[dict]:
    """The numbers the writers may use. Built only from recorded prices and the ledger."""
    facts = [fact("F1", f"The bet: {card['bet']} ({card['away_team']} at {card['home_team']}, "
                        f"{MARKET_WORDS.get(card['market'], card['market'])}), starting {_et(card['commence_time'])}")]
    venue = card["venue_name"] + (" (fee included)" if card["venue"] == "kalshi" else "")
    facts.append(fact("F2", f"Best price at the US books we track: {venue} {_american(card['price_american'])}"))
    if card.get("fair_prob") is not None and card.get("fair_source") == "forecaster":
        mk = card.get("market_fair_prob")
        books = f" The sportsbooks' fair chance is {100 * mk:.1f}%." if mk is not None else ""
        facts.append(fact("F3", f"The Forecaster's own chance (a language model's estimate from team stats and injury "
                                f"news, made without the odds, not proven): {100 * card['fair_prob']:.1f}%.{books}",
                          100 * card["fair_prob"], *([100 * mk] if mk is not None else [])))
    elif card.get("fair_prob") is not None:
        how = ("from a model of the sportsbooks' main line, since no sportsbook offers this line"
               if card.get("fair_source") == "model" else "each sportsbook's cut removed, then averaged across books")
        facts.append(fact("F3", f"Fair chance ({how}): {100 * card['fair_prob']:.1f}%", 100 * card["fair_prob"]))
    if card.get("fair_prob") is not None:
        whose = "the Forecaster's chance" if card.get("fair_source") == "forecaster" else "the fair chance"
        facts.append(fact("F4", f"Chance this loses, using {whose}: {100 * card['prob_lose']:.1f}%",
                          100 * card["prob_lose"]))
    facts.append(fact("F5", f"Break-even chance at the best price: {100 * card['implied_prob']:.1f}%",
                      100 * card["implied_prob"]))
    if card.get("ev_per_100") is not None:
        facts.append(fact("F6", f"Expected value at the best price: {_money(card['ev_per_100'])} per $100 bet",
                          card["ev_per_100"]))
    books = card.get("books") or []
    if len(books) > 1:
        facts.append(fact("F7", "Prices at the US books we track: "
                          + ", ".join(f"{b['venue_name']} {_american(b['price_american'])}" for b in books[:7])))
    sharp = book.quote(card["bet_key"], "pinnacle", now) if book is not None else None
    if sharp:
        facts.append(fact("F8", f"Pinnacle, a sharp offshore book used only for the fair chance, offers "
                                f"{_american(sharp['price_american'])}"))
    hist = [h for h in card.get("history") or [] if h.get("best_american") is not None]
    if len(hist) >= 2 and hist[0]["best_american"] != hist[-1]["best_american"]:
        facts.append(fact("F9", f"Best price at the US books moved from {_american(hist[0]['best_american'])} "
                                f"({_et(hist[0]['at'])}) to {_american(hist[-1]['best_american'])} ({_et(hist[-1]['at'])})"))
    elif len(hist) >= 2:
        facts.append(fact("F9", f"Best price at the US books has held at {_american(hist[-1]['best_american'])} "
                                f"across {len(hist)} price checks", len(hist)))
    other = card.get("other_side")
    if other and book is not None:
        q = book.best(other["bet_key"], [b["venue"] for b in books] or None, now)
        if q:
            facts.append(fact("F10", f"The other side, {q['bet']}, is {_american(q['price_american'])} at best "
                                     f"({q['venue_name']})"))
    p = card.get("pick")
    if p:
        facts.append(fact("F11", f"An agent (the {card.get('tag', 'price').lower()} agent) logged this bet in the "
                                 f"ledger at {_et(p['logged_at'])}: {p['venue_name']} {_american(p['price_american'])}, "
                                 f"an estimated edge of {_money(p['ev_per_100'])} per $100 at the time", p["ev_per_100"]))
    if card.get("edge_gone"):
        facts.append(fact("F12", card.get("edge_note") or "The edge is gone at the current prices"))
    return facts


def facts_hash(facts: list[dict]) -> str:
    return hashlib.sha1(json.dumps([f["text"] for f in facts], sort_keys=True).encode()).hexdigest()[:16]


# --- Trend agent (Text2SQL) --------------------------------------------------------------------------------------

TREND_SCHEMA = {
    "type": "object",
    "properties": {"candidates": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "market": {"type": "string", "enum": ["h2h", "spreads", "totals", "any"]},
            "team": {"type": "string", "description": "the team the trend is about, or 'both'"},
            "sql": {"type": "string"},
            "sentence": {"type": "string"},
        },
        "required": ["market", "team", "sql", "sentence"]}}},
    "required": ["candidates"],
}

TREND_SYSTEM = """You find notable stat trends for a sports betting research card, using read-only SQL (DuckDB).

Rules:
- Write 3 to 5 candidates. Each is one SQL query plus one sentence.
- The query must return exactly one row, with a column named n (the number of games in the sample).
  For a rate (wins, covers, overs), also return hits (how many of the n games). Name every column you use.
- The sentence must not contain any digits. Every number in it must be a {column} placeholder that the
  query returns, e.g. "The Chiefs have covered the spread in {hits} of their {n} home games this season."
- Only the two teams in this game. Say what the sample is (this season, last season, since a year, at home).
- Prefer trends that relate to the bet types on offer: winning, covering the spread, and game totals.
- Describe the past only. No predictions: don't use will, should, expect, likely or due.
- Plain words, sentence case, at most 25 words, no semicolons.
- Use sport and season filters. A trend needs at least {min_n} games.
- If the query compares points or margin with a number (for example today's total or spread), also return
  that number as a column named line and say it with {line}: "Games have gone under {line} total points in
  {hits} of the Grizzlies' {n} games this season." Never write "the line", "the projected line", "this
  number" or "the spread margin" in its place: past games had their own lines, so name the number."""


def _trend_prompt(event: dict, cards: list[dict], season: int) -> str:
    offers = "\n".join(f"- {MARKET_WORDS.get(c['market'], c['market'])}: {c['bet']}" for c in cards)
    return (f"Game: {event['away_team']} at {event['home_team']} ({event['league']}), "
            f"sport = '{event['sport']}', current season = {season}, game day {event['game_day']}.\n"
            f"Bets on offer for this game:\n{offers}\n\n{_schema_doc(event['sport'])}\n\n"
            "Return JSON with your candidates.")


def _schema_doc(sport: str) -> str:
    from advantagelab.stats import SCHEMA_DOC

    note = ("\nNBA rows have no lines: team_line, ats, total_line and ou are NULL. Use wins, margins, "
            "points and rest instead." if sport == "basketball_nba" else "")
    return SCHEMA_DOC + note


PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fill(template: str, row: dict) -> str:
    def one(m):
        v = row[m.group(1)]
        if isinstance(v, float):
            return f"{v:g}" if v.is_integer() else f"{v:.1f}"
        return str(v)
    return PLACEHOLDER.sub(one, template)


THRESHOLD = re.compile(r"\b(total_points|margin|points_for|points_against)\s*(?:>=|<=|<>|!=|>|<|=)\s*(-?\d+(?:\.\d+)?)", re.I)


def thresholds(sql: str) -> list[float]:
    """Numbers a query compares points or margins against ("total_points < 224.5" → 224.5)."""
    return [float(m.group(2)) for m in THRESHOLD.finditer(sql or "")]


def verify_trend(cand: dict, db, min_n: int) -> tuple[dict | None, str | None]:
    """(verified trend, None) or (None, why it was dropped)."""
    from advantagelab.stats import SQLRefused

    template = (cand.get("sentence") or "").strip()
    if not template or len(template) > 220:
        return None, "missing or too long sentence"
    if re.search(r"\d", strip_team_names(PLACEHOLDER.sub("", template))):
        return None, "the sentence has a number that isn't a placeholder"
    if PREDICTS.search(template) or BANNED.search(template):
        return None, "the sentence predicts or uses banned wording"
    try:
        first = db.query(cand.get("sql", ""))
    except SQLRefused as exc:
        return None, f"SQL refused: {exc}"
    if len(first["rows"]) != 1:
        return None, f"the query returned {len(first['rows'])} rows, not 1"
    row = dict(zip(first["columns"], first["rows"][0]))
    names = PLACEHOLDER.findall(template)
    missing = [p for p in names if p not in row]
    if missing:
        return None, f"placeholders the query doesn't return: {missing}"
    if any(row[p] is None for p in names):
        return None, "a placeholder value is empty"
    n = row.get("n")
    if not isinstance(n, (int, float)) or n < min_n:
        return None, f"sample too small (n = {n}, need {min_n})"
    hits = row.get("hits")
    if hits is not None and not (0 <= hits <= n):
        return None, "hits is outside 0..n"
    second = db.query(cand["sql"])                       # re-run on a fresh cursor: same answer?
    if second["rows"] != first["rows"] or second["columns"] != first["columns"]:
        return None, "re-running the query gave a different result"
    sentence = fill(template, row)
    said = [v for v, _d in numbers_in(sentence)]
    for value in thresholds(cand["sql"]):
        if not any(abs(abs(value) - abs(v)) < 0.05 for v in said):
            return None, f"the sentence doesn't state the threshold {value:g} the query compares against"
    score = abs(hits / n - 0.5) * math.sqrt(n) if hits is not None and n else 0.5
    return {"market": cand.get("market", "any"), "team": cand.get("team", ""), "sql": cand["sql"].strip(),
            "template": template, "sentence": sentence, "columns": first["columns"], "row": first["rows"][0],
            "n": n, "hits": hits, "score": round(score, 4), "rerun_matched": True}, None


def build_trends(event: dict, cards: list[dict], db, season: int, gen=None) -> dict:
    gen = gen or llm.generate_json
    system = TREND_SYSTEM.replace("{min_n}", str(config.MIN_TREND_SAMPLE))
    with tracing.span("agent.trend", reasoning_level="medium"):
        data, usage = gen(_trend_prompt(event, cards, season), TREND_SCHEMA, system, "medium")
    verified, dropped = [], []
    for cand in (data.get("candidates") or [])[:6]:
        t, why = verify_trend(cand, db, config.MIN_TREND_SAMPLE)
        if t:
            verified.append(t)
        else:
            dropped.append({"sql": cand.get("sql"), "sentence": cand.get("sentence"), "why": why})
    verified.sort(key=lambda t: -t["score"])
    return {"verified": verified, "dropped": dropped, "usage": usage}


def trends_for_card(trends: list[dict], market: str) -> list[dict]:
    """This bet type's trends first (most notable first), then general ones. Never another bet type's: a totals
    trend on a spread card reads as if it were about the spread."""
    return [t for t in trends if t["market"] == market] + [t for t in trends if t["market"] == "any"]


UNDER_OVER = re.compile(r"\b(under|over)\b", re.I)


def trend_favors(trend: dict, market: str) -> str | None:
    """Which side of a game total a totals trend favors, worked out by code: "went under in 7 of 21 games" (33%)
    favors the Over. None when it can't be told (not a totals trend, no rate, an even split, or the sentence
    names both or neither of under and over)."""
    if market != "totals" or trend.get("market") != "totals" or not trend.get("n") or trend.get("hits") is None:
        return None
    words = {w.lower() for w in UNDER_OVER.findall(trend["sentence"])}
    if len(words) != 1:
        return None
    rate = trend["hits"] / trend["n"]
    if rate == 0.5:
        return None
    word = words.pop()
    return word.capitalize() if rate > 0.5 else ("Over" if word == "under" else "Under")


def trend_fact(fid: str, trend: dict, card: dict) -> dict:
    """A trend as a fact, with its rate spelled out so the agents can see which way it points."""
    text = trend["sentence"]
    if trend.get("hits") is not None and trend.get("n"):
        text += f" That is {round(100 * trend['hits'] / trend['n'])}% of the games."
    f = fact(fid, text)
    favors = trend_favors(trend, card["market"])
    if favors:
        f["favors"] = favors
    return f


# --- Advocate, Skeptic, Editor ---------------------------------------------------------------------------------

POINTS_SCHEMA = {
    "type": "object",
    "properties": {"points": {"type": "array", "items": {
        "type": "object",
        "properties": {"text": {"type": "string"}, "facts": {"type": "array", "items": {"type": "string"}}},
        "required": ["text", "facts"]}}},
    "required": ["points"],
}
SKEPTIC_SCHEMA = {
    "type": "object",
    "properties": {
        "points": POINTS_SCHEMA["properties"]["points"],
        "critiques": {"type": "array", "items": {"type": "object", "properties": {
            "advocate_point": {"type": "integer"}, "why_weak": {"type": "string"}},
            "required": ["advocate_point", "why_weak"]}},
    },
    "required": ["points", "critiques"],
}
EDITOR_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"},
                   "pros": POINTS_SCHEMA["properties"]["points"], "cons": POINTS_SCHEMA["properties"]["points"]},
    "required": ["summary", "pros", "cons"],
}
STYLE = """Rules for every sentence:
- Use only the facts listed. Every number you write must appear in a fact you cite, exactly as written there.
  Don't compute new numbers (no differences, sums or percent changes).
- Cite the fact ids each point relies on, e.g. ["F3", "T1"].
- Plain words, sentence case, short sentences, at most 30 words a point. No semicolons. Avoid jargon.
- Trends describe the past. They are context, not a prediction.
- Check which way a trend points before using it. Each trend fact gives its rate. "Went under in 7 of 21
  games (33%)" means the games mostly went over, so it supports an Over bet and counts against an Under bet.
- Never say lock, guaranteed, sure thing, can't lose or free money. Don't tell the reader to bet."""

ADVOCATE_SYSTEM = f"""You are the Advocate on a sports betting research team. Make the strongest honest case FOR
the bet described, in 2 or 3 points, using only the fact sheet. Every point must support this exact bet (its
side and line). A fact that favors the other side is not a pro, so leave it out.
{STYLE}"""
SKEPTIC_SYSTEM = f"""You are the Skeptic on a sports betting research team. Make the strongest honest case AGAINST
the bet, in 2 or 3 points, using only the fact sheet. Remember the books' cut, small samples, and that trends
describe the past. A trend that favors the other side is a fair con. Then critique the Advocate's points:
which are weak, and why (by their number, from 1).
{STYLE}"""
EDITOR_SYSTEM = f"""You are the Editor. Write the final words for a bet card from the Advocate's pros and the
Skeptic's cons. Return a one-sentence summary that is balanced and doesn't tell the reader to bet, then the
2 or 3 strongest pros and the 2 or 3 strongest cons. You may tighten the wording, but keep each point's
meaning and its fact ids. Drop a pro the Skeptic showed is weak, and any pro that favors the other side.
The reader skims, so be brief: the summary is at most 20 words, and each point is one short sentence of at
most 14 words with one idea. Lead with the reason, not the bet. Don't repeat a number another point already
gives, and don't restate the bet or its price.
{STYLE}"""


def _sheet(facts: list[dict]) -> str:
    return "\n".join(f"{f['id']}: {f['text']}" for f in facts)


def _points(points: list[dict]) -> str:
    return "\n".join(f"{i}. {p['text']} {json.dumps(p['facts'])}" for i, p in enumerate(points, 1)) or "(none)"


def wrong_way(point: dict, facts: dict[str, dict], side: str | None, role: str) -> str | None:
    """A pro must not rest on a trend that favors the other side, and a con must not rest on one that favors
    this bet. Checked by code where the direction is known (game totals, see trend_favors)."""
    if not side:
        return None
    for fid in point.get("facts") or []:
        favors = (facts.get(fid) or {}).get("favors")
        if favors and role == "pro" and favors != side:
            return f"{fid} is a trend that favors the {favors}, not this bet"
        if favors and role == "con" and favors == side:
            return f"{fid} is a trend that favors this bet, so it isn't a con"
    return None


def _check_all(points: list, facts: dict, agent: str, dropped: list, side: str | None = None,
               role: str | None = None) -> list[dict]:
    ok = []
    for p in points or []:
        why = check_point(p, facts) or (wrong_way(p, facts, side, role) if role else None)
        if why:
            dropped.append({"agent": agent, "text": p.get("text"), "why": why})
        else:
            ok.append({"text": p["text"].strip(), "facts": [f for f in p["facts"] if f in facts]})
    return ok


def debate(card: dict, facts: list[dict], gen=None) -> dict:
    """Advocate → Skeptic → Editor, each checked by code. Returns the card's words plus a trace."""
    gen = gen or llm.generate_json
    by_id = {f["id"]: f for f in facts}
    sheet = _sheet(facts)
    head = f"Bet: {card['bet']} at {card['venue_name']} {_american(card['price_american'])}\n\nFact sheet:\n{sheet}"
    dropped, usage = [], {}
    side = card.get("side") if card.get("market") == "totals" else None

    with tracing.span("agent.advocate", role="generator") as s:
        adv, usage["advocate"] = gen(f"{head}\n\nWrite the case for this bet.", POINTS_SCHEMA, ADVOCATE_SYSTEM, "low")
        pros = _check_all(adv.get("points"), by_id, "advocate", dropped, side, "pro")
        tracing.set(s, points_kept=len(pros))

    with tracing.span("agent.skeptic", role="critic") as s:
        skp, usage["skeptic"] = gen(f"{head}\n\nThe Advocate's points:\n{_points(pros)}\n\nWrite the case against "
                                    "this bet, then critique the Advocate's points.", SKEPTIC_SCHEMA, SKEPTIC_SYSTEM, "low")
        cons = _check_all(skp.get("points"), by_id, "skeptic", dropped, side, "con")
        critiques = [c for c in skp.get("critiques") or [] if isinstance(c.get("advocate_point"), int)]
        tracing.set(s, points_kept=len(cons), critiques=len(critiques))

    summary, editor_ok = None, False
    try:
        with tracing.span("agent.editor", role="editor"):
            ed, usage["editor"] = gen(
                f"{head}\n\nPros from the Advocate:\n{_points(pros)}\n\nCons from the Skeptic:\n{_points(cons)}\n\n"
                "The Skeptic's critiques of the pros:\n"
                + ("\n".join(f"- pro {c['advocate_point']}: {c['why_weak']}" for c in critiques) or "(none)"),
                EDITOR_SCHEMA, EDITOR_SYSTEM, "low")
        e_pros = _check_all(ed.get("pros"), by_id, "editor", dropped, side, "pro")[:3]
        e_cons = _check_all(ed.get("cons"), by_id, "editor", dropped, side, "con")[:3]
        why = check_summary((ed.get("summary") or "").strip(), by_id)
        if why:
            dropped.append({"agent": "editor", "text": ed.get("summary"), "why": f"summary: {why}"})
        if e_pros and e_cons:
            pros, cons, editor_ok = e_pros, e_cons, True
            summary = None if why else ed["summary"].strip()
    except llm.LLMError as exc:
        dropped.append({"agent": "editor", "text": None, "why": f"failed: {exc}"})
    return {"summary": summary, "pros": pros[:3], "cons": cons[:3], "editor_used": editor_ok,
            "critiques": critiques, "dropped": dropped, "usage": usage}


# --- storage ---------------------------------------------------------------------------------------------------

def card_doc_id(bet_key: str) -> str:
    return hashlib.sha1(bet_key.encode()).hexdigest()[:24]


class MemoryStore:
    def __init__(self):
        self.cards: dict[str, dict] = {}
        self.trends: dict[str, dict] = {}
        self.lock = threading.Lock()

    def get_card(self, bet_key):
        return self.cards.get(card_doc_id(bet_key))

    def put_card(self, doc):
        with self.lock:
            self.cards[card_doc_id(doc["bet_key"])] = doc

    def get_trends(self, event_id):
        return self.trends.get(event_id)

    def put_trends(self, event_id, doc):
        with self.lock:
            self.trends[event_id] = doc

    def upcoming_cards(self, now):
        return [d for d in self.cards.values() if parse(d["commence_time"]) > now]


class FirestoreStore:
    def __init__(self, client=None):
        self.db = client or config.firestore_client()
        self.cards = self.db.collection("advantagelab_cards")
        self.trends = self.db.collection("advantagelab_trends")

    def get_card(self, bet_key):
        snap = self.cards.document(card_doc_id(bet_key)).get()
        return snap.to_dict() if snap.exists else None

    def put_card(self, doc):
        self.cards.document(card_doc_id(doc["bet_key"])).set(doc)

    def get_trends(self, event_id):
        snap = self.trends.document(event_id).get()
        return snap.to_dict() if snap.exists else None

    def put_trends(self, event_id, doc):
        self.trends.document(event_id).set(doc)

    def upcoming_cards(self, now):
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.cards.where(filter=FieldFilter("commence_time", ">", iso(now)))
        return [d.to_dict() for d in q.stream()]


_store = None
_store_lock = threading.Lock()


def default_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = MemoryStore() if config.USE_FIRESTORE == "false" else FirestoreStore()
        return _store


def reset_default_store() -> None:
    global _store
    with _store_lock:
        _store = None


# --- one card, and the batch -------------------------------------------------------------------------------------

def _event_info(card: dict) -> dict:
    return {"event_id": card["event_id"], "sport": card["sport"], "league": card["league"],
            "home_team": card["home_team"], "away_team": card["away_team"],
            "game_day": parse(card["commence_time"]).astimezone(ET).date().isoformat()}


def stats_version(sport: str) -> str | None:
    from advantagelab import stats

    doc = stats.load_doc(sport)
    return doc.get("refreshed_at") if doc else None


def event_trends(card: dict, event_cards: list[dict], store, db_for, now: datetime, gen=None) -> tuple[dict, bool]:
    """(the verified trends for a game, built now?). From the store if built from the same results data."""
    from advantagelab import stats

    version = stats_version(card["sport"])
    if version is None:
        return {"verified": [], "dropped": [], "note": f"No {card['league']} results data yet", "version": None}, False
    cached = store.get_trends(card["event_id"])
    if cached and cached.get("version") == version and cached.get("card_version") == CARD_VERSION:
        return cached, False
    season = stats.current_season(card["sport"], parse(card["commence_time"]).astimezone(ET).date())
    built = build_trends(_event_info(card), event_cards, db_for(card["sport"]), season, gen)
    doc = {**built, "event_id": card["event_id"], "version": version, "card_version": CARD_VERSION,
           "built_at": iso(now)}
    store.put_trends(card["event_id"], doc)
    return doc, True


def build_card(card: dict, event_cards: list[dict], book, store, db_for, now: datetime, gen=None,
               trend_lock: threading.Lock | None = None) -> dict:
    t0 = time.time()
    with (trend_lock or threading.Lock()):
        trends, fresh = event_trends(card, event_cards, store, db_for, now, gen)
    picked = trends_for_card(trends.get("verified", []), card["market"])[:3]
    facts = fact_sheet(card, book, now) + [trend_fact(f"T{i}", t, card) for i, t in enumerate(picked, 1)]
    words = debate(card, facts, gen)
    doc = {
        "bet_key": card["bet_key"], "event_id": card["event_id"], "sport": card["sport"], "market": card["market"],
        "bet": card["bet"], "commence_time": card["commence_time"], "kind": card["kind"],
        "card_version": CARD_VERSION, "facts_hash": card["_facts_hash"], "facts": facts,
        "stats_version": card.get("_stats_version"), "book_pull": card.get("_book_pull"),
        "venue": card["venue"], "venue_name": card.get("venue_name"), "price_american": card["price_american"],
        "prices_at": card.get("priced_at"),
        "written_at": iso(now), "seconds": round(time.time() - t0, 1),
        "trend": picked[0] if picked else None, "trend_note": trends.get("note"),
        "trends_dropped": trends.get("dropped", []),
        "summary": words["summary"], "pros": words["pros"], "cons": words["cons"],
        "editor_used": words["editor_used"], "critiques": words["critiques"], "dropped": words["dropped"],
        "usage": {**words["usage"], **({"trend": trends["usage"]} if fresh else {})},
    }
    store.put_card(doc)
    return doc


def targets(now: datetime) -> tuple[list[dict], object]:
    """The cards to write: every agent pick and every best-price side, at all US books (default settings).
    Player props get no words: we have no player stats for a fact sheet, so their cards show the model only."""
    from advantagelab import feed, quotes, users
    from advantagelab.candidates import is_prop

    book = quotes.build(now)
    settings = {**users.DEFAULT_SETTINGS}
    history = feed.load_history(now)
    cards = [c for c in feed.build(book, feed.ledger_picks(), settings, now, set(), history) if not is_prop(c["market"])]
    cards.sort(key=lambda c: (c["kind"] != "edge", c["commence_time"]))
    return cards, book


def sportsbook_pulls(book) -> dict[str, str]:
    """event_id → time of the newest sportsbook price we have for it (Kalshi doesn't count)."""
    out: dict[str, str] = {}
    for r in book.rows:
        if r["book"] != "kalshi" and r.get("ts") and r["ts"] > out.get(r["event_id"], ""):
            out[r["event_id"]] = r["ts"]
    return out


def is_due(card: dict, old: dict | None, now: datetime) -> bool:
    """Write a card when it has no words yet, or the card builder or results data changed, or its facts changed
    after a newer sportsbook pull. Kalshi moves every 5 minutes, so a Kalshi-only change waits for the next
    sportsbook pull (the feed hides words written for another price). Games about to start keep their words."""
    if not old or old.get("card_version") != CARD_VERSION:
        return True
    if (parse(card["commence_time"]) - now).total_seconds() < CARD_MIN_LEAD_MINUTES * 60:
        return False
    if old.get("stats_version") != card["_stats_version"]:
        return True
    return old.get("facts_hash") != card["_facts_hash"] and (old.get("book_pull") or "") < card["_book_pull"]


def build_due(now: datetime, budget_seconds: float | None = None, max_cards: int | None = None,
              store=None, gen=None, cards_and_book=None) -> dict:
    """Write the cards that are due (see is_due), agent picks and soonest games first, within a time budget."""
    from advantagelab import stats

    budget = config.CARD_BUILD_SECONDS if budget_seconds is None else budget_seconds
    limit = config.CARD_BUILD_MAX if max_cards is None else max_cards
    store = store or default_store()
    t0 = time.time()
    cards, book = cards_and_book or targets(now)
    by_event: dict[str, list[dict]] = {}
    for c in cards:
        by_event.setdefault(c["event_id"], []).append(c)
    pulls = sportsbook_pulls(book)
    due = []
    for c in cards:
        c["_facts_hash"] = facts_hash(fact_sheet(c, book, now))
        c["_stats_version"] = stats_version(c["sport"])
        c["_book_pull"] = pulls.get(c["event_id"], "")
        if is_due(c, store.get_card(c["bet_key"]), now):
            due.append(c)
    dbs: dict[str, object] = {}
    db_lock = threading.Lock()

    def db_for(sport):
        with db_lock:
            if sport not in dbs:
                dbs[sport] = stats.StatsDB.from_saved([sport])
            return dbs[sport]

    event_locks = {e: threading.Lock() for e in by_event}
    report = {"cards": len(cards), "due": len(due), "built": 0, "failed": [], "left": 0,
              "tokens": {"input": 0, "output": 0, "thinking": 0}}
    queue = due[:limit]
    report["left"] = len(due) - len(queue)
    with ThreadPoolExecutor(max_workers=max(1, config.CARD_WORKERS)) as pool:
        futures = {}
        for c in queue:
            futures[pool.submit(tracing.wrap(_build_in_budget), c, by_event[c["event_id"]], book, store, db_for, now, gen,
                                event_locks[c["event_id"]], t0, budget)] = c
        for fut in as_completed(futures):
            c = futures[fut]
            try:
                doc = fut.result()
            except Exception as exc:  # noqa: BLE001  one bad card never stops the batch
                log.exception("Card for %s failed", c["bet"])
                report["failed"].append({"bet": c["bet"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
                continue
            if doc is None:
                report["left"] += 1
                continue
            report["built"] += 1
            for u in doc["usage"].values():
                for k in report["tokens"]:
                    report["tokens"][k] += u.get(k, 0) or 0
    report["seconds"] = round(time.time() - t0, 1)
    return report


def _build_in_budget(card, event_cards, book, store, db_for, now, gen, lock, t0, budget):
    if time.time() - t0 > budget:
        return None                                       # out of time: the next collector run continues
    with tracing.span("card", bet=card["bet"], kind=card.get("kind"), venue=card.get("venue")):
        return build_card(card, event_cards, book, store, db_for, now, gen, lock)


def build_safely(now: datetime) -> dict:
    """For the collector: never raises. Skipped when Gemini isn't configured."""
    if config.CARD_BUILDER == "off":
        return {"skipped": "CARD_BUILDER is off"}
    if not config.project_id():
        return {"skipped": "no Google Cloud project, so no Gemini"}
    try:
        return build_due(now)
    except Exception as exc:  # noqa: BLE001
        log.exception("Card building failed")
        return {"error": f"{exc.__class__.__name__}: {exc}"[:300]}


# --- what the feed shows ---------------------------------------------------------------------------------------

def public(doc: dict) -> dict:
    """The parts of a stored card the app sends to the browser."""
    facts = {f["id"]: f["text"] for f in doc.get("facts", [])}
    t = doc.get("trend")
    return {
        "summary": doc.get("summary"), "written_at": doc.get("written_at"),
        "venue": doc.get("venue"), "venue_name": doc.get("venue_name"), "price_american": doc.get("price_american"),
        "trend": None if not t else {"sentence": t["sentence"], "sql": t["sql"], "columns": t["columns"],
                                     "row": t["row"], "n": t["n"], "min_n": config.MIN_TREND_SAMPLE},
        "trend_note": doc.get("trend_note"),
        "pros": [{"text": p["text"], "facts": [{"id": f, "text": facts.get(f, "")} for f in p["facts"]]}
                 for p in doc.get("pros", [])],
        "cons": [{"text": p["text"], "facts": [{"id": f, "text": facts.get(f, "")} for f in p["facts"]]}
                 for p in doc.get("cons", [])],
    }


def load_upcoming(now: datetime, store=None) -> dict[str, dict]:
    """bet_key → public card words, for games that haven't started. Words from an older card builder are left
    out: the collector only rewrites the bets it currently targets, so a line that moved away keeps its old doc."""
    store = store or default_store()
    return {d["bet_key"]: public(d) for d in store.upcoming_cards(now) if d.get("card_version") == CARD_VERSION}
