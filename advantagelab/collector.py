"""The collector: records prices so every pick can be graded later. Run it every 5 minutes.

    uv run python -m advantagelab.collector             one run: decide what's due, pull it, save it
    uv run python -m advantagelab.collector --dry-run   free calls only, print what would be paid for
    uv run python -m advantagelab.collector --probe-exchanges   one 1-credit check: does the Odds API list Kalshi?

Each run:
1. Kalshi (free): every open NBA/NFL game, spread and total market. Settled results once an hour.
2. Odds API /events (free): upcoming start times, refreshed every 30 minutes (more often near a start).
3. Odds API /odds (paid) for a sport only when due:
   - "pick window": the first run after each hour in PICK_WINDOWS_ET (US Eastern), if games are coming up
   - "closing": the first start in a group of games is within CLOSING_LEAD_MINUTES. Games starting within
     CLUSTER_MINUTES of each other share one closing pull. The closing line of a game is the last price
     recorded before it started.
   - "fill": no game in the window has been priced yet (the feed would be empty), at any hour. Once per
     FILL_RETRY_HOURS per sport at most.
   One /odds call returns every upcoming game in the window, so a sport never needs two calls in one run. The window
   is the rest of today and all of tomorrow (US Eastern), or up to the next day with games if both are empty.
4. The budget guard: pick-window pulls stop when credits left would fall under ODDS_RESERVE or today's spend
   would pass ODDS_DAILY_CAP. Closing pulls matter most for grading, so they only stop under a small floor.
5. Player props (paid, one call per game): a morning pull (display only, no scouts) for the day's later games (or the
   evening before, while credits are plentiful), a
   pick pull PROPS_PICK_MINUTES before each start, then the Props
   Scout and the Pick'em Scout (PrizePicks 2-pick entries, priced by the same pull's sportsbook lines). A closing pull PROPS_CLOSE_MINUTES before the start only for games that got a prop pick or entry. Props have
   their own daily cap and stop at PROPS_RESERVE, so they never take credits from the game lines. Kalshi's
   prop ladders (free) are snapshotted with the other Kalshi markets, for games today and tomorrow.
"""

from __future__ import annotations

import argparse
import logging
import math
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from advantagelab import config, snapshots, tracing
from advantagelab.sources import kalshi as kalshi_src
from advantagelab.sources import odds_api

log = logging.getLogger("advantagelab.collector")
ET = ZoneInfo("America/New_York")
CLOSING_FLOOR = 10            # closing pulls continue until this many credits are left
SCORES_EVERY_MINUTES = 60     # score checks for one sport at most this often (2 credits each)
SCORES_LATE_HOURS = 8         # a game still not final this long after its start (postponed, suspended)
SCORES_LATE_EVERY_HOURS = 12  # ... is only checked this often, so it can't burn credits every hour
SCORES_COST = 2
GIVE_UP_HOURS = 72            # /scores only reaches 3 days back, so stop asking after that
EVENTS_REFRESH_MINUTES = 30
FILL_RETRY_HOURS = 3      # a "fill" pull (feed would be empty) is tried at most this often per sport
SETTLED_REFRESH_MINUTES = 60


@dataclass
class Budget:
    markets: list[str] = field(default_factory=lambda: list(config.ODDS_MARKETS))
    bookmakers: list[str] = field(default_factory=lambda: list(config.ODDS_BOOKMAKERS))
    prop_bookmakers: list[str] = field(default_factory=lambda: list(config.PROP_BOOKMAKERS))
    reserve: int = config.ODDS_RESERVE
    daily_cap: int = config.ODDS_DAILY_CAP
    pick_windows: list[int] = field(default_factory=lambda: list(config.PICK_WINDOWS_ET))
    lookahead_hours: int = config.LOOKAHEAD_HOURS
    closing_lead_minutes: int = config.CLOSING_LEAD_MINUTES
    cluster_minutes: int = config.CLUSTER_MINUTES

    @property
    def cost(self) -> int:
        return odds_api.odds_cost(self.markets, self.bookmakers)


def _iso(dt: datetime) -> str:
    return odds_api.iso(dt)


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def et_day(now: datetime) -> str:
    return now.astimezone(ET).date().isoformat()


def _end_of_et_day(t: datetime, days_after: int = 0) -> datetime:
    local = t.astimezone(ET)
    nxt = (local + timedelta(days=days_after + 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.astimezone(timezone.utc)


def horizon(now: datetime, starts: dict[str, list[datetime]], lookahead_hours: int | None = None) -> datetime:
    """How far ahead the paid /odds pulls reach: at least LOOKAHEAD_HOURS and the end of tomorrow (US Eastern). If
    no sport has a game before then, the end of the next day that has one, so the feed always has games to show."""
    base = max(now + timedelta(hours=config.LOOKAHEAD_HOURS if lookahead_hours is None else lookahead_hours),
               _end_of_et_day(now, 1))
    later = sorted(t for times in starts.values() for t in times if t > now)
    if later and later[0] > base:
        return _end_of_et_day(later[0])
    return base


# --- deciding what to pay for (pure, tested with a fake clock) ----------------------------------------------

def plan_run(now: datetime, starts: dict[str, list[datetime]], state: dict, budget: Budget) -> tuple[list[dict], list[dict]]:
    """Which paid /odds pulls are due now. Returns (pulls, skipped), each a list of dicts with reasons."""
    pulls, skipped = [], []
    day = et_day(now)
    now_et = now.astimezone(ET)
    remaining = (state.get("credits") or {}).get("remaining")
    spent_today = (state.get("spent") or {}).get(day, 0)
    planned = 0
    until = horizon(now, starts, budget.lookahead_hours)
    # The feed shows the games of the newest pulls. If none of the games ahead has been priced yet (say, late at
    # night after the last game started), a "fill" pull goes ahead at any hour, so the feed is never empty. At most
    # once per FILL_RETRY_HOURS per sport, in case the books return no games.
    priced = {s: {_parse(t) for t in (state.get("to_score") or {}).get(s, {}).values()} for s in starts}
    feed_empty = not any(t in priced[s] for s, times in starts.items() for t in times if now < t <= until)
    for sport, times in starts.items():
        upcoming = sorted(t for t in times if now < t <= until)
        if not upcoming:
            continue
        covered = set(state.get("closing_covered", {}).get(sport, []))
        # The Odds API moves a game's start time by a few minutes as it nears the real kickoff or tip-off
        # (18:00 → 18:03 → 18:05). A game whose closing pull is done stays done under its new time: by event id.
        covered_ids = set((state.get("closing_ids") or {}).get(sport, {}))
        ids_at: dict[datetime, set[str]] = {}
        for g in ((state.get("events") or {}).get(sport) or {}).get("games", []):
            if g.get("id") and g.get("commence_time"):
                ids_at.setdefault(_parse(g["commence_time"]), set()).add(g["id"])
        uncovered = [t for t in upcoming
                     if _iso(t) not in covered and not (ids_at.get(t) and ids_at[t] <= covered_ids)]
        cluster = []
        if uncovered and uncovered[0] - now <= timedelta(minutes=budget.closing_lead_minutes):
            first = uncovered[0]
            cluster = [t for t in uncovered if t - first <= timedelta(minutes=budget.cluster_minutes)]
        done = set(state.get("pick_done", {}).get(sport, {}).get(day, []))
        due = [h for h in budget.pick_windows if now_et.hour >= h]
        window = max(due) if due and max(due) not in done else None
        last_fill = (state.get("fill_at") or {}).get(sport)
        fill = (feed_empty and not cluster and window is None
                and (not last_fill or now - _parse(last_fill) >= timedelta(hours=FILL_RETRY_HOURS)))
        if not cluster and window is None and not fill:
            continue
        kind = "closing" if cluster else "pick"
        cost = budget.cost
        left = None if remaining is None else remaining - planned - cost
        if kind == "closing":
            ok = left is None or left >= CLOSING_FLOOR
            why = f"fewer than {CLOSING_FLOOR} credits would be left"
        else:
            ok = (left is None or left >= budget.reserve) and spent_today + planned + cost <= budget.daily_cap
            why = (f"credits left would fall under the reserve ({budget.reserve})"
                   if left is not None and left < budget.reserve
                   else f"today's spend would pass the daily cap ({budget.daily_cap})")
        item = {"sport": sport, "kind": kind, "cost": cost, "window": window,
                "windows_covered": sorted(h for h in due if h not in done) if window is not None else [],
                "closing_starts": [_iso(t) for t in cluster], "games_upcoming": len(upcoming)}
        if cluster:
            item["closing_ids"] = sorted(i for t in cluster for i in ids_at.get(t, ()))
        if fill:
            item["fill"] = True
        if ok:
            pulls.append(item)
            planned += cost
        else:
            skipped.append({**item, "why": why})
    return pulls, skipped


def _prop_markets(sport: str, stage: str) -> list[str]:
    """The markets one prop pull buys: the main prop types, plus the alternate ones (PrizePicks goblins and demons,
    and the books' ladders) on the morning and 3-hour pulls. The closing pull only needs the main lines."""
    markets = list(config.PROP_MARKETS.get(sport) or [])
    if config.PROPS_ALT == "on" and stage in ("pick", "early"):
        markets += list(config.PROP_ALT_MARKETS.get(sport) or [])
    return markets


def plan_props(now: datetime, games: dict[str, list[dict]], state: dict) -> tuple[list[dict], list[dict]]:
    """Which prop pulls (one paid call per game) are due now. `games`: sport → [{id, commence_time}].

    early:   the first run at or after PROPS_EARLY_HOUR_ET (US Eastern) on the game's day, for games more than
             PROPS_PICK_MINUTES away. Display only (feed prop cards, the PrizePicks tab): no scout runs on it. It
             only goes ahead if today's cap still has room for every pick pull today still needs.
    pick:    the first run within PROPS_PICK_MINUTES of the start (once per game).
    closing: the first run within PROPS_CLOSE_MINUTES of the start, only for games that got a prop pick.
    The cost is counted as one credit per prop type (the most it can be: types with no data cost nothing).
    """
    if config.PROPS != "on":
        return [], []
    pulls, skipped = [], []
    day = et_day(now)
    remaining = (state.get("credits") or {}).get("remaining")
    spent = (state.get("props_spent") or {}).get(day, 0)
    seen = state.get("props") or {}
    planned = 0
    early_open = config.PROPS_EARLY == "on" and now.astimezone(ET).hour >= config.PROPS_EARLY_HOUR_ET
    # the evening pull for tomorrow's games (the same display-only stage), only while credits are plentiful
    tomorrow = et_day(now + timedelta(days=1)) if (
        config.PROPS_EARLY == "on" and config.PROPS_NEXT_DAY == "on"
        and now.astimezone(ET).hour >= config.PROPS_NEXT_HOUR_ET) else None
    # credits today's pick pulls will still need: early pulls never take them
    pick_owed = sum(len(_prop_markets(sport, "pick")) for sport, gs in games.items() for g in gs
                    if _parse(g["commence_time"]) > now and et_day(_parse(g["commence_time"])) == day
                    and not (seen.get(g["id"]) or {}).get("pick_at"))
    for sport, gs in games.items():
        markets = list(config.PROP_MARKETS.get(sport) or [])
        if not markets:
            continue
        for g in sorted(gs, key=lambda x: x["commence_time"]):
            minutes = (_parse(g["commence_time"]) - now).total_seconds() / 60
            st = seen.get(g["id"]) or {}
            if minutes <= 0:
                continue
            if minutes <= config.PROPS_CLOSE_MINUTES:
                if st.get("close_at") or not st.get("picks"):
                    continue
                stage = "closing"
            elif minutes <= config.PROPS_PICK_MINUTES:
                if st.get("pick_at"):
                    continue
                stage = "pick"
            elif early_open and et_day(_parse(g["commence_time"])) == day and not st.get("early_at"):
                stage = "early"
            elif tomorrow and et_day(_parse(g["commence_time"])) == tomorrow and not st.get("early_at"):
                stage = "early"
            else:
                continue
            pull_markets = _prop_markets(sport, stage)
            cost = len(pull_markets)
            item = {"sport": sport, "event_id": g["id"], "commence_time": g["commence_time"], "stage": stage,
                    "markets": pull_markets, "cost": cost}
            left = None if remaining is None else remaining - planned - cost
            if left is not None and left < config.PROPS_RESERVE:
                skipped.append({**item, "why": f"credits left would fall under the props reserve ({config.PROPS_RESERVE})"})
            elif spent + planned + cost > config.PROPS_DAILY_CAP:
                skipped.append({**item, "why": f"today's prop spend would pass the props daily cap ({config.PROPS_DAILY_CAP})"})
            elif (stage == "early" and et_day(_parse(g["commence_time"])) != day and left is not None
                  and left < config.PROPS_NEXT_MIN_CREDITS):
                skipped.append({**item, "why": f"tomorrow's props are pulled tonight only while {config.PROPS_NEXT_MIN_CREDITS} "
                                               "credits or more would be left"})
            elif stage == "early" and spent + planned + cost + pick_owed > config.PROPS_DAILY_CAP:
                skipped.append({**item, "why": "the morning pull would leave too little of today's props cap for the "
                                               "pulls 3 hours before each game"})
            else:
                pulls.append(item)
                planned += cost
    return pulls, skipped


def pull_props(api: odds_api.OddsAPI, state: dict, now: datetime, pulls: list[dict], budget: "Budget",
               kalshi_open: list[dict], make_picks: bool = True) -> list[dict]:
    """Make the due prop pulls, save them, then run the Props Scout once per sport on this run's pick pulls."""
    out, pick_rows = [], {}
    day = et_day(now)
    for pull in pulls:
        try:
            payload = api.event_odds(pull["sport"], pull["event_id"], pull["markets"], budget.prop_bookmakers)
        except Exception as exc:  # noqa: BLE001
            out.append({**pull, "done": False, "error": str(exc)})
            log.warning("Prop pull for %s %s failed: %s", pull["sport"], pull["event_id"], exc)
            continue
        spent = api.credits.get("last")
        spent = pull["cost"] if spent is None else spent
        rows = odds_api.normalize_odds([payload] if payload else [], _iso(now), f"props_{pull['stage']}")
        # goblins, demons and the books' alternate ladders go in their own file, so nothing that reads prop pulls
        # (the scouts, the referee, the feed) ever sees them: only the PrizePicks tab reads "altprops_" files
        alt = [r for r in rows if r["market"].endswith("_alternate")]
        rows = [r for r in rows if not r["market"].endswith("_alternate")]
        snapshots.save("odds_api", pull["sport"], f"props_{pull['stage']}_{pull['event_id']}", now, payload, rows)
        if alt:
            snapshots.save("odds_api", pull["sport"], f"altprops_{pull['stage']}_{pull['event_id']}", now,
                           {"note": "rows only: the raw payload is in the props_ file"}, alt)
        st = state.setdefault("props", {}).setdefault(pull["event_id"], {"start": pull["commence_time"]})
        st[{"pick": "pick_at", "early": "early_at"}.get(pull["stage"], "close_at")] = _iso(now)
        props_spent = state.setdefault("props_spent", {})
        props_spent[day] = props_spent.get(day, 0) + spent
        snapshots.save_state(state)            # paid for: never buy the same pull twice
        game = f"{payload.get('away_team')} at {payload.get('home_team')}" if payload else pull["event_id"]
        out.append({**pull, "done": True, "credits_spent": spent, "rows": len(rows), "alt_rows": len(alt), "game": game,
                    "players": len({(r["market"], r["player"]) for r in rows if r.get("player")}),
                    "books": sorted({r["book"] for r in rows})})
        if pull["stage"] == "pick" and rows:
            pick_rows.setdefault(pull["sport"], []).extend(rows)
    for sport, rows in pick_rows.items():
        if not make_picks:
            continue
        with tracing.span("pipeline.props", sport=sport, rows=len(rows)):
            res = make_picks_safely(rows, now, sport, kalshi_open, props=True)
        for e in res.get("logged", []):
            st = state.setdefault("props", {}).get(e.get("event_id"))
            if st is not None:
                st["picks"] = st.get("picks", 0) + 1
        out.append({"sport": sport, "stage": "scout", "done": True, "picks": res})
    if make_picks and pick_rows and config.PICKEM == "on":
        with tracing.span("pipeline.pickem"):
            out.append({"sport": "all", "stage": "pickem", "done": True, "pickem": pickem_safely(state, now, kalshi_open)})
    return out


def pickem_safely(state: dict, now: datetime, kalshi_open: list[dict]) -> dict:
    """The Pick'em Scout on the newest prop lines of every game (PrizePicks legs priced by the sportsbooks),
    then its entries into the ledger. Games with a logged entry get a closing prop pull, like prop picks.
    A failure here never stops the collector."""
    try:
        from advantagelab import kalshi_venue, pickem, quotes
        from advantagelab.ledger import Ledger

        rows = []
        for sport in config.SPORTS:
            # the morning pulls are for display: agent entries only use the pulls 3 hours before each game
            rows += quotes.latest_prop_rows(sport, now, skip_pulls=("props_early",))
        venue, _match = kalshi_venue.prop_rows(rows, kalshi_venue.latest_by_market(kalshi_open))
        ledger = Ledger()
        rep = pickem.scout(rows, now, pickem.logged_leg_keys(ledger.entries()), pickem.kalshi_listed(venue))
        logged, refused = pickem.log_entries(rep["entries"], now, ledger)
        for e in logged:
            for eid in e["event_ids"]:
                st = state.setdefault("props", {}).get(eid)
                if st is not None:
                    st["picks"] = st.get("picks", 0) + 1
        out = {k: rep[k] for k in ("legs", "passed", "rejections", "below_min", "best_legs")}
        out.update(logged=logged, refused=refused)
        try:
            pickem.record(rep, len(logged), now)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not update the pick'em tally: %s", exc)
        snapshots.save("pipeline", "pickem", "review_pickem", now, {"at": _iso(now), **out}, [])
        return out
    except Exception as exc:  # noqa: BLE001
        log.exception("The Pick'em Scout failed")
        return {"error": f"{exc.__class__.__name__}: {exc}"[:300], "logged": []}


def mark_done(state: dict, pull: dict, now: datetime, spent: int) -> None:
    day = et_day(now)
    sport = pull["sport"]
    state.setdefault("spent", {})[day] = state.get("spent", {}).get(day, 0) + spent
    if pull.get("windows_covered"):
        done = state.setdefault("pick_done", {}).setdefault(sport, {}).setdefault(day, [])
        done.extend(h for h in pull["windows_covered"] if h not in done)
        done.sort()
    if pull.get("fill"):
        state.setdefault("fill_at", {})[sport] = _iso(now)
    if pull.get("closing_starts"):
        cov = state.setdefault("closing_covered", {}).setdefault(sport, [])
        cov.extend(s for s in pull["closing_starts"] if s not in cov)
    if pull.get("closing_ids"):
        ids = state.setdefault("closing_ids", {}).setdefault(sport, {})
        ids.update({i: _iso(now) for i in pull["closing_ids"]})


def prune_state(state: dict, now: datetime) -> None:
    """Drop bookkeeping older than 3 days so the state file stays small."""
    cutoff = now - timedelta(days=3)
    for sport, starts in state.get("closing_covered", {}).items():
        state["closing_covered"][sport] = [s for s in starts if _parse(s) > cutoff]
    for sport, ids in (state.get("closing_ids") or {}).items():
        state["closing_ids"][sport] = {i: at for i, at in ids.items() if _parse(at) > cutoff}
    keep = {(now - timedelta(days=d)).astimezone(ET).date().isoformat() for d in range(4)}
    for sport, days in state.get("pick_done", {}).items():
        state["pick_done"][sport] = {d: v for d, v in days.items() if d in keep}
    state["spent"] = {d: v for d, v in state.get("spent", {}).items() if d >= min(keep)}
    if "props_spent" in state:
        state["props_spent"] = {d: v for d, v in state["props_spent"].items() if d >= min(keep)}
    if "props" in state:
        state["props"] = {eid: v for eid, v in state["props"].items() if _parse(v["start"]) > cutoff}


# --- one run ------------------------------------------------------------------------------------------------

def collect_kalshi(client: kalshi_src.Kalshi, state: dict, now: datetime, open_rows: list | None = None) -> dict:
    """Snapshot open (and hourly, settled) Kalshi markets. Open rows are also added to `open_rows`."""
    from advantagelab import kalshi_venue

    at = _iso(now)
    summary = {}
    for sport, info in config.SPORTS.items():
        props = kalshi_venue.prop_series(sport) if config.PROPS == "on" else []
        for series in info["kalshi"] + props:
            try:
                events = client.open_events(series)
                if series in props:          # prop ladders are big: only games today or tomorrow (US Eastern)
                    events = [e for e in events if soon_event(e.get("event_ticker"), now)]
                rows = kalshi_src.normalize_events(events, at, sport, series)
                snapshots.save("kalshi", sport, f"{series}_open", now, events, rows)
                if open_rows is not None:
                    open_rows.extend(rows)
                summary[series] = f"{len(events)} events, {len(rows)} markets"
            except Exception as exc:  # noqa: BLE001
                summary[series] = f"failed: {exc}"
                log.warning("Kalshi %s failed: %s", series, exc)
    last = state.get("kalshi_settled_at")
    if not last or now - _parse(last) >= timedelta(minutes=SETTLED_REFRESH_MINUTES):
        since = int((now - timedelta(hours=48)).timestamp())
        ok = True
        for sport, info in config.SPORTS.items():
            for series in info["kalshi"] + kalshi_venue.prop_series(sport):
                try:
                    markets = client.settled_markets(series, since)
                    rows = kalshi_src.normalize_markets(markets, at, sport, series)
                    snapshots.save("kalshi", sport, f"{series}_settled", now, markets, rows)
                    summary[f"{series} settled"] = f"{len(rows)} markets"
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    log.warning("Kalshi settled %s failed: %s", series, exc)
        if ok:
            state["kalshi_settled_at"] = at
            summary["_settled_refreshed"] = True
    return summary


_TICKER_DAY = re.compile(r"-(?P<yy>\d{2})(?P<mon>[A-Z]{3})(?P<dd>\d{2})")


def soon_event(event_ticker: str | None, now: datetime) -> bool:
    """A Kalshi event for a game today or tomorrow (US Eastern), from the date in its ticker."""
    from advantagelab.kalshi_venue import MONTHS

    m = _TICKER_DAY.search(event_ticker or "")
    if not m or m["mon"] not in MONTHS:
        return False
    try:
        day = datetime(2000 + int(m["yy"]), MONTHS[m["mon"]], int(m["dd"])).date()
    except ValueError:
        return False
    today = now.astimezone(ET).date()
    return today <= day <= today + timedelta(days=1)


def refresh_events(api: odds_api.OddsAPI, state: dict, now: datetime) -> dict[str, list[datetime]]:
    cache = state.setdefault("events", {})
    out = {}
    for sport in config.SPORTS:
        entry = cache.get(sport) or {}
        starts = [_parse(s) for s in entry.get("starts", [])]
        fetched = _parse(entry["fetched_at"]) if entry.get("fetched_at") else None
        age = (now - fetched) if fetched else None
        refresh_every = timedelta(hours=6) if state.get("events_cost") else timedelta(minutes=EVENTS_REFRESH_MINUTES)
        soon = any(now < t <= now + timedelta(minutes=60) for t in starts)
        if age is None or age >= refresh_every or (soon and age >= timedelta(minutes=4)):
            try:
                events = api.events(sport, now, now + timedelta(days=config.EVENTS_DAYS))
                if api.credits.get("last"):
                    state["events_cost"] = api.credits["last"]
                    log.warning("The Odds API charged %s credits for /events. Refreshing events every 6 hours now.",
                                api.credits["last"])
                snapshots.save("odds_api", sport, "events", now, events, [])
                starts = [_parse(e["commence_time"]) for e in events if e.get("commence_time")]
                cache[sport] = {"fetched_at": _iso(now), "starts": [_iso(t) for t in starts],
                                "games": [{"id": e["id"], "commence_time": e["commence_time"]}
                                          for e in events if e.get("id") and e.get("commence_time")]}
            except Exception as exc:  # noqa: BLE001
                log.warning("Odds API events for %s failed: %s. Using the cached schedule.", sport, exc)
        out[sport] = starts
    if api.credits:
        state["credits"] = {**api.credits, "at": _iso(now)}
    return out


def scores_due(state: dict, now: datetime) -> dict[str, dict[str, str]]:
    """sport → {event_id: start} for priced games that should be over and haven't got a final score."""
    from advantagelab.referee import GAME_HOURS

    due = {}
    for sport, waiting in (state.get("to_score") or {}).items():
        ready = {eid: t for eid, t in waiting.items()
                 if _parse(t) + timedelta(hours=GAME_HOURS.get(sport, 3.5)) <= now
                 and now - _parse(t) <= timedelta(hours=GIVE_UP_HOURS)}
        if not ready:
            continue
        last = (state.get("scores_at") or {}).get(sport)
        since = now - _parse(last) if last else None
        fresh = any(now - _parse(t) <= timedelta(hours=SCORES_LATE_HOURS) for t in ready.values())
        every = timedelta(minutes=SCORES_EVERY_MINUTES) if fresh else timedelta(hours=SCORES_LATE_EVERY_HOURS)
        if since is None or since >= every:
            due[sport] = ready
    return due


def drop_expired(state: dict, now: datetime) -> list[str]:
    """Forget games too old for /scores to return. The referee voids their picks later."""
    dropped = []
    for sport, waiting in (state.get("to_score") or {}).items():
        for eid, t in list(waiting.items()):
            if now - _parse(t) > timedelta(hours=GIVE_UP_HOURS):
                waiting.pop(eid)
                dropped.append(eid)
                log.warning("No final score for %s %s after %s hours. Giving up on it.", sport, eid, GIVE_UP_HOURS)
    return dropped


def collect_scores(api: odds_api.OddsAPI, state: dict, now: datetime) -> dict:
    """Ask for final scores of finished games, then let the referee grade. 2 credits per sport per check."""
    out = {}
    dropped = drop_expired(state, now)
    if dropped:
        out["gave_up"] = {"games": len(dropped)}
    remaining = (state.get("credits") or {}).get("remaining")
    for sport, due in scores_due(state, now).items():
        if remaining is not None and remaining - SCORES_COST < CLOSING_FLOOR:
            out[sport] = {"skipped": f"fewer than {CLOSING_FLOOR} credits would be left"}
            continue
        oldest = min(_parse(t) for t in due.values())
        days_from = min(3, max(1, math.ceil((now - oldest).total_seconds() / 86400)))
        try:
            payload = api.scores(sport, days_from=days_from, event_ids=sorted(due))
        except Exception as exc:  # noqa: BLE001
            out[sport] = {"error": str(exc)}
            log.warning("Scores for %s failed: %s", sport, exc)
            continue
        spent = api.credits.get("last")
        spent = SCORES_COST if spent is None else spent
        state.setdefault("spent", {})[et_day(now)] = state.get("spent", {}).get(et_day(now), 0) + spent
        state.setdefault("scores_at", {})[sport] = _iso(now)
        if api.credits.get("remaining") is not None:
            remaining = api.credits["remaining"]
        rows = odds_api.normalize_scores(payload, _iso(now))
        snapshots.save("odds_api", sport, "scores", now, payload, rows)
        from advantagelab.referee import is_final

        final = {r["event_id"]: r for r in rows if is_final(r)}
        waiting = state["to_score"][sport]
        for eid in final:
            waiting.pop(eid, None)
        out[sport] = {"asked": len(due), "final": len(final), "still_waiting": len(waiting),
                      "credits_spent": spent,
                      "referee": grade_safely(now, final) if final else None}
    return out


def grade_safely(now: datetime, results: dict[str, dict], props_only: bool = False) -> dict:
    """Run the referee on fresh results (props: on Kalshi's settlements). A failure never stops the collector."""
    out = {"summary": "", "graded": []}
    try:
        from advantagelab import referee

        rep = referee.run(now, results=results, which="props" if props_only else "all")
        out = {"summary": referee.summary(rep), "graded": rep["graded"]}
    except Exception as exc:  # noqa: BLE001
        log.exception("Grading failed")
        out = {"summary": f"failed: {exc.__class__.__name__}: {exc}"[:300], "graded": []}
    if props_only:
        try:
            from advantagelab import pickem

            pk = pickem.grade_all(now)
            out["graded"] = out["graded"] + [{**g, "clv_prob": None} for g in pk["graded"]]
            out["summary"] += (f"; pick'em entries: {len(pk['graded'])} graded, {len(pk['voided'])} voided, "
                               f"{pk['waiting']} waiting" + (f", {len(pk['errors'])} errors" if pk["errors"] else ""))
        except Exception as exc:  # noqa: BLE001
            log.exception("Grading pick'em entries failed")
            out["summary"] += f"; pick'em grading failed: {exc.__class__.__name__}"
    try:
        from advantagelab import mockbets

        mb = mockbets.grade_open(now, results=results, which="props" if props_only else "all")
        out["mock_bets"] = mb
        out["summary"] += f"; mock bets: {mb['settled']} settled, {mb['voided']} voided, {mb['waiting']} waiting"
    except Exception as exc:  # noqa: BLE001
        log.exception("Settling mock bets failed")
        out["summary"] += f"; mock bets failed: {exc.__class__.__name__}"
    return out


def grade_props(state: dict, now: datetime) -> dict | None:
    """Grade prop picks and prop mock bets from Kalshi's settlements (refreshed hourly, free), while any
    game with props started in the last 4 days."""
    from advantagelab.referee import VOID_AFTER_HOURS

    recent = [v for v in (state.get("props") or {}).values()
              if timedelta(0) < now - _parse(v["start"]) <= timedelta(hours=VOID_AFTER_HOURS + 2)]
    if not recent:
        return None
    rep = grade_safely(now, {}, props_only=True)
    return rep if rep.get("graded") or "failed" in rep.get("summary", "") or rep.get("mock_bets", {}).get("settled") else None


def refresh_baselines(state: dict, scores: dict, now: datetime, pulls: list[dict] | None = None) -> dict | None:
    """Rebuild the scoreboard's baselines and activity line after new final scores or a new sportsbook pull
    (or when their format changed)."""
    from advantagelab import scoreboard

    finals = sum(v.get("final", 0) for v in scores.values() if isinstance(v, dict))
    new_prices = any(p.get("done") for p in pulls or [])
    if not finals and not new_prices and (state.get("baselines") or {}).get("version") == scoreboard.BENCH_VERSION:
        return None
    rep = scoreboard.rebuild_safely(now)
    if "error" not in rep:
        state["baselines"] = {"version": scoreboard.BENCH_VERSION, "built_at": _iso(now), **rep}
    return rep


def refresh_props_refit(state: dict, now: datetime) -> dict | None:
    """Re-price the props picks from before the Dec 6 model fix with the fixed model, once (propsfix.py)."""
    from advantagelab import propsfix

    return propsfix.rebuild_safely(state, now)


def refresh_stats(state: dict, now: datetime) -> dict | None:
    """Game results for stat trends, once a day per sport."""
    from advantagelab import stats

    return stats.refresh_safely(state, now)


def refresh_player_logs(state: dict, now: datetime) -> dict | None:
    """Players' game logs from Kalshi's settled prop markets, topped up hourly (free)."""
    from advantagelab import playerlogs

    return playerlogs.refresh_safely(state, now)


def cards_may_change(pulls: list[dict], stats_report: dict | None) -> bool:
    """New sportsbook prices or new results data. A skipped or failed results refresh doesn't count, so a
    missing NBA key doesn't make every run re-check every card."""
    return any(p.get("done") for p in pulls) or any("finals" in r for r in (stats_report or {}).values())


def logic_sweep(state: dict, now: datetime) -> dict | None:
    """The Logic Scout over Kalshi's player props and more sports (free), every LOGIC_SWEEP_MINUTES."""
    from advantagelab import logicwatch

    return logicwatch.sweep_safely(state, now)


def write_cards(state: dict, now: datetime, changed: bool) -> dict | None:
    """Let the card builder write cards whose facts changed. Runs after new prices or results, once right after
    a new card builder version (the feed hides words from older versions), and keeps going on later runs while
    cards are left over (each run has a time budget)."""
    from advantagelab import cardbuilder

    cards_state = state.setdefault("cards", {})
    new_version = cards_state.get("version") != cardbuilder.CARD_VERSION
    if not (changed or new_version or cards_state.get("pending", True)):
        return None
    rep = cardbuilder.build_safely(now)
    cards_state["version"] = cardbuilder.CARD_VERSION
    cards_state["pending"] = bool(rep.get("left") or rep.get("failed") or rep.get("error"))
    cards_state["last"] = _iso(now)
    return rep


def make_picks_safely(rows: list[dict], now: datetime, sport: str, kalshi_rows: list[dict] | None = None,
                      props: bool = False) -> dict:
    """Run scouts → Risk Manager → ledger on a fresh pull. A failure here never stops the collector."""
    try:
        from advantagelab import pipeline
        from advantagelab.scouts import PROP_SCOUTS

        rep = (pipeline.process_pull(rows, now, sport, kalshi_rows=kalshi_rows, scouts=PROP_SCOUTS, label="review_props")
               if props else pipeline.process_pull(rows, now, sport, kalshi_rows=kalshi_rows))
        fc = (rep.get("scouts") or {}).get("forecaster") or {}
        forecasts = {k: fc.get(k) for k in ("forecasts_new", "forecasts_used", "tokens", "search_queries", "error")
                     if fc.get(k) is not None}
        if fc.get("failed"):
            forecasts["failed"] = fc["failed"]
        out = {"summary": pipeline.summary(rep), "logged": rep["logged"], "ledger": rep.get("ledger"),
               "forecaster": forecasts}
        if props:
            pr = (rep.get("scouts") or {}).get("props") or {}
            out["matching"] = {k: pr.get(k) for k in ("players", "matched", "unmatched", "kalshi_rows", "error")
                               if pr.get(k) is not None}
        return out
    except Exception as exc:  # noqa: BLE001
        log.exception("Making picks failed for %s", sport)
        return {"summary": f"failed: {exc.__class__.__name__}: {exc}"[:300], "logged": []}


def run(dry_run: bool = False, now: datetime | None = None, api: odds_api.OddsAPI | None = None,
        kalshi: kalshi_src.Kalshi | None = None, budget: Budget | None = None, make_picks: bool = True) -> dict:
    now = now or snapshots.now_utc()
    budget = budget or Budget()
    state = snapshots.load_state()
    report = {"at": _iso(now), "dry_run": dry_run}
    pending = snapshots.retry_pending()
    if pending:
        report["uploads_pending"] = pending

    kalshi_open: list[dict] = []
    report["kalshi"] = collect_kalshi(kalshi or kalshi_src.Kalshi(), state, now, kalshi_open)
    settled_refreshed = report["kalshi"].pop("_settled_refreshed", False)

    api = api or odds_api.OddsAPI()
    starts = refresh_events(api, state, now)
    until = horizon(now, starts, budget.lookahead_hours)
    report["window_until"] = _iso(until)
    report["upcoming_games"] = {s: sum(1 for t in v if now < t <= until) for s, v in starts.items()}
    pulls, skipped = plan_run(now, starts, state, budget)
    report["skipped"] = skipped
    report["pulls"] = []
    for pull in pulls:
        if dry_run:
            report["pulls"].append({**pull, "done": False, "note": "dry run, not pulled"})
            continue
        try:
            payload = api.odds(pull["sport"], now, until,
                               markets=budget.markets, bookmakers=budget.bookmakers)
        except Exception as exc:  # noqa: BLE001
            report["pulls"].append({**pull, "done": False, "error": str(exc)})
            log.warning("Odds pull for %s failed: %s", pull["sport"], exc)
            continue
        spent = api.credits.get("last")
        spent = pull["cost"] if spent is None else spent
        rows = odds_api.normalize_odds(payload, _iso(now), pull["kind"])
        saved = snapshots.save("odds_api", pull["sport"], f"odds_{pull['kind']}", now, payload, rows)
        mark_done(state, pull, now, spent)
        waiting = state.setdefault("to_score", {}).setdefault(pull["sport"], {})
        for g in payload:
            if g.get("id") and g.get("commence_time"):
                waiting[g["id"]] = g["commence_time"]
        # Save now, before the slow steps (scouts, forecasts, cards): a run that's still going when the next
        # scheduled run starts must not let that run buy the same pull again.
        snapshots.save_state(state)
        books = sorted({r["book"] for r in rows})
        done = {**pull, "done": True, "credits_spent": spent, "games": len(payload),
                "rows": saved["n_rows"], "books": books}
        if make_picks and rows:
            with tracing.span("pipeline", sport=pull["sport"], pull=pull["kind"], rows=len(rows), credits=spent):
                done["picks"] = make_picks_safely(rows, now, pull["sport"], kalshi_open)
        report["pulls"].append(done)

    games = {sport: (state.get("events", {}).get(sport) or {}).get("games", []) for sport in config.SPORTS}
    prop_pulls, prop_skipped = plan_props(now, games, state)
    report["props_skipped"] = prop_skipped
    if dry_run:
        report["props"] = [{**p, "done": False, "note": "dry run, not pulled"} for p in prop_pulls]
    elif prop_pulls:
        with tracing.span("props.pulls", calls=len(prop_pulls)):
            report["props"] = pull_props(api, state, now, prop_pulls, budget, kalshi_open, make_picks)
    if not dry_run:
        with tracing.span("referee.scores_and_grades"):
            report["scores"] = collect_scores(api, state, now)
            if settled_refreshed:
                report["prop_grades"] = grade_props(state, now)
            report["baselines"] = refresh_baselines(state, report["scores"], now, report.get("pulls"))
            report["props_refit"] = refresh_props_refit(state, now)
        report["stats"] = refresh_stats(state, now)
        with tracing.span("stats.player_logs"):
            report["player_logs"] = refresh_player_logs(state, now)
        with tracing.span("cards.build"):
            report["cards"] = write_cards(state, now, cards_may_change(report["pulls"], report["stats"]))
        with tracing.span("scout.logic_sweep"):
            report["logic"] = logic_sweep(state, now)
    if api.credits:
        state["credits"] = {**api.credits, "at": _iso(now)}
    report["credits"] = state.get("credits")
    report["spent_today"] = state.get("spent", {}).get(et_day(now), 0)
    report["props_spent_today"] = (state.get("props_spent") or {}).get(et_day(now), 0)
    if not dry_run:
        prune_state(state, now)
        state["last_run"] = _iso(now)
        snapshots.save_state(state)
    return report


def probe_exchanges(api: odds_api.OddsAPI | None = None, now: datetime | None = None) -> dict:
    """One small paid call (1 credit if any games come back): which exchange 'bookmakers' does the Odds API list?"""
    now = now or snapshots.now_utc()
    api = api or odds_api.OddsAPI()
    payload = api.odds("basketball_nba", now, now + timedelta(hours=config.LOOKAHEAD_HOURS),
                       markets=["h2h"], regions="us_ex")
    snapshots.save("odds_api", "basketball_nba", "probe_us_ex", now, payload, [])
    books = sorted({b["key"] for ev in payload for b in ev.get("bookmakers", [])})
    return {"games": len(payload), "exchange_books": books, "credits": api.credits}


def print_report(rep: dict) -> None:
    print(f"Run at {rep['at']}{' (dry run)' if rep.get('dry_run') else ''}")
    for k, v in rep.get("kalshi", {}).items():
        print(f"  Kalshi {k}: {v}")
    print(f"  Upcoming games (until {rep.get('window_until')}): {rep.get('upcoming_games')}")
    for p in rep.get("pulls", []):
        if p.get("done"):
            print(f"  Pulled {p['sport']} ({p['kind']}): {p['games']} games, {p['rows']} rows, "
                  f"{p['credits_spent']} credits, books: {', '.join(p['books'])}")
            if p.get("picks"):
                print(f"    Picks: {p['picks']['summary']}")
                for e in p["picks"].get("logged", []):
                    print(f"      #{e['seq']} {e['bet']} at {e['venue']} {e['price_american']:+d}, "
                          f"+${e['ev_per_100']:.2f} per $100 (hash {e['hash']})")
                fc = p["picks"].get("forecaster") or {}
                if fc:
                    print(f"    Forecaster: {fc.get('forecasts_new', 0)} new forecasts, {fc.get('forecasts_used', 0)} used, "
                          f"tokens {fc.get('tokens')}, {fc.get('search_queries', 0)} searches"
                          + (f", error: {fc['error']}" if fc.get("error") else ""))
                    for f in fc.get("failed", []):
                        print(f"      No forecast for {f.get('game') or f['event_id']}: {f['why']}")
                if p["picks"].get("ledger"):
                    lg = p["picks"]["ledger"]
                    print(f"    Ledger: {lg['entries']} entries, chain {'intact' if lg['ok'] else 'BROKEN'}")
        else:
            print(f"  Not pulled {p['sport']} ({p['kind']}): {p.get('error') or p.get('note')}")
    for p in rep.get("props") or []:
        if p.get("stage") == "pickem":
            pk = p["pickem"]
            if pk.get("error"):
                print(f"  Pick'em agent failed: {pk['error']}")
                continue
            print(f"  Pick'em agent: {pk['legs']} PrizePicks legs priced, {pk['passed']} passed the guardrails, "
                  f"{len(pk['logged'])} entries logged; rejected: {pk['rejections']}")
            for e in pk["logged"]:
                print(f"      #{e['seq']} {e['bet']}, +${e['ev_per_100']:.2f} per $100 (hash {e['hash']})")
            for leg in pk.get("best_legs", [])[:3]:
                print(f"      best leg: {leg['pick']} {leg['fair_prob']:.1%} ({leg['books']} books) {leg['rules_failed'] or ''}")
        elif p.get("stage") == "scout":
            pk = p["picks"]
            print(f"  Props agent {p['sport']}: {pk['summary']}; players matched to Kalshi: {pk.get('matching')}")
            for e in pk.get("logged", []):
                print(f"      #{e['seq']} {e['bet']} at {e['venue']} {e['price_american']:+d}, "
                      f"+${e['ev_per_100']:.2f} per $100 (hash {e['hash']})")
        elif p.get("done"):
            print(f"  Props {p['stage']} {p['game']}: {p['players']} player lines, {p['rows']} rows, "
                  f"{p['credits_spent']} credits")
        else:
            print(f"  Props not pulled for {p['event_id']} ({p['stage']}): {p.get('error') or p.get('note')}")
    for s in rep.get("props_skipped") or []:
        print(f"  Props skipped {s['event_id']} ({s['stage']}): {s['why']}")
    if rep.get("prop_grades"):
        print(f"  Prop grades (Kalshi settlements): {rep['prop_grades']['summary']}")
        for g in rep["prop_grades"]["graded"]:
            print(f"      #{g['seq']} {g['bet']}: {g['result']}, ${g['profit']:+.2f}")
    for sport, sc in (rep.get("scores") or {}).items():
        if sport == "gave_up":
            print(f"  Scores: gave up on {sc['games']} games with no final score after {GIVE_UP_HOURS} h")
            continue
        if "asked" in sc:
            print(f"  Scores {sport}: {sc['final']} of {sc['asked']} games final, {sc['credits_spent']} credits")
            if sc.get("referee"):
                print(f"    Referee: {sc['referee']['summary']}")
                for g in sc["referee"]["graded"]:
                    print(f"      #{g['seq']} {g['bet']}: {g['result']}, ${g['profit']:+.2f}")
        else:
            print(f"  Scores {sport}: {sc.get('skipped') or sc.get('error')}")
    for s in rep.get("skipped", []):
        print(f"  Skipped {s['sport']} ({s['kind']}): {s['why']}")
    if not rep.get("pulls") and not rep.get("skipped") and not rep.get("props"):
        print("  No paid pulls due.")
    c = rep.get("credits") or {}
    print(f"  Odds API credits: {c.get('remaining')} left, {c.get('used')} used this month, "
          f"{rep.get('spent_today')} spent today on game lines, {rep.get('props_spent_today', 0)} on props")
    if rep.get("stats"):
        print(f"  Results data for trends: {rep['stats']}")
    if rep.get("cards"):
        print(f"  Cards: {rep['cards']}")
    if rep.get("logic"):
        print(f"  Logic agent sweep: {rep['logic']}")
    if rep.get("baselines"):
        print(f"  Scoreboard baselines rebuilt: {rep['baselines']}")
    if rep.get("props_refit"):
        print(f"  Props picks from before the model fix, re-priced with the fixed model: {rep['props_refit']}")
    if rep.get("uploads_pending"):
        print(f"  Uploads still pending: {rep['uploads_pending']}")


class _Tee:
    """Send output to the console and append it to a UTF-8 log file."""

    def __init__(self, stream, path: str):
        self.stream, self.file = stream, open(path, "a", encoding="utf-8")

    def write(self, s):
        self.file.write(s)
        self.file.flush()
        try:
            self.stream.write(s)
        except UnicodeEncodeError:   # Windows consoles can't print every character
            self.stream.write(s.encode("ascii", "replace").decode())
        return len(s)

    def flush(self):
        self.file.flush()
        self.stream.flush()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Record sportsbook and Kalshi prices.")
    p.add_argument("--dry-run", action="store_true", help="free calls only; show which paid pulls are due")
    p.add_argument("--probe-exchanges", action="store_true", help="one 1-credit call: is Kalshi listed by the Odds API?")
    p.add_argument("--log", help="also append everything to this file (UTF-8)")
    args = p.parse_args(argv)
    original_stdout = sys.stdout
    try:
        return _main(args)
    finally:
        if sys.stdout is not original_stdout:
            sys.stdout.file.close()
            sys.stdout = original_stdout


def _main(args) -> int:
    if args.log:
        from pathlib import Path

        Path(args.log).parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = _Tee(sys.stdout, args.log)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("google_genai", "httpx", "httpx2", "httpcore"):   # two lines per Gemini call otherwise
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if problem := config.env_problem():
        print(problem)
        return 2
    started = time.time()
    try:
        if args.probe_exchanges:
            print(probe_exchanges())
            return 0
        tracing.setup("advantagelab-collector")
        with tracing.span("collector.run", dry_run=args.dry_run) as s:
            rep = run(dry_run=args.dry_run)
            tracing.set(s, paid_pulls=sum(1 for p in rep.get("pulls", []) if p.get("done")),
                        cards=(rep.get("cards") or {}).get("built"))
            tid = tracing.trace_id(s)
        print_report(rep)
        if tid:
            print(f"  Trace: {tid}")
    except odds_api.OddsAPIError as exc:
        print(f"Odds API problem: {exc}")
        return 1
    finally:
        tracing.flush()
    print(f"  Took {time.time() - started:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
