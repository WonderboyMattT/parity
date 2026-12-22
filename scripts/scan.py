"""One-off cross-venue scan of two-way markets (venues from VENUES in .env).

Run: uv run python scripts/scan.py
Needs credentials in .env for each venue in VENUES. Read-only: never places bets.
"""

import asyncio
from itertools import combinations
from pathlib import Path

from parity.config import Settings
from parity.core.ai_match import ClaudeMatcher
from parity.core.labels import market_label, selection_label
from parity.core.matching import KICKOFF_TOLERANCE, same_team
from parity.core.models import Event
from parity.core.names import NameBook
from parity.core.scanner import Opportunity, pair_markets
from parity.runner import Scanner, ScanResult, ScanSettings
from parity.scope import load_competitions
from parity.venues.betfair import BetfairAdapter
from parity.venues.matchbook import MatchbookAdapter
from parity.venues.smarkets import SmarketsAdapter

SHOW_NEAR_MISSES = 10
SHOW_NAME_MISMATCHES = 15


def pick(o: Opportunity, selection: str) -> str:
    return selection_label(selection, o.market_type, o.line, o.event.home, o.event.away)


def describe(o: Opportunity) -> str:
    legs = " + ".join(
        f"{leg.side} {pick(o, leg.selection)} @ {leg.odds} on {leg.venue}"
        f" (£{leg.size or 0:.0f} avail)"
        for leg in o.legs
    )
    when = f"{o.event.starts_at:%a %H:%M}"
    game = f"{o.event.home} v {o.event.away} {market_label(o.market_type, o.line)}"
    worth = ""
    if o.depth is not None and o.depth.outlay > 0:
        worth = f"  [worth £{o.depth.profit:.2f} on £{o.depth.outlay:.0f} across the books]"
    flag = f"  LIKELY STALE ({o.stale})" if o.stale else ""
    return f"{o.profit_pct:+.2f}%  {when} {game}: {legs}{worth}{flag}"


def name_mismatches(scanner: Scanner) -> list[str]:
    """Unpaired games at the same kick-off that share one team: likely naming differences."""
    markets, book = scanner.markets, scanner.book
    paired = {(m.venue, m.event.home, m.event.away) for p in pair_markets(markets, book) for m in p}
    by_venue: dict[str, dict[tuple[str, str], Event]] = {}
    for m in markets:
        if (m.venue, m.event.home, m.event.away) not in paired:
            by_venue.setdefault(m.venue, {})[(m.event.home, m.event.away)] = m.event
    hits = []
    for va, vb in combinations(sorted(by_venue), 2):
        for a in by_venue[va].values():
            for b in by_venue[vb].values():
                if abs(a.starts_at - b.starts_at) <= KICKOFF_TOLERANCE and (
                    same_team(a.home, b.home, book) or same_team(a.away, b.away, book)
                ):
                    hits.append(f"  {va}: {a.home} v {a.away}  |  {vb}: {b.home} v {b.away}")
    return hits


def report(result: ScanResult, scanner: Scanner) -> None:
    for venue, count in result.market_counts.items():
        print(f"{venue}: {count} markets")
    s = scanner.settings
    if s.competitions or s.min_matched > 0:
        print(
            f"scope: {len(s.competitions) or 'all'} competitions"
            f" (config/competitions.txt), Betfair traded >= £{s.min_matched}"
        )
    if scanner.ai_error:
        print(f"AI name matching skipped: {scanner.ai_error}")
    elif result.ai is not None:
        ai = result.ai
        print(
            f"AI name matching: asked {ai.asked}, matched {ai.matched}, "
            f"rejected {ai.rejected}, unsure {ai.unsure} (saved to data/names.json)"
        )
        for game in ai.matched_games:
            print(f"  matched: {game}")
    print(
        f"paired {result.paired_markets} markets across {result.paired_games} games "
        f"({result.paired_games - result.learned_games} by name rules, "
        f"{result.learned_games} via learned names)"
    )
    for venue, skipped in result.skipped_batches.items():
        print(f"warning: {venue} rate-limited, skipped {skipped} price batches")

    hits = name_mismatches(scanner)
    print(f"\nstill unpaired, sharing a team at the same kick-off: {len(hits)}")
    for line in hits[:SHOW_NAME_MISMATCHES]:
        print(line)

    s = scanner.settings
    print(
        f"\n{len(result.arbs)} arbs after commission "
        f"(legs >= £{s.min_size}, odds {s.min_odds}-{s.max_odds})"
    )
    for o in result.arbs:
        print(describe(o))
    print(f"\nclosest {SHOW_NEAR_MISSES} non-arbs")
    for o in [o for o in result.opportunities if o.profit_pct <= 0][:SHOW_NEAR_MISSES]:
        print(describe(o))


def build_venues(settings: Settings) -> list[object]:
    wanted = [v.strip().lower() for v in settings.venues.split(",") if v.strip()]
    builders = {
        "betfair": lambda: BetfairAdapter.from_settings(settings),
        "smarkets": lambda: SmarketsAdapter.create(
            settings.sport_list(), settings.smarkets_pause, settings.smarkets_batch
        ),
        "matchbook": lambda: MatchbookAdapter.from_settings(settings),
    }
    unknown = [v for v in wanted if v not in builders]
    if unknown:
        raise SystemExit(f"unknown venue(s) in VENUES: {unknown}; known: {sorted(builders)}")
    return [builders[v]() for v in wanted]


def build_scanner(settings: Settings) -> Scanner:
    venues = build_venues(settings)
    matcher = ClaudeMatcher.from_api_key(settings.anthropic_api_key, settings.match_model)
    scope = ScanSettings(
        competitions=load_competitions(Path(settings.competitions_file)),
        min_matched=settings.min_matched,
    )
    return Scanner(venues, NameBook.load(), matcher, scope)  # type: ignore[arg-type]


async def main() -> None:
    scanner = build_scanner(Settings())
    report(await scanner.run_once(), scanner)


if __name__ == "__main__":
    asyncio.run(main())
