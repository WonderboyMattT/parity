"""Smarkets adapter (read-only) over the public REST v3 API with httpx. Two-way markets.

Market data endpoints need no login. Smarkets blocks most cloud IPs, so run from a UK machine.
Never add order placement here without Matt's explicit sign-off (see CLAUDE.md).

Price encoding: probability in basis points (2857 = 28.57% = decimal odds 3.50).
Quantity: payout in 1/10000 GBP, so backer's stake = quantity / 10000 * price / 10000.
Bids are resting backers (we lay into them); offers are resting layers (we back into them).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from parity.core.models import Event, Quote, VenueMarket
from parity.core.num import finite
from parity.venues.base import VenueAdapter

BASE_URL = "https://api.smarkets.com/v3/"
# sport -> (Smarkets event type, {Smarkets market type: our market type}).
# Our market type encodes settlement, so only markets that settle alike get paired.
SPORTS: dict[str, tuple[str, dict[str, str]]] = {
    "football": (
        "football_match",
        {
            "OVER_UNDER": "OVER_UNDER",
            "ASIAN_HANDICAP": "SPREAD",
            "WINNER_3_WAY": "MATCH_ODDS",
        },
    ),
    # basketball markets are "including overtime"
    "basketball": (
        "basketball_match",
        {"OVER_UNDER": "TOTAL", "WINNER_2_WAY": "MONEYLINE", "HANDICAP": "SPREAD"},
    ),
    "ice_hockey": (
        "ice_hockey_match",
        {
            "OVER_UNDER": "TOTAL",
            "REGULAR_TIME_OVER_UNDER": "TOTAL_REG",
            "WINNER_2_WAY": "MONEYLINE",  # including overtime and shootout
            "HANDICAP": "SPREAD",
            "REGULAR_TIME_HANDICAP": "SPREAD_REG",
        },
    ),
    # NFL "Winner" is draw-no-bet: a tie refunds both sides
    "american_football": (
        "american_football_match",
        {"OVER_UNDER": "TOTAL", "WINNER_DNB": "MONEYLINE", "HANDICAP": "SPREAD"},
    ),
}
BATCH_SIZE = 50  # markets per request; Smarkets accepts 50 (tested Dec 2026)
EVENTS_PAGE_LIMIT = 100
MAX_ATTEMPTS = 6
MAX_BACKOFF = 60.0
# seconds between requests. Smarkets rate-limits bursts; on a 429 we back off anyway.
# Override with SMARKETS_PAUSE in .env.
PAUSE_BETWEEN_REQUESTS = 0.3
SCALE = Decimal(10000)
CENT = Decimal("0.01")
SELECTIONS = {"OVER": "over", "UNDER": "under", "HOME": "home", "AWAY": "away", "DRAW": "draw"}
NO_LINE = {"MONEYLINE", "MATCH_ODDS"}
TEAM_TYPES = {"MONEYLINE", "SPREAD", "SPREAD_REG"}


def price_to_odds(price: int) -> Decimal:
    return (SCALE / Decimal(price)).quantize(CENT, rounding=ROUND_HALF_UP)


def _stake(price: int, quantity: int) -> Decimal:
    return (Decimal(quantity) / SCALE * Decimal(price) / SCALE).quantize(CENT, ROUND_HALF_UP)


def _levels(orders: list[dict[str, Any]], n: int = 3) -> list[tuple[Decimal, Decimal]]:
    """Top n orders (already sorted best first) as (decimal odds, GBP stake)."""
    return [(price_to_odds(o["price"]), _stake(o["price"], o["quantity"])) for o in orders[:n]]


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _line(market: dict[str, Any]) -> Decimal | None:
    param = market.get("market_type", {}).get("param")
    return finite(param)


def _teams(event: dict[str, Any]) -> tuple[str, str]:
    """(home, away). Most events are "Home vs Away"; US sports are "Away at Home"."""
    name = event["name"]
    if "special" in name.lower() or "special" in event.get("full_slug", ""):
        return "", ""  # "Enhanced Specials - X at Y" and the like
    home, sep, away = name.partition(" vs ")
    if sep:
        return home.strip(), away.strip()
    away, sep, home = name.partition(" at ")
    if sep:
        return home.strip(), away.strip()
    return "", ""


def _chunks(items: list[str], size: int = BATCH_SIZE) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


class SmarketsAdapter(VenueAdapter):
    name = "smarkets"
    commission = Decimal("0.02")

    def __init__(
        self,
        http: httpx.AsyncClient,
        lookahead: timedelta = timedelta(days=3),
        pause: float = PAUSE_BETWEEN_REQUESTS,
        sports: tuple[str, ...] = ("football",),
        batch: int = BATCH_SIZE,
    ) -> None:
        self._batch = batch
        # market id -> selections seen, and the handicap written in the home contract's name
        self._sides: dict[str, set[str]] = {}
        self.rate_limited = 0
        self._home_hcap: dict[str, Decimal | None] = {}
        self._fetched: set[str] = set()  # markets whose contracts we already asked for
        self._http = http
        self._sports = tuple(x for x in sports if x in SPORTS) or ("football",)
        self._pause = pause
        self.skipped_batches = 0
        self._lookahead = lookahead
        # contract id -> (market id, "over" / "under" / "home" / "away")
        self._contracts: dict[str, tuple[str, str]] = {}

    @classmethod
    def create(
        cls,
        sports: tuple[str, ...] = ("football",),
        pause: float = PAUSE_BETWEEN_REQUESTS,
        batch: int = BATCH_SIZE,
    ) -> "SmarketsAdapter":
        http = httpx.AsyncClient(
            base_url=BASE_URL, timeout=20, headers={"User-Agent": "parity/0.1"}
        )
        return cls(http, sports=sports, pause=pause, batch=batch)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET with backoff on 429 (honours Retry-After) and network errors, then a short pause."""
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = await self._http.get(path, params=params)
            except httpx.TransportError:  # connect/read timeouts, dropped connections
                if attempt == MAX_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(min(MAX_BACKOFF, 2.0 * 2**attempt))
                continue
            if response.status_code != 429 or attempt == MAX_ATTEMPTS - 1:
                break
            self.rate_limited += 1  # told to slow down: shows in live.py's status line
            retry_after = response.headers.get("Retry-After", "")
            delay = (
                float(retry_after) if retry_after.isdigit() else min(MAX_BACKOFF, 2.0 * 2**attempt)
            )
            await asyncio.sleep(delay)
        response.raise_for_status()
        if self._pause:
            await asyncio.sleep(self._pause)
        return response.json()

    async def _events(self, sport: str) -> list[dict[str, Any]]:
        max_start = datetime.now(UTC) + self._lookahead
        params: dict[str, Any] | None = {
            "type": SPORTS[sport][0],
            "state": "upcoming",
            "sort": "start_datetime,id",
            "limit": EVENTS_PAGE_LIMIT,
            "start_datetime_max": max_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        path = "events/"
        events: list[dict[str, Any]] = []
        while True:
            page = await self._get(path, params)
            events.extend(page["events"])
            next_page = (page.get("pagination") or {}).get("next_page")
            if not next_page:
                return events
            path, params = "events/" + next_page, None

    async def list_markets(self) -> list[VenueMarket]:
        out: list[VenueMarket] = []
        for sport in self._sports:
            out.extend(await self._sport_markets(sport))
        return out

    async def _sport_markets(self, sport: str) -> list[VenueMarket]:
        types = SPORTS[sport][1]
        events = {e["id"]: e for e in await self._events(sport)}
        if not events:
            return []

        markets: list[dict[str, Any]] = []
        for chunk in _chunks(list(events), self._batch):
            page = await self._get(f"events/{','.join(chunk)}/markets/")
            markets.extend(
                m
                for m in page["markets"]
                if m.get("market_type", {}).get("name") in types and m.get("event_id") in events
            )
        if not markets:
            return []

        # contracts never change for a market, so only new markets need fetching
        sides, home_hcap = self._sides, self._home_hcap
        new = [m["id"] for m in markets if m["id"] not in self._fetched]
        for chunk in _chunks(new, self._batch):
            page = await self._get(f"markets/{','.join(chunk)}/contracts/")
            self._fetched.update(chunk)  # only once the request has succeeded
            for c in page["contracts"]:
                selection = SELECTIONS.get(c.get("contract_type", {}).get("name", ""))
                if selection is None:
                    continue
                self._contracts[c["id"]] = (c["market_id"], selection)
                sides.setdefault(c["market_id"], set()).add(selection)
                if selection == "home":  # "Chargers +5.5": a check on the line's sign
                    words = c.get("name", "").split()
                    home_hcap[c["market_id"]] = finite(words[-1]) if words else None

        out = []
        for m in markets:
            market_type = types[m["market_type"]["name"]]
            # spreads: param is the home team's handicap ("49ers -5.5 / Chargers +5.5" at
            # 49ers at Chargers has param 5.5); moneyline has no line
            line = None if market_type in NO_LINE else _line(m)
            if market_type not in NO_LINE and line is None:
                continue
            wanted = {"home", "away"} if market_type in TEAM_TYPES else {"over", "under"}
            if market_type == "MATCH_ODDS":
                wanted = {"home", "draw", "away"}
            if sides.get(m["id"]) != wanted:
                continue
            named = home_hcap.get(m["id"])
            if market_type in TEAM_TYPES - {"MONEYLINE"} and named is not None and named != line:
                continue  # the name disagrees with param: don't guess which side is which
            event = events[m["event_id"]]
            home, away = _teams(event)
            if not home or not away:
                continue
            out.append(
                VenueMarket(
                    venue=self.name,
                    venue_market_id=m["id"],
                    market_type=market_type,
                    line=line,
                    event=Event(
                        sport=sport,
                        competition=None,
                        home=home,
                        away=away,
                        starts_at=_parse_time(event["start_datetime"]),
                    ),
                    commission=self.commission,
                )
            )
        return out

    def contract_id(self, market_id: str, selection: str) -> str | None:
        """Smarkets contract for one side of a market we have listed (for order placement)."""
        for contract, known in self._contracts.items():
            if known == (market_id, selection):
                return contract
        return None

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        wanted = set(venue_market_ids)
        quotes: list[Quote] = []
        self.skipped_batches = 0
        for chunk in _chunks(venue_market_ids, self._batch):
            try:
                book = await self._get(f"markets/{','.join(chunk)}/quotes/")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429:
                    raise
                self.skipped_batches += 1  # still rate-limited after backoff: skip, carry on
                continue
            ts = datetime.now(UTC)
            for contract_id, sides in book.items():
                known = self._contracts.get(contract_id)
                if known is None or known[0] not in wanted:
                    continue
                market_id, selection = known
                offers = sides.get("offers") or []
                bids = sides.get("bids") or []
                offers = sorted(offers, key=lambda o: o["price"])  # lowest prob = best to back
                bids = sorted(bids, key=lambda b: b["price"], reverse=True)  # best to lay
                best_offer = offers[0] if offers else None
                best_bid = bids[0] if bids else None
                quotes.append(
                    Quote(
                        venue=self.name,
                        venue_market_id=market_id,
                        selection=selection,
                        back_price=price_to_odds(best_offer["price"]) if best_offer else None,
                        back_size=_stake(best_offer["price"], best_offer["quantity"])
                        if best_offer
                        else None,
                        lay_price=price_to_odds(best_bid["price"]) if best_bid else None,
                        lay_size=_stake(best_bid["price"], best_bid["quantity"])
                        if best_bid
                        else None,
                        ts=ts,
                        back_depth=_levels(offers),
                        lay_depth=_levels(bids),
                    )
                )
        return quotes
