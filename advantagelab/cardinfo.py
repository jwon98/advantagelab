"""The back of a feed card: everything we know about one bet, gathered by code when the card is flipped.

  team_form     both teams this season from the results table (stats.team_rows): record, home or road record,
                average margin and its league rank, points for and against, the last five games, rest days,
                against-the-spread and over/under records (NFL, where closing lines are in the data), and the
                head-to-head games since last season.
  player_lines  for a player prop: every line each sportsbook offers for that player and stat with its no-vig
                chance of the over, Kalshi's ladder and PrizePicks' line, and the props model's curve (the chance
                of the over at each line) when the fair chance comes from the model.
  forecast      the Forecaster's logged view of the game, with its injury news from a web search, if it has one.

The agents' write-up, the price history and the prices at the user's books are already on the card. Nothing
here calls a language model or a paid API: it reads the results table, the newest prices, and the ledger.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from zoneinfo import ZoneInfo

from advantagelab import config, oddsmath, props, stats
from advantagelab.candidates import PROP_STATS, is_prop
from advantagelab.timeutil import parse

ET = ZoneInfo("America/New_York")
LAST_N = 5


def _record(rows: list[dict]) -> dict:
    w = sum(1 for r in rows if r["won"] == 1)
    l = sum(1 for r in rows if r["won"] == 0)
    t = sum(1 for r in rows if r["won"] is None)
    return {"w": w, "l": l, "t": t, "n": len(rows)}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 1) if xs else None


def _team(rows: list[dict], team: str, home: bool, day: date, ranks: dict[str, int], n_teams: int,
          sport: str) -> dict | None:
    mine = sorted((r for r in rows if r["team"] == team), key=lambda r: r["game_date"])
    if not mine:
        return None
    venue = [r for r in mine if r["is_home"] == home and not r["neutral"]]
    last = list(reversed(mine[-LAST_N:]))
    streak_kind, streak = None, 0
    for r in reversed(mine):
        kind = "W" if r["won"] == 1 else "L" if r["won"] == 0 else "T"
        if streak_kind in (None, kind):
            streak_kind, streak = kind, streak + 1
        else:
            break
    out = {
        "team": team, "home": home, "record": _record(mine), "venue_record": _record(venue),
        "venue": "at home" if home else "on the road",
        "avg_margin": _avg([r["margin"] for r in mine]), "points_for": _avg([r["points_for"] for r in mine]),
        "points_against": _avg([r["points_against"] for r in mine]),
        "margin_rank": ranks.get(team), "teams": n_teams,
        "streak": f"{streak_kind}{streak}" if streak_kind else None,
        "rest_days": (day - date.fromisoformat(mine[-1]["game_date"])).days,
        "last": [{"date": r["game_date"], "opponent": r["opponent"], "home": r["is_home"], "pf": r["points_for"],
                  "pa": r["points_against"], "result": "W" if r["won"] == 1 else "L" if r["won"] == 0 else "T"}
                 for r in last],
    }
    if sport == "americanfootball_nfl":
        ats = [r["ats"] for r in mine if r["ats"]]
        ou = [r["ou"] for r in mine if r["ou"]]
        out["ats"] = {"cover": ats.count("cover"), "miss": ats.count("miss"), "push": ats.count("push"), "n": len(ats)}
        out["ou"] = {"over": ou.count("over"), "under": ou.count("under"), "push": ou.count("push"), "n": len(ou)}
    return out


def team_form(sport: str, home: str, away: str, commence_time: str, games: list[dict] | None = None) -> dict | None:
    """Both teams' season so far, before the game's day (US Eastern). None if the results table has neither."""
    if games is None:
        games = (stats.load_doc(sport) or {}).get("games", [])
    day = parse(commence_time).astimezone(ET).date()
    season = stats.current_season(sport, day)
    rows = [r for r in stats.team_rows([g for g in games if g.get("sport", sport) == sport])
            if r["season"] == season and not r["playoff"] and r["game_date"] < day.isoformat()]
    margins = defaultdict(list)
    for r in rows:
        margins[r["team"]].append(r["margin"])
    order = sorted(margins, key=lambda t: -sum(margins[t]) / len(margins[t]))
    ranks = {t: i + 1 for i, t in enumerate(order)}
    teams = [_team(rows, away, False, day, ranks, len(order), sport), _team(rows, home, True, day, ranks, len(order), sport)]
    if not any(teams):
        return None
    h2h_rows = [r for r in stats.team_rows([g for g in games if g.get("sport", sport) == sport])
                if r["team"] == home and r["opponent"] == away and r["season"] >= season - 1
                and r["game_date"] < day.isoformat()]
    h2h = [{"date": r["game_date"], "home_team": home if r["is_home"] else away, "winner":
            home if r["won"] == 1 else away if r["won"] == 0 else None,
            "score": f"{max(r['points_for'], r['points_against'])}-{min(r['points_for'], r['points_against'])}"}
           for r in sorted(h2h_rows, key=lambda r: r["game_date"], reverse=True)[:4]]
    return {"season": season, "teams": teams, "h2h": h2h, "games_in_table": len(rows) // 2}


def player_lines(rows: list[dict], event_id: str, market: str, player: str, point: float | None, side: str | None,
                 prop_fairs: dict[str, dict] | None = None) -> dict | None:
    """Every line for one player and stat: each sportsbook's (with its no-vig chance of the over), Kalshi's rungs,
    PrizePicks' line, and the props model's curve. `rows`: the quote book's rows."""
    mine = [r for r in rows if r.get("event_id") == event_id and r.get("market") == market
            and r.get("player") == player and r.get("point") is not None]
    if not mine:
        return None
    by_book: dict[str, dict[float, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    for r in mine:
        by_book[r["book"]][float(r["point"])][r["side"]] = r
    books, kalshi, prizepicks = [], [], None
    for book, lines in by_book.items():
        name = config.BOOK_NAMES.get(book, book)
        for x, sides in sorted(lines.items()):
            if book in config.DFS_BOOKS:
                prizepicks = x
                continue
            over, under = sides.get("Over"), sides.get("Under")
            if book == "kalshi":
                kalshi.append({"point": x, "over_american": over and over["price_american"],
                               "under_american": under and under["price_american"]})
                continue
            fair = (oddsmath.no_vig_probs([over["price_decimal"], under["price_decimal"]])[0]
                    if over and under else None)
            books.append({"book": book, "name": name, "point": x, "over_american": over and over["price_american"],
                          "under_american": under and under["price_american"], "over_fair": fair})
    books.sort(key=lambda b: (b["point"], b["name"]))
    fit = props.fits([r for r in mine if r["book"] not in props.NOT_IN_CONSENSUS]).get((event_id, market, player))
    curve = None
    if fit:
        lo, hi = fit.lo - props.REACH * fit.sd, fit.hi + props.REACH * fit.sd
        steps = 24
        curve = {"mu": round(fit.mu, 2), "sd": round(fit.sd, 2), "lo": fit.lo, "hi": fit.hi,
                 "width_from": fit.sd_source, "books": list(fit.books),
                 "points": [{"x": round(lo + i * (hi - lo) / steps, 2),
                             "over": round(props.model_over(fit, lo + i * (hi - lo) / steps), 4)} for i in range(steps + 1)]}
    fair = None
    if point is not None and side:
        from advantagelab.candidates import bet_key

        info = (prop_fairs or {}).get(bet_key(event_id, market, side, point, player))
        fair = info and {"fair": info["fair"], "source": info["source"], "n_books": len(info["books"])}
    return {"player": player, "stat": PROP_STATS.get(market, market), "point": point, "side": side,
            "books": books, "kalshi": sorted(kalshi, key=lambda k: k["point"]), "prizepicks": prizepicks,
            "model": curve, "fair": fair}


def card_info(book, entries: list[dict], results: dict, event_id: str, market: str, side: str | None,
              point: float | None, player: str | None) -> dict:
    """What the back of the card shows. `book`: quotes.QuoteBook. `entries`: the ledger (for the forecast)."""
    from advantagelab import forecaster

    game = next((r for r in book.rows if r.get("event_id") == event_id), None)
    fc = forecaster.stored(entries).get(event_id)
    if game is None and fc:
        game = fc
    if game is None:
        return {"event_id": event_id, "form": None, "player": None, "forecast": None}
    form = team_form(game["sport"], game["home_team"], game["away_team"], game["commence_time"])
    player_info = (player_lines(book.rows, event_id, market, player, point, side, book.prop_fairs)
                   if is_prop(market) and player else None)
    return {"event_id": event_id, "sport": game["sport"], "home_team": game["home_team"], "away_team": game["away_team"],
            "commence_time": game["commence_time"], "form": form, "player": player_info,
            "forecast": forecaster.public(fc, results.get(event_id)) if fc else None}
