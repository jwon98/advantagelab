"""Props Scout: Kalshi's player-prop ladders against the sportsbooks' over/under lines.

Practitioners often say player props are "softer" (priced less carefully) than game lines. That claim is
weak evidence, so this scout tests it rather than assuming it. For every Kalshi rung ("Jayson Tatum: 25+
points" = Over 24.5), the fair chance comes from the sportsbooks: their average no-vig chance when at least
three books price that exact line, otherwise the props model (advantagelab/props.py: a normal spread around
the books' main lines, with a width fitted from the books' own ladders). When Kalshi's price, fee included,
pays more than that chance is worth, it's a candidate.

Picks are made on Kalshi only. Kalshi settles each contract itself, so the referee can grade it without a
box score (we have no free player-stat source for every game), and Kalshi's own closing price gives the CLV.
Like the Market Scout, it only buys the side priced at 50 cents or more (the research on Kalshi's longshot
bias), and the Risk Manager keeps one pick per player and stat, because rungs of one ladder move together.
"""

from __future__ import annotations

from advantagelab import config, oddsmath, props
from advantagelab.candidates import Candidate, describe_bet, is_prop, make_id

VENUE = "kalshi"


def scout(rows: list[dict]) -> list[Candidate]:
    """`rows`: sportsbook prop rows from one pull plus the matched Kalshi prop rows."""
    fairs = props.fairs(rows)
    out = []
    for r in rows:
        if r.get("book") != VENUE or not is_prop(r.get("market")) or not r.get("player"):
            continue
        if (r.get("venue_ref") or {}).get("ask", 0) < config.MARKET_MIN_PRICE:
            continue                                   # the longshot side: never bought
        key = props.bet_key(r["event_id"], r["market"], r["side"], r["point"], r["player"])
        info = fairs.get(key)
        if not info or not 0 < info["fair"] < 1:
            continue
        price = r["price_decimal"]
        ev = oddsmath.ev_per_100(info["fair"], price)
        if ev <= 0:
            continue
        fit = info.get("fit")
        ref = {**(r.get("venue_ref") or {}), "fair_source": info["source"]}
        if fit:
            ref.update(model_mu=round(fit.mu, 3), model_sd=round(fit.sd, 3), model_line=fit.main_line)
        out.append(Candidate(
            candidate_id=make_id("props", r["event_id"], r["market"], r["player"], r["side"], r["point"], r["ts"]),
            scout="props", sport=r["sport"], event_id=r["event_id"], commence_time=r["commence_time"],
            home_team=r["home_team"], away_team=r["away_team"], market=r["market"], side=r["side"],
            point=r["point"], player=r["player"], bet=describe_bet(r["market"], r["side"], r["point"], r["player"]),
            venue=VENUE, price_decimal=price, price_american=int(r["price_american"]), priced_at=r["ts"],
            price_updated_at=r.get("market_last_update"), fair_prob=info["fair"],
            implied_prob=oddsmath.implied_prob(price), edge=ev / 100, ev_per_100=ev,
            consensus_books=list(info["books"]), sharp_prob=None, method=info["note"],
            liquidity=r.get("liquidity"), venue_ref=ref,
        ))
    return out
