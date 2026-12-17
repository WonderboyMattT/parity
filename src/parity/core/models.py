from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class Event(BaseModel):
    """A canonical sporting event, independent of venue."""

    sport: str
    competition: str | None = None
    home: str
    away: str
    starts_at: datetime


class Quote(BaseModel):
    """Best available prices for one selection on one venue market (decimal odds)."""

    venue: str
    venue_market_id: str
    selection: str
    back_price: Decimal | None = None
    back_size: Decimal | None = None
    lay_price: Decimal | None = None
    lay_size: Decimal | None = None
    ts: datetime
    # Order book, best first, as (odds, GBP stake) levels. Empty = top level only.
    back_depth: list[tuple[Decimal, Decimal]] = Field(default_factory=list)
    lay_depth: list[tuple[Decimal, Decimal]] = Field(default_factory=list)


class VenueMarket(BaseModel):
    venue: str
    venue_market_id: str
    market_type: str  # e.g. "OVER_UNDER"
    line: Decimal | None = Field(default=None, description="Goals line for OVER_UNDER, e.g. 2.5")
    event: Event
    commission: Decimal = Field(description="Commission on net winnings, e.g. 0.02 for 2%")
