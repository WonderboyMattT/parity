"""Betfair Exchange adapter (read-only) using betfairlightweight. Over/under goals markets.

Commission is a placeholder: Betfair's UK base rate is market-dependent; confirm for our account.
Never add order placement here without Matt's explicit sign-off (see CLAUDE.md).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from parity.config import Settings
from parity.core.models import Event, Quote, VenueMarket
from parity.venues.base import VenueAdapter

SOCCER_EVENT_TYPE_ID = "1"
# Binary over/under goals markets, one Betfair market per line.
OVER_UNDER_CODES = [f"OVER_UNDER_{n}5" for n in range(0, 9)]  # 0.5 .. 8.5
# listMarketBook with EX_BEST_OFFERS weighs 5 per market; Betfair caps a request at 200.
BOOK_BATCH_SIZE = 40
# Zero-weight projections only, so up to 1000 markets per catalogue request.
CATALOGUE_MAX_RESULTS = 1000
WINDOW = timedelta(hours=6)
MIN_WINDOW = timedelta(minutes=10)
RETRY_DELAYS = (2.0, 5.0)  # seconds between attempts on API/network errors
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0


class _Betting(Protocol):
    def list_market_catalogue(self, **kwargs: Any) -> Any: ...
    def list_market_book(self, market_ids: list[str], **kwargs: Any) -> Any: ...


class BetfairClient(Protocol):
    @property
    def betting(self) -> _Betting: ...


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _split_event_name(name: str) -> tuple[str, str]:
    home, sep, away = name.partition(" v ")
    if not sep:
        raise ValueError(f"Unexpected Betfair event name: {name!r}")
    return home.strip(), away.strip()


def _best(ladder: list[dict[str, Any]]) -> tuple[Decimal | None, Decimal | None]:
    if not ladder:
        return None, None
    top = ladder[0]
    return _dec(top.get("price")), _dec(top.get("size"))


def _levels(ladder: list[dict[str, Any]], n: int = 3) -> list[tuple[Decimal, Decimal]]:
    """Betfair ladders come best first: (price, size) for the top n levels."""
    return [(Decimal(str(lv["price"])), Decimal(str(lv["size"]))) for lv in ladder[:n]]


class BetfairAdapter(VenueAdapter):
    name = "betfair"
    commission = Decimal("0.06")  # Matt's Market Base Rate (Rules tab), Dec 2026

    def __init__(self, client: BetfairClient, lookahead: timedelta = timedelta(days=3)) -> None:
        self._client = client
        self._lookahead = lookahead
        # market id -> selection id -> "home" / "away" / "draw"
        self._selections: dict[str, dict[int, str]] = {}
        self.matched: dict[str, Decimal] = {}  # market id -> GBP traded so far

    @classmethod
    def from_settings(cls, settings: Settings) -> "BetfairAdapter":
        """Build a logged-in adapter. Uses interactive login, so no SSL cert is needed."""
        import betfairlightweight

        client = betfairlightweight.APIClient(
            settings.betfair_username,
            settings.betfair_password,
            app_key=settings.betfair_app_key,
            lightweight=True,
        )
        client.betting.connect_timeout = CONNECT_TIMEOUT
        client.betting.read_timeout = READ_TIMEOUT
        client.login_interactive()
        return cls(client)

    async def _call(self, fn: Any, **kwargs: Any) -> Any:
        """Run a blocking betfairlightweight call in a thread, retrying on API errors."""
        from betfairlightweight.exceptions import APIError

        for delay in (*RETRY_DELAYS, None):
            try:
                return await asyncio.to_thread(fn, **kwargs)
            except APIError:
                if delay is None:
                    raise
                await asyncio.sleep(delay)

    async def keep_alive(self) -> None:
        """Extend the login session; log in again if it has expired."""
        try:
            await asyncio.to_thread(self._client.keep_alive)  # type: ignore[attr-defined]
        except Exception:
            await asyncio.to_thread(self._client.login_interactive)  # type: ignore[attr-defined]

    async def list_markets(self) -> list[VenueMarket]:
        now = datetime.now(UTC)
        raw: dict[str, dict[str, Any]] = {}
        start = now
        while start < now + self._lookahead:
            end = min(start + WINDOW, now + self._lookahead)
            for item in await self._catalogue(start, end):
                raw[item["marketId"]] = item
            start = end
        markets = []
        for item in raw.values():
            market = self._to_market(item)
            if market is not None:
                markets.append(market)
        return sorted(markets, key=lambda m: (m.event.starts_at, m.venue_market_id))

    async def _catalogue(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """One catalogue call; if it hits the result cap, split the time window in two."""
        market_filter = {
            "eventTypeIds": [SOCCER_EVENT_TYPE_ID],
            "marketTypeCodes": OVER_UNDER_CODES,
            "marketStartTime": {
                "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        }
        items: list[dict[str, Any]] = await self._call(
            self._client.betting.list_market_catalogue,
            filter=market_filter,
            market_projection=["COMPETITION", "EVENT", "MARKET_START_TIME", "RUNNER_DESCRIPTION"],
            sort="FIRST_TO_START",
            max_results=CATALOGUE_MAX_RESULTS,
        )
        if len(items) < CATALOGUE_MAX_RESULTS or end - start <= MIN_WINDOW:
            return items
        mid = start + (end - start) / 2
        return await self._catalogue(start, mid) + await self._catalogue(mid, end)

    def _to_market(self, item: dict[str, Any]) -> VenueMarket | None:
        try:
            home, away = _split_event_name(item["event"]["name"])
        except ValueError:
            return None
        # Line comes from runner names ("Over 2.5 Goals"): marketType needs the
        # MARKET_DESCRIPTION projection, which is costly in request weight.
        sel_map: dict[int, str] = {}
        lines: set[Decimal] = set()
        for runner in item.get("runners", []):
            parts = runner["runnerName"].split()
            if len(parts) >= 2 and parts[0].lower() in ("over", "under"):
                try:
                    lines.add(Decimal(parts[1]))
                except ArithmeticError:
                    continue
                sel_map[runner["selectionId"]] = parts[0].lower()
        if set(sel_map.values()) != {"over", "under"} or len(lines) != 1:
            return None
        line = lines.pop()
        self._selections[item["marketId"]] = sel_map
        competition = item.get("competition") or {}
        return VenueMarket(
            venue=self.name,
            venue_market_id=item["marketId"],
            market_type="OVER_UNDER",
            line=line,
            event=Event(
                sport="football",
                competition=competition.get("name"),
                home=home,
                away=away,
                starts_at=_parse_time(item["marketStartTime"]),
            ),
            commission=self.commission,
        )

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        quotes: list[Quote] = []
        for i in range(0, len(venue_market_ids), BOOK_BATCH_SIZE):
            batch = venue_market_ids[i : i + BOOK_BATCH_SIZE]
            books = await self._call(
                self._client.betting.list_market_book,
                market_ids=batch,
                price_projection={"priceData": ["EX_BEST_OFFERS"]},
            )
            ts = datetime.now(UTC)
            for book in books:
                quotes.extend(self._to_quotes(book, ts))
        return quotes

    def _to_quotes(self, book: dict[str, Any], ts: datetime) -> list[Quote]:
        market_id = book["marketId"]
        if book.get("totalMatched") is not None:
            self.matched[market_id] = Decimal(str(book["totalMatched"]))
        if book.get("status") != "OPEN" or book.get("inplay"):
            return []  # suspended or in-play: prices are stale or about to jump
        sel_map = self._selections.get(market_id, {})
        out = []
        for runner in book.get("runners", []):
            if runner.get("status") != "ACTIVE":
                continue
            ex = runner.get("ex", {})
            back_ladder = ex.get("availableToBack", [])
            lay_ladder = ex.get("availableToLay", [])
            back_price, back_size = _best(back_ladder)
            lay_price, lay_size = _best(lay_ladder)
            out.append(
                Quote(
                    venue=self.name,
                    venue_market_id=market_id,
                    selection=sel_map.get(runner["selectionId"], str(runner["selectionId"])),
                    back_price=back_price,
                    back_size=back_size,
                    lay_price=lay_price,
                    lay_size=lay_size,
                    ts=ts,
                    back_depth=_levels(back_ladder),
                    lay_depth=_levels(lay_ladder),
                )
            )
        return out
