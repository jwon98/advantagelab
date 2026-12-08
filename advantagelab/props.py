"""Player props: fair chances for any line of a player's stat, from the sportsbooks' over/under prices.

Kalshi lists a ladder for each player and stat ("Jayson Tatum: 25+ points", "30+", ...), which is the same
trade as Over 24.5, Over 29.5, ... Most sportsbooks list one over/under per player (25.5), and a few (Bovada)
list a ladder of lines. To price any rung:

  1. Width (sd): how spread out the stat is. Fitted per player from a sportsbook ladder (one book with 3+
     lines): with p(L) the no-vig chance of Over L, L = mu + sd * z(1 - p(L)) is a straight line, and its
     slope is sd. A player without a ladder borrows the width of the players that have one in the same pull
     and stat, scaled by the square root of his center (sd = k * sqrt(center)), as counts spread. Scaling in
     proportion to the center made low-count players far too narrow: on the first live pull (Dec 5) it put
     Kevin Huerter under 3.5 assists at 76% when Bovada's own 3.5 line said 65% (evals/hillclimb.md, round 6). With
     no ladder at all, an assumed ratio, and the card says so.
  2. Center (mu): each book's main line (its line closest to an even chance) gives mu_b = L_b - sd * z(1 - p_b).
     The center is their average, so each book counts once, Pinnacle included.
  3. Any line x: P(stat > x) = 1 - Phi((x - mu) / sd).
When at least MIN_DIRECT books price a line exactly, their average no-vig chance is used instead of the model.
When one or two books price it and the model disagrees with them by more than MAX_DISAGREE, the line gets no
fair chance: the model is the likelier one to be wrong.
The model only fills in between the lines the books price (plus a quarter of a width on each side). Far
from those lines a normal curve is a guess: real stats have long tails (one long catch, a blowout), and a
first real run priced "under 50 receiving yards" at 100%. Rungs outside the range get no fair chance at all.

Player names are matched across venues by code (named entity matching): accents, punctuation and suffixes
like "Jr." are ignored, then a unique last name with the same first initial is accepted. Anything else is
left unmatched and counted, never guessed.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from statistics import NormalDist, mean, median

from advantagelab import config, oddsmath
from advantagelab.candidates import PROP_STATS, bet_key, is_prop

N = NormalDist()
NOT_IN_CONSENSUS = frozenset({"kalshi"}) | config.DFS_BOOKS   # PrizePicks: a placeholder price, never a real one
MIN_LADDER_LINES = 3      # lines at one book needed to fit a player's width
MIN_DIRECT = 3            # books pricing the exact line needed to skip the model
REACH = 0.25              # the model prices lines up to this many widths outside the books' own lines
MAX_DISAGREE = 0.05       # the most the model may differ from a book that prices the exact line
# Width / center when no player in the pull has a ladder for the stat. Rough values, labeled "assumed" on cards.
DEFAULT_RATIO = {
    "player_points": 0.30, "player_rebounds": 0.40, "player_assists": 0.45, "player_threes": 0.60,
    "player_points_rebounds_assists": 0.25, "player_rush_yds": 0.45, "player_reception_yds": 0.55,
    "player_pass_yds": 0.25, "player_receptions": 0.40,
}


# --- names ---------------------------------------------------------------------------------------------------

_SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv|v)\b")


def norm_name(name: str | None) -> str:
    """'Luka Dončić Jr.' → 'luka doncic'. Accents, punctuation, suffixes and extra spaces removed."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[.'’`\-]", " ", s)
    s = _SUFFIX.sub(" ", s)
    return " ".join(s.split())


def match_name(name: str, candidates: set[str] | list[str]) -> str | None:
    """The one candidate that is the same player, or None. Exact (normalized) first, then a unique
    last name with the same first initial (e.g. 'Cam Johnson' vs 'Cameron Johnson')."""
    target = norm_name(name)
    if not target:
        return None
    by_norm = defaultdict(list)
    for c in candidates:
        by_norm[norm_name(c)].append(c)
    if len(by_norm.get(target, [])) == 1:
        return by_norm[target][0]
    parts = target.split()
    if len(parts) < 2:
        return None
    hits = [c for n, cs in by_norm.items() for c in cs
            if n.split() and n.split()[-1] == parts[-1] and n[0] == target[0]]
    return hits[0] if len(hits) == 1 else None


# --- the model -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PropFit:
    sport: str
    event_id: str
    market: str
    player: str
    mu: float
    sd: float
    books: tuple[str, ...]          # sportsbooks behind the center
    sd_source: str                  # how the width was found, in plain words
    main_line: float                # the most common main line (for the card's words)
    lo: float = 0.0                 # lowest and highest line any book prices for this player and stat
    hi: float = 0.0

    def covers(self, x: float) -> bool:
        """Whether the model may price line x: inside the books' own lines, give or take REACH widths."""
        return self.lo - REACH * self.sd <= x <= self.hi + REACH * self.sd


def group_props(rows: list[dict]) -> tuple[dict[tuple, dict[str, dict[float, float]]], dict[tuple, str]]:
    """((event, market, player) → book → line → no-vig chance of Over, (event, market, player) → sport).
    Sportsbooks only, and a line counts only when the book prices both sides."""
    raw: dict[tuple, dict[str, dict[float, dict[str, float]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    sports: dict[tuple, str] = {}
    for r in rows:
        if (not is_prop(r.get("market")) or r.get("book") in NOT_IN_CONSENSUS or not r.get("player")
                or r.get("point") is None or r.get("side") not in ("Over", "Under")):
            continue
        key = (r["event_id"], r["market"], r["player"])
        raw[key][r["book"]][float(r["point"])][r["side"]] = r["price_decimal"]
        sports[key] = r.get("sport")
    out: dict[tuple, dict[str, dict[float, float]]] = {}
    for key, books in raw.items():
        per_book = {}
        for book, lines in books.items():
            probs = {}
            for line, sides in lines.items():
                if len(sides) == 2:
                    over, _under = oddsmath.no_vig_probs([sides["Over"], sides["Under"]])
                    probs[line] = over
            if probs:
                per_book[book] = probs
        if per_book:
            out[key] = per_book
    return out, sports


def fit_sd(lines: dict[float, float]) -> float | None:
    """Width from one book's ladder: least squares of L on z(1 - p). None if it can't be fitted."""
    pts = [(line, N.inv_cdf(1 - p)) for line, p in lines.items() if 0.02 < p < 0.98]
    if len(pts) < MIN_LADDER_LINES:
        return None
    zs = [z for _, z in pts]
    ls = [line for line, _ in pts]
    zbar, lbar = mean(zs), mean(ls)
    var = sum((z - zbar) ** 2 for z in zs)
    if var <= 0:
        return None
    slope = sum((z - zbar) * (line - lbar) for line, z in pts) / var
    return slope if slope > 0 else None


def _main(lines: dict[float, float]) -> tuple[float, float]:
    """A book's main line: the one closest to an even chance."""
    line = min(lines, key=lambda x: (abs(lines[x] - 0.5), x))
    return line, lines[line]


def fits(rows: list[dict]) -> dict[tuple, PropFit]:
    """(event_id, market, player) → the model for that player's stat, from sportsbook rows."""
    groups, sports = group_props(rows)
    ladder_sd: dict[tuple, tuple[float, list[str]]] = {}
    for key, books in groups.items():
        fitted = [(fit_sd(lines), b) for b, lines in books.items() if len(lines) >= MIN_LADDER_LINES]
        fitted = [(sd, b) for sd, b in fitted if sd]
        if fitted:
            ladder_sd[key] = (median(sd for sd, _ in fitted), sorted(b for _, b in fitted))
    # typical width per square root of the center, per stat, from the players with a ladder
    ratios: dict[str, list[float]] = defaultdict(list)
    for key, (sd, _b) in ladder_sd.items():
        center = mean(_main(lines)[0] for lines in groups[key].values())
        if center > 0:
            ratios[key[1]].append(sd / center ** 0.5)
    out = {}
    for key, books in groups.items():
        _event, market, player = key
        mains = {b: _main(lines) for b, lines in books.items()}
        center0 = mean(line for line, _p in mains.values())
        if key in ladder_sd:
            sd, ladder_books = ladder_sd[key]
            names = ", ".join(ladder_books)
            source = f"fitted to the ladder of lines at {names}"
        elif ratios.get(market) and center0 > 0:
            k = median(ratios[market])
            sd = k * center0 ** 0.5
            source = (f"the typical spread for {PROP_STATS[market]} in this price check "
                      f"({len(ratios[market])} players with a ladder of lines), scaled to this player's average")
        elif center0 > 0:
            sd = DEFAULT_RATIO.get(market, 0.4) * center0
            source = "assumed (no ladder of lines to measure it from in this price check)"
        else:
            continue
        if sd <= 0:
            continue
        mu = mean(line - sd * N.inv_cdf(1 - p) for line, p in mains.values())
        common = max({line for line, _ in mains.values()},
                     key=lambda x: (sum(1 for l2, _ in mains.values() if l2 == x), -abs(x - center0)))
        all_lines = [line for lines in books.values() for line in lines]
        out[key] = PropFit(sports.get(key) or "", key[0], market, player, mu, sd, tuple(sorted(books)), source, common,
                           min(all_lines), max(all_lines))
    return out


def model_over(fit: PropFit, x: float) -> float:
    return 1 - N.cdf((x - fit.mu) / fit.sd)


def describe(fit: PropFit) -> str:
    stat = PROP_STATS.get(fit.market, fit.market)
    return (f"Fewer than {MIN_DIRECT} sportsbooks offer this exact line, so the fair chance comes from a model: "
            f"{fit.player}'s {stat} are treated as normally spread around {fit.mu:.1f} (from {len(fit.books)} "
            f"books' main lines, most at {fit.main_line:g}), with a width of {fit.sd:.1f}, {fit.sd_source}. "
            f"The model only prices lines near the ones the books offer ({fit.lo:g} to {fit.hi:g}).")


DIRECT_NOTE = ("Fair chance = average no-vig chance at the sportsbooks that offer this exact line "
               "(each book's margin removed).")


def fairs(rows: list[dict]) -> dict[str, dict]:
    """bet_key → {fair, source, books, note, fit} for every prop row (sportsbook lines and Kalshi rungs).
    Exact-line consensus when MIN_DIRECT books price the line, else the model."""
    groups, _sports = group_props(rows)
    fs = fits(rows)
    out: dict[str, dict] = {}
    for r in rows:
        if not is_prop(r.get("market")) or not r.get("player") or r.get("point") is None:
            continue
        key3 = (r["event_id"], r["market"], r["player"])
        x = float(r["point"])
        k = bet_key(r["event_id"], r["market"], r["side"], r["point"], r["player"])
        if k in out:
            continue
        exact = {b: lines[x] for b, lines in (groups.get(key3) or {}).items() if x in lines}
        if len(exact) >= MIN_DIRECT:
            over = mean(exact.values())
            info = {"source": "consensus", "books": sorted(exact), "note": DIRECT_NOTE, "fit": fs.get(key3)}
        elif key3 in fs and fs[key3].covers(x):
            fit = fs[key3]
            over = model_over(fit, x)
            if exact and abs(over - mean(exact.values())) > MAX_DISAGREE:
                continue
            info = {"source": "model", "books": list(fit.books), "note": describe(fit), "fit": fit}
        else:
            continue
        out[k] = {**info, "fair": over if r["side"] == "Over" else 1 - over}
    return out
