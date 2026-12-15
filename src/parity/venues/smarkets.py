"""Smarkets adapter. Plan: REST v3 API via httpx.

Commission below is a placeholder: confirm the venue's current rate for our account.
"""

from decimal import Decimal

from parity.core.models import Quote, VenueMarket
from parity.venues.base import VenueAdapter


class SmarketsAdapter(VenueAdapter):
    name = "smarkets"
    commission = Decimal("0.02")

    async def list_markets(self) -> list[VenueMarket]:
        raise NotImplementedError

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        raise NotImplementedError
