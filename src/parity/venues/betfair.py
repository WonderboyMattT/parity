"""Betfair adapter. Plan: betfairlightweight (REST + Stream API). Needs app key + SSL cert login.

Commission below is a placeholder: confirm the venue's current rate for our account.
"""

from decimal import Decimal

from parity.core.models import Quote, VenueMarket
from parity.venues.base import VenueAdapter


class BetfairAdapter(VenueAdapter):
    name = "betfair"
    commission = Decimal("0.02")

    async def list_markets(self) -> list[VenueMarket]:
        raise NotImplementedError

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        raise NotImplementedError
