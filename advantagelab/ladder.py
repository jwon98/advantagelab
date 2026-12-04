"""Fair chances for lines no sportsbook offers (Kalshi's spread and total ladders), from the books' main line.

Kalshi lists a ladder of lines for each game ("Atlanta wins by over 1.5", "... over 3.5", ... "over 25.5"),
but the sportsbooks we pull only price the main line. To price the other rungs, we assume the final margin
(or total) is normally distributed around a center, the standard model for point spreads:

  1. Center: from the sportsbook consensus at the main line (the line most books offer). If the books give
     the home team a fair chance p of covering line L, the center is mu = -L + sd * z(p) for the margin.
  2. Width (sd): how far results land from the closing line. Measured for the NFL on nflverse games since
     2020 (1,873 games): 12.6 points for the margin, 13.1 for the total. For the NBA we have no historical
     lines yet, so we assume 12 and 18 (typical published values) and say so.
  3. Any rung: P(home margin > x) = 1 - Phi((x - mu) / sd), the same for totals.

At the main line itself the model gives back the consensus exactly, so it only adds information away
from it. Lines are treated as continuous: Kalshi's rungs are all half points, so they can't push.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import NormalDist, mean

from advantagelab import oddsmath
from advantagelab.candidates import bet_key as make_bet_key
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines

N = NormalDist()

# Width of results around the closing line, in points.
SD = {
    "americanfootball_nfl": {"spreads": 12.6, "totals": 13.1},   # measured: nflverse 2020-2026, 1,873 games
    "basketball_nba": {"spreads": 12.0, "totals": 18.0},         # assumed (no NBA closing lines in our data yet)
}
SD_SOURCE = {
    "americanfootball_nfl": "measured on 1,873 NFL games since 2020 (nflverse closing lines and results)",
    "basketball_nba": "assumed from typical published values, not yet measured on our own data",
}
MIN_BOOKS = 2


@dataclass(frozen=True)
class Center:
    sport: str
    event_id: str
    market: str                 # spreads or totals
    line: float                 # main line: home team's point for spreads, the total for totals
    prob: float                 # consensus fair chance at the main line (home covers, or Over)
    books: tuple[str, ...]      # the sportsbooks behind it
    mu: float                   # center of the home margin, or of the total
    sd: float
    home_team: str


def centers(rows: list[dict]) -> dict[tuple[str, str], Center]:
    """(event_id, market) → the model's center, from sportsbook rows (Kalshi and friends never count)."""
    out: dict[tuple[str, str], Center] = {}
    for (event_id, market, line), books in group_lines([r for r in rows if r["book"] not in NOT_IN_CONSENSUS]).items():
        if market not in ("spreads", "totals") or len(books) < MIN_BOOKS:
            continue
        any_row = next(iter(next(iter(books.values())).values()))
        sd = SD.get(any_row["sport"], {}).get(market)
        if sd is None:
            continue
        key_side = any_row["home_team"] if market == "spreads" else "Over"
        probs = []
        for sides in books.values():
            names = sorted(sides)
            nv = dict(zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])))
            probs.append(nv[key_side])
        p = mean(probs)
        cur = out.get((event_id, market))
        # the main line: most books, then the line closest to a coin flip
        if cur and (len(books), -abs(p - 0.5)) <= (len(cur.books), -abs(cur.prob - 0.5)):
            continue
        mu = (-line if market == "spreads" else line) + sd * N.inv_cdf(p)
        out[(event_id, market)] = Center(any_row["sport"], event_id, market, line, p, tuple(sorted(books)),
                                         mu, sd, any_row["home_team"])
    return out


def fair(center: Center, side: str, point: float) -> float:
    """Fair chance that `side` wins at `point` (spread: the side's own point, e.g. -3.5; total: the line)."""
    if center.market == "spreads":
        home_point = point if side == center.home_team else -point
        home_covers = 1 - N.cdf((-home_point - center.mu) / center.sd)
        return home_covers if side == center.home_team else 1 - home_covers
    over = 1 - N.cdf((point - center.mu) / center.sd)
    return over if side == "Over" else 1 - over


def model_fairs(rows: list[dict], skip: set[str] | None = None) -> dict[str, tuple[float, Center]]:
    """bet_key → (fair chance, center) for every spread and total row, except bet_keys in `skip`
    (lines the sportsbooks price directly, which keep their consensus)."""
    cs = centers(rows)
    out = {}
    for r in rows:
        if r.get("market") not in ("spreads", "totals") or r.get("point") is None:
            continue
        c = cs.get((r["event_id"], r["market"]))
        key = make_bet_key(r["event_id"], r["market"], r["side"], r["point"])
        if c is None or key in out or (skip and key in skip):
            continue
        out[key] = (fair(c, r["side"], r["point"]), c)
    return out


def describe(center: Center) -> str:
    """How a model fair chance was made, in plain words (for the card's details and the pick's method)."""
    what = "final margin" if center.market == "spreads" else "total points"
    main = (f"{center.home_team} {center.line:+g}" if center.market == "spreads" else f"total {center.line:g}")
    return (f"No sportsbook offers this line, so the fair chance comes from a model: the {what} is treated as "
            f"normally spread around the sportsbooks' main line ({main}, {len(center.books)} books), with a "
            f"width of {center.sd:g} points, {SD_SOURCE.get(center.sport, 'assumed')}.")
