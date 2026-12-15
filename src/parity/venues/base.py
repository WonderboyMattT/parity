from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from decimal import Decimal

from parity.core.models import Quote, VenueMarket


class VenueAdapter(ABC):
    """Read-only adapter for one venue. No order placement in this project phase."""

    name: str
    commission: Decimal

    @abstractmethod
    async def list_markets(self) -> list[VenueMarket]:
        """Upcoming markets in scope (e.g. football MATCH_ODDS)."""

    @abstractmethod
    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        """Snapshot of best back/lay prices for the given markets."""

    async def stream_quotes(self, venue_market_ids: list[str]) -> AsyncIterator[Quote]:
        """Live price updates. Default: not supported, use polling via get_quotes."""
        raise NotImplementedError
        yield  # pragma: no cover
