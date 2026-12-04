"""Market Scout: Kalshi's ladder rungs that no sportsbook prices, and the longshot bias.

Research basis (Bürgi, Deng & Whelan, "Makers and Takers"): on Kalshi, contracts at 10 cents or less lose
over 60% of the money put in, and contracts above 70 cents earn small positive returns after fees. Kalshi
lists a whole ladder of spread and total lines for each game. The far rungs are those cheap longshots, and
the other side of each one is the expensive favorite.

The sportsbooks only price the main line, so the Price Scout can't compare these rungs. This scout prices
every rung with the ladder model (advantagelab/ladder.py: a normal distribution around the books' main
line) and reports the ones where Kalshi's price, fee included, pays more than the model's fair chance is
worth. Lines the sportsbooks price directly are left to the Price Scout.

It only buys the expensive side, at 50 cents or more (MARKET_MIN_PRICE): the cheap side is the longshot
the research says loses money, and the paper found the positive returns among contracts bought at 50 cents
and up. A model that calls a 6-cent contract a bargain is more likely wrong in its tails than right.

Rungs of one ladder are strongly linked (if +3.5 is underpriced, +4.5 usually is too), so the Risk Manager
keeps only the best rung per game and bet type from this scout.
"""

from __future__ import annotations

from advantagelab import config, ladder, oddsmath
from advantagelab.candidates import Candidate, bet_key, describe_bet, make_id

VENUE = "kalshi"


def scout(rows: list[dict]) -> list[Candidate]:
    """`rows`: one sportsbook pull plus the Kalshi venue rows for the same games."""
    direct = {bet_key(r["event_id"], r["market"], r["side"], r.get("point"))
              for (_e, _m, _l), books in ladder.group_lines(rows).items()
              for b, sides in books.items() if b not in ladder.NOT_IN_CONSENSUS
              for r in sides.values()}
    fairs = ladder.model_fairs(rows, skip=direct)
    out = []
    for r in rows:
        if r["book"] != VENUE or r.get("market") not in ("spreads", "totals"):
            continue
        key = bet_key(r["event_id"], r["market"], r["side"], r.get("point"))
        if key not in fairs:
            continue
        if (r.get("venue_ref") or {}).get("ask", 0) < config.MARKET_MIN_PRICE:
            continue                                     # the longshot side: never bought by this scout
        fair, center = fairs[key]
        if not 0 < fair < 1:
            continue
        price = r["price_decimal"]
        ev = oddsmath.ev_per_100(fair, price)
        if ev <= 0:
            continue
        point = r.get("point")
        out.append(Candidate(
            candidate_id=make_id("market", r["event_id"], r["market"], r["side"], point, r["ts"]),
            scout="market", sport=r["sport"], event_id=r["event_id"], commence_time=r["commence_time"],
            home_team=r["home_team"], away_team=r["away_team"], market=r["market"], side=r["side"], point=point,
            bet=describe_bet(r["market"], r["side"], point), venue=VENUE, price_decimal=price,
            price_american=int(r["price_american"]), priced_at=r["ts"], price_updated_at=r.get("market_last_update"),
            fair_prob=fair, implied_prob=oddsmath.implied_prob(price), edge=ev / 100, ev_per_100=ev,
            consensus_books=list(center.books), sharp_prob=None, method=ladder.describe(center),
            liquidity=r.get("liquidity"), venue_ref={**(r.get("venue_ref") or {}), "fair_source": "model",
                                                     "model_line": center.line, "model_sd": center.sd},
        ))
    return out
