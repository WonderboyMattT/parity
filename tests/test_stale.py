from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

from parity.core.models import Event, Quote, VenueMarket
from parity.core.names import NameBook
from parity.core.scanner import pair_markets, scan
from parity.core.stale import flag_stale
from parity.store import Store

T = datetime.now(UTC) + timedelta(days=2)
EV = Event(sport="football", competition=None, home="Arsenal", away="Chelsea", starts_at=T)


def mk(venue: str) -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=f"{venue}-1",
        market_type="OVER_UNDER",
        line=D("2.5"),
        commission=D("0"),
        event=EV,
    )


def qs(venue: str, over: str, under: str) -> list[Quote]:
    return [
        Quote(
            venue=venue,
            venue_market_id=f"{venue}-1",
            selection=s,
            back_price=D(p),
            back_size=D("100"),
            lay_price=D(p) + D("0.02"),
            lay_size=D("100"),
            ts=T,
        )
        for s, p in (("over", over), ("under", under))
    ]


def run(quotes: list[Quote], venues: tuple[str, ...]):  # type: ignore[no-untyped-def]
    markets = [mk(v) for v in venues]
    pairs = pair_markets(markets, NameBook.memory())
    return flag_stale(scan(markets, quotes, known=NameBook.memory()), pairs, quotes)


def test_betfair_out_of_line_with_both_others_is_flagged() -> None:
    quotes = (
        qs("betfair", "2.30", "1.70")
        + qs("smarkets", "1.95", "1.95")
        + qs("matchbook", "1.96", "1.94")
    )
    found = [o for o in run(quotes, ("betfair", "smarkets", "matchbook")) if o.profit_pct > 0]
    with_bf = [o for o in found if any(leg.venue == "betfair" for leg in o.legs)]
    assert with_bf and all(o.stale for o in with_bf)
    assert "smarkets 1.95" in with_bf[0].stale


def test_not_flagged_with_only_one_other_venue() -> None:
    quotes = qs("betfair", "2.30", "1.70") + qs("smarkets", "1.95", "1.95")
    found = [o for o in run(quotes, ("betfair", "smarkets")) if o.profit_pct > 0]
    assert found and not any(o.stale for o in found)


def test_not_flagged_when_others_disagree_too() -> None:
    quotes = (
        qs("betfair", "2.30", "1.70")
        + qs("smarkets", "1.95", "1.95")
        + qs("matchbook", "2.25", "1.70")
    )
    found = [o for o in run(quotes, ("betfair", "smarkets", "matchbook")) if o.profit_pct > 0]
    assert found and not any(o.stale for o in found)


def test_store_keeps_flag(tmp_path: Path) -> None:
    from parity.runner import ScanResult

    quotes = (
        qs("betfair", "2.30", "1.70")
        + qs("smarkets", "1.95", "1.95")
        + qs("matchbook", "1.96", "1.94")
    )
    found = run(quotes, ("betfair", "smarkets", "matchbook"))
    store = Store(tmp_path / "p.db")
    sid = store.record(
        ScanResult(
            ts=T,
            market_counts={},
            paired_markets=0,
            paired_games=0,
            learned_games=0,
            opportunities=found,
        )
    )
    assert any(r["stale"] for r in store.opportunities(sid))
