"""Betfair Exchange adapter (read-only) using betfairlightweight. Two-way markets.

US sports also get moneyline (MONEYLINE) and handicap (SPREAD, line = home team's handicap),
split per line like totals.

Football: one OVER_UNDER_xx market per goals line. US sports: one COMBINED_TOTAL market
holding every line (Asian-handicap style), split here into one VenueMarket per line with
id "<marketId>~<line>".

Commission is a placeholder: Betfair's UK base rate is market-dependent; confirm for our account.
Never add order placement here without Matt's explicit sign-off (see CLAUDE.md).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from parity.commission import betfair_rate
from parity.config import Settings
from parity.core.models import Event, Quote, VenueMarket
from parity.core.num import finite
from parity.venues.base import VenueAdapter

SOCCER_EVENT_TYPE_ID = "1"
# Binary over/under goals markets, one Betfair market per line.
OVER_UNDER_CODES = [f"OVER_UNDER_{n}5" for n in range(0, 9)]  # 0.5 .. 8.5
# sport -> (Betfair event type id, market type codes)
SPORTS: dict[str, tuple[str, list[str]]] = {
    "football": (SOCCER_EVENT_TYPE_ID, [*OVER_UNDER_CODES, "ASIAN_HANDICAP", "MATCH_ODDS"]),
    "basketball": ("7522", ["COMBINED_TOTAL", "MATCH_ODDS", "HANDICAP"]),
    "ice_hockey": ("7524", ["COMBINED_TOTAL", "MONEY_LINE", "HANDICAP"]),
    "american_football": ("6423", ["COMBINED_TOTAL", "MATCH_ODDS", "HANDICAP"]),
}
LINE_SEP = "~"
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
    return finite(value)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _split_event_name(name: str) -> tuple[str, str]:
    """(home, away). Football is "Home v Away"; US sports are "Away @ Home"."""
    home, sep, away = name.partition(" v ")
    if sep:
        return home.strip(), away.strip()
    away, sep, home = name.partition(" @ ")
    if sep:
        return home.strip(), away.strip()
    raise ValueError(f"Unexpected Betfair event name: {name!r}")


def total_market_type(sport: str, market_name: str) -> str:
    """Settlement matters: only markets that settle the same way may be paired."""
    if sport == "football":
        return "OVER_UNDER"
    if "60 minute" in market_name.lower():
        return "TOTAL_REG"  # regulation time only
    return "TOTAL"  # including overtime


TEAM_KINDS = {"MONEYLINE", "SPREAD", "SPREAD_REG"}


def market_kind(sport: str, market_name: str) -> str | None:
    """Our market type from Betfair's market name, or None for markets we don't scan."""
    name = market_name.lower()
    if sport == "football" and name == "match odds":
        return "MATCH_ODDS"  # home / draw / away, 90 minutes
    if sport == "football" and name == "asian handicap":
        return "SPREAD"  # full time; quarter lines (e.g. -0.75) split the stake in two
    if sport == "football" or "total" in name:
        if "team" in name or "half" in name or "quarter" in name or "period" in name:
            return None
        return total_market_type(sport, market_name)
    if "half" in name or "quarter" in name or "period" in name:
        return None
    if name == "moneyline" or name == "match odds":
        return "MONEYLINE"  # two-way, including overtime
    if name == "handicap":
        return "SPREAD"
    if name == "60 minute handicap":
        return "SPREAD_REG"
    return None


def _best(ladder: list[dict[str, Any]]) -> tuple[Decimal | None, Decimal | None]:
    levels = _levels(ladder, 1)
    return levels[0] if levels else (None, None)


def _levels(ladder: list[dict[str, Any]], n: int = 3) -> list[tuple[Decimal, Decimal]]:
    """Betfair ladders come best first: (price, size) for the top n levels."""
    out = []
    for lv in ladder:
        price, size = finite(lv.get("price")), finite(lv.get("size"))
        if price is not None and size is not None:
            out.append((price, size))
    return out[:n]


class BetfairAdapter(VenueAdapter):
    name = "betfair"
    _commission_override: Decimal | None = None

    @property
    def commission(self) -> Decimal:
        """Today's rate (6% to 31 Dec 2026, 2% Basic from 1 Jan), unless overridden.

        Read whenever markets are listed, so a running live.py moves to 2% at its first
        market refresh after midnight (within 10 minutes).
        """
        if self._commission_override is not None:
            return self._commission_override
        return betfair_rate()

    @commission.setter
    def commission(self, value: Decimal | None) -> None:
        self._commission_override = value

    def __init__(
        self,
        client: BetfairClient,
        lookahead: timedelta = timedelta(days=3),
        sports: tuple[str, ...] = ("football",),
    ) -> None:
        self._client = client
        self._lookahead = lookahead
        self._sports = sports
        # Betfair market id -> (selection id, handicap) -> (our market id, "over" / "under")
        self._selections: dict[str, dict[tuple[int, Decimal], tuple[str, str]]] = {}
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
        sports = tuple(x for x in settings.sport_list() if x in SPORTS)
        adapter = cls(client, sports=sports or ("football",))
        adapter.commission = settings.betfair_commission  # None = follow the schedule
        return adapter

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
        markets: list[VenueMarket] = []
        for sport in self._sports:
            raw: dict[str, dict[str, Any]] = {}
            start = now
            while start < now + self._lookahead:
                end = min(start + WINDOW, now + self._lookahead)
                for item in await self._catalogue(sport, start, end):
                    raw[item["marketId"]] = item
                start = end
            for item in raw.values():
                markets.extend(self._to_markets(item, sport))
        return sorted(markets, key=lambda m: (m.event.starts_at, m.venue_market_id))

    async def _catalogue(self, sport: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """One catalogue call; if it hits the result cap, split the time window in two."""
        event_type, codes = SPORTS[sport]
        market_filter = {
            "eventTypeIds": [event_type],
            "marketTypeCodes": codes,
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
        return await self._catalogue(sport, start, mid) + await self._catalogue(sport, mid, end)

    def _to_markets(self, item: dict[str, Any], sport: str = "football") -> list[VenueMarket]:
        try:
            home, away = _split_event_name(item["event"]["name"])
        except ValueError:
            return []
        name = item.get("marketName", "")
        kind = market_kind(sport, name)
        if kind is None:
            return []
        # line -> {selection: (selection id, handicap)}
        lines: dict[Decimal | None, dict[str, tuple[int, Decimal]]] = {}
        for runner in item.get("runners", []):
            handicap = finite(runner.get("handicap") or 0)
            if handicap is None:
                continue
            key = (runner["selectionId"], handicap)
            runner_name = runner["runnerName"]
            if kind in ("MONEYLINE", "SPREAD", "SPREAD_REG", "MATCH_ODDS"):
                side = "home" if runner_name == home else "away" if runner_name == away else None
                if kind == "MATCH_ODDS" and runner_name == "The Draw":
                    side = "draw"
                if side is None:
                    continue
                if kind in ("MONEYLINE", "MATCH_ODDS"):
                    lines.setdefault(None, {})[side] = key
                else:  # line is the home team's handicap
                    lines.setdefault(handicap if side == "home" else -handicap, {})[side] = key
                continue
            parts = runner_name.split()
            side = parts[0].lower() if parts else ""
            if side not in ("over", "under"):
                continue
            # football: "Over 2.5 Goals" (handicap 0); US sports: plain "Over" with a handicap.
            # Anything else (e.g. a player prop "Over 57.5") is not a game total.
            if sport == "football":
                line = finite(parts[1]) if len(parts) >= 2 else None
                if line is None:
                    continue
            elif len(parts) == 1:
                line = handicap
            else:
                continue
            lines.setdefault(line, {})[side] = key
        wanted = {"home", "away"} if kind in TEAM_KINDS else {"over", "under"}
        if kind == "MATCH_ODDS":
            wanted = {"home", "draw", "away"}
        lines = {k: v for k, v in lines.items() if set(v) == wanted}
        football_total = sport == "football" and kind == "OVER_UNDER"
        if not lines or (football_total and len(lines) != 1):
            return []
        competition = item.get("competition") or {}
        event = Event(
            sport=sport,
            competition=competition.get("name"),
            home=home,
            away=away,
            starts_at=_parse_time(item["marketStartTime"]),
        )
        base = item["marketId"]
        sel_map = self._selections.setdefault(base, {})
        out = []
        for line, sides in sorted(lines.items(), key=lambda kv: kv[0] or 0):
            one_line = football_total or kind in ("MONEYLINE", "MATCH_ODDS")
            market_id = base if one_line else f"{base}{LINE_SEP}{line}"
            for side, key in sides.items():
                sel_map[key] = (market_id, side)
            out.append(
                VenueMarket(
                    venue=self.name,
                    venue_market_id=market_id,
                    market_type=kind,
                    line=line,
                    event=event,
                    commission=self.commission,
                )
            )
        return out

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        wanted = set(venue_market_ids)
        bases = sorted({m.split(LINE_SEP)[0] for m in venue_market_ids})
        quotes: list[Quote] = []
        for i in range(0, len(bases), BOOK_BATCH_SIZE):
            batch = bases[i : i + BOOK_BATCH_SIZE]
            books = await self._call(
                self._client.betting.list_market_book,
                market_ids=batch,
                # virtualise: include cross-matched (virtual) bets, as the website shows;
                # off by default in the API, which understates prices and size
                price_projection={"priceData": ["EX_BEST_OFFERS"], "virtualise": True},
            )
            ts = datetime.now(UTC)
            for book in books:
                quotes.extend(self._to_quotes(book, ts, wanted))
        return quotes

    def _to_quotes(
        self, book: dict[str, Any], ts: datetime, wanted: set[str] | None = None
    ) -> list[Quote]:
        base = book["marketId"]
        sel_map = self._selections.get(base, {})
        traded = finite(book.get("totalMatched"))
        if traded is not None:
            for market_id in {mid for mid, _ in sel_map.values()} | {base}:
                self.matched[market_id] = traded
        if book.get("status") != "OPEN" or book.get("inplay"):
            return []  # suspended or in-play: prices are stale or about to jump
        out = []
        for runner in book.get("runners", []):
            if runner.get("status") != "ACTIVE":
                continue
            handicap = finite(runner.get("handicap") or 0)
            known = None if handicap is None else sel_map.get((runner["selectionId"], handicap))
            if known is None:
                continue
            market_id, selection = known
            if wanted is not None and market_id not in wanted:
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
                    selection=selection,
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
