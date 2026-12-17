from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from parity.core.arb import back_back_margin, back_lay_margin
from parity.core.models import Event, Quote, VenueMarket
from parity.core.scanner import pair_markets, scan

T = datetime(2026, 12, 20, 15, tzinfo=UTC)


def market(venue: str, mid: str, home: str, away: str, line: str, comm: str = "0") -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=mid,
        market_type="OVER_UNDER",
        line=D(line),
        commission=D(comm),
        event=Event(sport="football", home=home, away=away, starts_at=T),
    )


def quote(venue: str, mid: str, sel: str, back: str | None, lay: str | None) -> Quote:
    return Quote(
        venue=venue,
        venue_market_id=mid,
        selection=sel,
        back_price=D(back) if back else None,
        back_size=D("100") if back else None,
        lay_price=D(lay) if lay else None,
        lay_size=D("100") if lay else None,
        ts=T,
    )


def test_margins_can_be_negative() -> None:
    assert back_back_margin([(D("1.9"), D("0")), (D("1.9"), D("0"))]) < 0
    assert back_back_margin([(D("2.1"), D("0")), (D("2.1"), D("0"))]) > 0
    assert back_lay_margin(D("2.0"), D("0"), D("2.2"), D("0")) < 0
    assert back_lay_margin(D("2.2"), D("0"), D("2.0"), D("0")) > 0


def test_pairs_same_game_same_line_across_venues() -> None:
    a25 = market("betfair", "b1", "Man Utd", "Chelsea", "2.5")
    a15 = market("betfair", "b2", "Man Utd", "Chelsea", "1.5")
    s25 = market("smarkets", "s1", "Manchester United", "Chelsea FC", "2.5")
    other = market("smarkets", "s2", "Arsenal", "Spurs", "2.5")
    pairs = pair_markets([a25, a15, s25, other])
    assert [(p[0].venue_market_id, p[1].venue_market_id) for p in pairs] == [("b1", "s1")]


def test_no_pair_when_kickoff_differs() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    b = b.model_copy(
        update={"event": b.event.model_copy(update={"starts_at": T + timedelta(hours=3)})}
    )
    assert pair_markets([a, b]) == []


def test_scan_finds_back_back_over_under() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    quotes = [
        quote("betfair", "b1", "over", "2.2", "2.24"),
        quote("betfair", "b1", "under", "1.7", "1.72"),
        quote("smarkets", "s1", "over", "1.8", "1.82"),
        quote("smarkets", "s1", "under", "2.1", "2.12"),
    ]
    found = scan([a, b], quotes)
    arbs = [o for o in found if o.profit_pct > 0 and o.kind == "back_back"]
    assert len(arbs) == 1
    arb = arbs[0]
    assert arb.line == D("2.5")
    assert {(leg.venue, leg.selection, leg.side) for leg in arb.legs} == {
        ("betfair", "over", "back"),
        ("smarkets", "under", "back"),
    }
    # 1/2.2 + 1/2.1 = 0.93074 -> 7.44% profit
    assert round(arb.profit_pct, 2) == D("7.44")


def test_scan_finds_back_lay() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    quotes = [
        quote("betfair", "b1", "over", "2.3", None),
        quote("smarkets", "s1", "over", None, "2.1"),
    ]
    arbs = [o for o in scan([a, b], quotes) if o.profit_pct > 0]
    assert [(o.kind, o.legs[0].venue, o.legs[1].venue) for o in arbs] == [
        ("back_lay", "betfair", "smarkets")
    ]


def test_scan_reports_near_misses_with_negative_profit() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5", comm="0.05")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5", comm="0.02")
    quotes = [
        quote("betfair", "b1", "over", "1.95", "1.97"),
        quote("betfair", "b1", "under", "1.95", "1.97"),
        quote("smarkets", "s1", "over", "1.96", "1.98"),
        quote("smarkets", "s1", "under", "1.94", "1.96"),
    ]
    found = scan([a, b], quotes)
    assert found
    assert all(o.profit_pct < 0 for o in found)
    # sorted best first
    assert found == sorted(found, key=lambda o: o.profit_pct, reverse=True)


def test_scan_skips_missing_prices() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    assert scan([a, b], [quote("betfair", "b1", "over", None, None)]) == []


def test_scan_filters_thin_and_extreme_prices() -> None:
    a = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    b = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    quotes = [
        quote("betfair", "b1", "over", "50", None),  # odds too long
        quote("betfair", "b1", "under", "1.9", None),
        quote("smarkets", "s1", "over", None, "45"),
        quote("smarkets", "s1", "under", "2.0", None),
    ]
    found = scan([a, b], quotes, min_size=D("20"), min_odds=D("1.2"), max_odds=D("10"))
    assert all(leg.odds <= 10 for o in found for leg in o.legs)
    thin = [q.model_copy(update={"back_size": D("5")}) for q in quotes]
    assert scan([a, b], thin, min_size=D("20")) == []


def test_opportunities_carry_depth_from_the_order_books() -> None:
    bf = market("betfair", "b1", "Arsenal", "Chelsea", "2.5")
    sm = market("smarkets", "s1", "Arsenal", "Chelsea", "2.5")
    over = quote("betfair", "b1", "over", "2.1", None).model_copy(
        update={"back_depth": [(D("2.1"), D("100")), (D("2.08"), D("200"))]}
    )
    under = quote("smarkets", "s1", "under", "2.1", None)  # no ladder: top level only
    found = scan([bf, sm], [over, under])
    bb = next(o for o in found if o.kind == "back_back")
    assert bb.depth is not None
    assert bb.depth.outlay > 0 and bb.depth.profit > 0
    # the under side has £100 at the top only, so it caps the total near £200
    assert bb.depth.outlay < D("205")
