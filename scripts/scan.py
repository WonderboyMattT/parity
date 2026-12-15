"""One-off cross-venue scan of over/under goals markets (Betfair + Smarkets).

Run: uv run python scripts/scan.py
Needs BETFAIR_* in .env. Read-only: prints opportunities, never places bets.
"""

import asyncio
from decimal import Decimal

from parity.config import Settings
from parity.core.ai_match import ClaudeMatcher, resolve_unpaired
from parity.core.matching import KICKOFF_TOLERANCE, same_team
from parity.core.models import Event, VenueMarket
from parity.core.names import NameBook
from parity.core.scanner import Opportunity, pair_markets, scan
from parity.venues.betfair import BetfairAdapter
from parity.venues.smarkets import SmarketsAdapter

SHOW_NEAR_MISSES = 10
SHOW_NAME_MISMATCHES = 15
MIN_SIZE = Decimal("20")  # GBP available on every leg
MIN_ODDS = Decimal("1.2")
MAX_ODDS = Decimal("10")


def name_mismatches(
    markets: list[VenueMarket], pairs: list[tuple[VenueMarket, VenueMarket]], book: NameBook
) -> None:
    """Unpaired games at the same kick-off that share one team: likely naming differences."""
    paired = {(m.venue, m.event.home, m.event.away) for p in pairs for m in p}
    by_venue: dict[str, list[Event]] = {}
    for m in markets:
        if (m.venue, m.event.home, m.event.away) not in paired:
            by_venue.setdefault(m.venue, []).append(m.event)
    venues = list(by_venue)
    if len(venues) < 2:
        return
    b_events = {(e.home, e.away, e.starts_at): e for e in by_venue[venues[1]]}.values()
    hits = []
    for a in {(e.home, e.away, e.starts_at): e for e in by_venue[venues[0]]}.values():
        for b in b_events:
            if abs(a.starts_at - b.starts_at) <= KICKOFF_TOLERANCE and (
                same_team(a.home, b.home, book) or same_team(a.away, b.away, book)
            ):
                hits.append(
                    f"  {venues[0]}: {a.home} v {a.away}  |  {venues[1]}: {b.home} v {b.away}"
                )
    print(f"\nstill unpaired, sharing a team at the same kick-off: {len(hits)}")
    for line in hits[:SHOW_NAME_MISMATCHES]:
        print(line)


def describe(o: Opportunity) -> str:
    legs = " + ".join(
        f"{leg.side} {leg.selection} @ {leg.odds} on {leg.venue} (£{leg.size or 0:.0f} avail)"
        for leg in o.legs
    )
    when = f"{o.event.starts_at:%a %H:%M}"
    game = f"{o.event.home} v {o.event.away} O/U {o.line}"
    return f"{o.profit_pct:+.2f}%  {when} {game}: {legs}"


async def main() -> None:
    settings = Settings()
    venues = [BetfairAdapter.from_settings(settings), SmarketsAdapter.create()]
    book = NameBook.load()
    markets = []
    for venue in venues:
        found = await venue.list_markets()
        print(f"{venue.name}: {len(found)} over/under markets")
        markets.extend(found)

    try:
        matcher = ClaudeMatcher.from_api_key(settings.anthropic_api_key, settings.match_model)
        stats = resolve_unpaired(markets, book, matcher)
        print(
            f"AI name matching: asked {stats.asked}, matched {stats.matched}, "
            f"rejected {stats.rejected}, unsure {stats.unsure} (saved to data/names.json)"
        )
        for game in stats.matched_games:
            print(f"  matched: {game}")
        if matcher.failures:
            print(f"  warning: {len(matcher.failures)} AI calls gave no answer: {matcher.failures}")
    except Exception as exc:  # no key / network: carry on with rules only
        print(f"AI name matching skipped: {type(exc).__name__}: {exc}")

    pairs = pair_markets(markets, book)
    games = {(a.event.home, a.event.away) for a, _ in pairs}
    by_rules = {(a.event.home, a.event.away) for a, _ in pair_markets(markets)}
    print(
        f"paired {len(pairs)} markets across {len(games)} games "
        f"({len(by_rules)} by name rules, {len(games - by_rules)} via learned names)"
    )

    quotes = []
    for venue in venues:
        ids = [m.venue_market_id for m in markets if m.venue == venue.name]
        paired_ids = {m.venue_market_id for p in pairs for m in p if m.venue == venue.name}
        quotes.extend(await venue.get_quotes([i for i in ids if i in paired_ids]))

    name_mismatches(markets, pairs, book)

    for venue in venues:
        skipped = getattr(venue, "skipped_batches", 0)
        if skipped:
            print(f"warning: {venue.name} rate-limited, skipped {skipped} price batches")

    results = scan(
        markets, quotes, min_size=MIN_SIZE, min_odds=MIN_ODDS, max_odds=MAX_ODDS, known=book
    )
    arbs = [o for o in results if o.profit_pct > 0]
    print(f"\n{len(arbs)} arbs after commission (legs >= £{MIN_SIZE}, odds {MIN_ODDS}-{MAX_ODDS})")
    for o in arbs:
        print(describe(o))
    print(f"\nclosest {SHOW_NEAR_MISSES} non-arbs")
    for o in [o for o in results if o.profit_pct <= 0][:SHOW_NEAR_MISSES]:
        print(describe(o))


if __name__ == "__main__":
    asyncio.run(main())
