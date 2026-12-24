"""Matchbook adapter (read-only) over the REST API with httpx. Over/under goals.

Login: POST bpapi/rest/security/session, then send the token in a `session-token` header.
Data: GET edge/rest/events. Matchbook bills GET requests (about £100 per million), so prices
come in one call per batch of events rather than one call per market.
Never add order placement here without Matt's explicit sign-off (see CLAUDE.md).

Commission defaults to 2%; override with MATCHBOOK_COMMISSION in .env (e.g. 0 for Matchbook Zero).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from parity.config import Settings
from parity.core.models import Event, Quote, VenueMarket
from parity.core.num import finite
from parity.venues.base import VenueAdapter

BASE_URL = "https://api.matchbook.com/"
LOGIN_PATH = "bpapi/rest/security/session"
EVENTS_PATH = "edge/rest/events"
SOCCER = 15
# sport -> (Matchbook sport id, our market type for its full-game "Total" market).
# US sports totals, moneylines and handicaps on Matchbook include overtime.
SPORTS: dict[str, tuple[int, str]] = {
    "football": (SOCCER, "OVER_UNDER"),
    "basketball": (4, "TOTAL"),
    "ice_hockey": (6, "TOTAL"),
    "american_football": (1, "TOTAL"),
}
PAGE_SIZE = 100
EVENT_BATCH = 20
MAX_ATTEMPTS = 4
PAUSE_BETWEEN_REQUESTS = 0.2
CENT = Decimal("0.01")
SELECTIONS = {"OVER": "over", "UNDER": "under"}
PRICE_PARAMS = {
    "include-prices": "true",
    "price-depth": 3,
    "odds-type": "DECIMAL",
    "exchange-type": "back-lay",
    "currency": "GBP",
}


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _teams(event: dict[str, Any]) -> tuple[str, str]:
    """(home, away). Most events are "Home vs Away"; US sports are "Away at Home"."""
    name = event.get("name", "")
    home, sep, away = name.partition(" vs ")
    if sep:
        return home.strip(), away.strip()
    away, sep, home = name.partition(" at ")
    if sep:
        return home.strip(), away.strip()
    return "", ""


def _is_full_time_total(market: dict[str, Any]) -> bool:
    return market.get("market-type") == "total" and market.get("name", "").strip() == "Total"


def _selection(runner: dict[str, Any]) -> str | None:
    return SELECTIONS.get(runner.get("name", "").split(" ")[0].upper())


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _ladder(prices: list[dict[str, Any]], side: str) -> list[tuple[Decimal, Decimal]]:
    """One side's levels, best first: highest odds to back into, lowest odds to lay into."""
    levels = []
    for p in prices:
        odds, amount = finite(p.get("decimal-odds")), finite(p.get("available-amount", 0))
        if p.get("side") == side and odds and amount is not None:
            levels.append((odds, amount.quantize(CENT, ROUND_HALF_UP)))
    levels.sort(key=lambda lv: lv[0], reverse=side == "back")
    return levels


def _best(prices: list[dict[str, Any]], side: str) -> tuple[Decimal | None, Decimal | None]:
    """Best price and size on one side."""
    ladder = _ladder(prices, side)
    return ladder[0] if ladder else (None, None)


class MatchbookAdapter(VenueAdapter):
    name = "matchbook"
    commission = Decimal("0.02")

    def __init__(
        self,
        http: httpx.AsyncClient,
        username: str,
        password: str,
        lookahead: timedelta = timedelta(days=3),
        pause: float = PAUSE_BETWEEN_REQUESTS,
        sports: tuple[str, ...] = ("football",),
    ) -> None:
        self.requests = 0
        self._http = http
        self._sports = tuple(x for x in sports if x in SPORTS) or ("football",)
        self._username = username
        self._password = password
        self._lookahead = lookahead
        self._pause = pause
        self._token: str | None = None
        self._event_of: dict[str, str] = {}  # market id -> event id
        self._sides: dict[str, dict[str, str]] = {}  # market id -> runner id -> selection

    @classmethod
    def from_settings(cls, settings: Settings) -> "MatchbookAdapter":
        if not settings.matchbook_username or not settings.matchbook_password:
            raise SystemExit("MATCHBOOK_USERNAME / MATCHBOOK_PASSWORD missing from .env")
        http = httpx.AsyncClient(
            base_url=BASE_URL, timeout=30, headers={"User-Agent": "parity/0.1"}
        )
        adapter = cls(
            http,
            settings.matchbook_username,
            settings.matchbook_password,
            sports=settings.sport_list(),
        )
        adapter.commission = settings.matchbook_commission
        return adapter

    async def _login(self) -> None:
        response = await self._http.post(
            LOGIN_PATH, json={"username": self._username, "password": self._password}
        )
        response.raise_for_status()
        body = response.json()
        token = body.get("session-token") or body.get("sessionToken")
        if not token:
            raise RuntimeError(f"Matchbook login gave no session token (keys: {sorted(body)})")
        self._token = token

    async def keep_alive(self) -> None:
        if self._token is None:
            await self._login()

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        """GET with the session token; logs in again once on 401, retries network errors."""
        relogged = False
        for attempt in range(MAX_ATTEMPTS):
            if self._token is None:
                await self._login()
            try:
                self.requests += 1  # Matchbook bills per request: live.py shows the rate
                response = await self._http.get(
                    path, params=params, headers={"session-token": self._token or ""}
                )
            except httpx.TransportError:
                if attempt == MAX_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(2.0 * 2**attempt)
                continue
            if response.status_code == 401 and not relogged:
                self._token, relogged = None, True
                continue
            break
        response.raise_for_status()
        if self._pause:
            await asyncio.sleep(self._pause)
        return response.json()

    async def _events(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = await self._get(EVENTS_PATH, {**params, "offset": offset, "per-page": PAGE_SIZE})
            batch = page.get("events") or []
            events.extend(batch)
            offset += len(batch)
            if not batch or offset >= int(page.get("total", 0)):
                return events

    async def list_markets(self) -> list[VenueMarket]:
        out: list[VenueMarket] = []
        for sport in self._sports:
            out.extend(await self._sport_markets(sport))
        return out

    async def _sport_markets(self, sport: str) -> list[VenueMarket]:
        sport_id, market_type = SPORTS[sport]
        latest = datetime.now(UTC) + self._lookahead
        events = await self._events(
            {
                "sport-ids": sport_id,
                "states": "open",
                "before": int(latest.timestamp()),
                "include-prices": "false",
            }
        )
        out: list[VenueMarket] = []
        for event in events:
            home, away = _teams(event)
            if not home or not away or "start" not in event:
                continue
            starts_at = _parse_time(event["start"])
            if starts_at > latest:
                continue
            for market in event.get("markets") or []:
                parsed = self._parse_market(market, sport, market_type, home, away)
                if parsed is None:
                    continue
                kind, line, sides = parsed
                market_id = str(market["id"])
                self._event_of[market_id] = str(event["id"])
                self._sides[market_id] = sides
                out.append(
                    VenueMarket(
                        venue=self.name,
                        venue_market_id=market_id,
                        market_type=kind,
                        line=line,
                        event=Event(
                            sport=sport,
                            competition=event.get("season"),
                            home=home,
                            away=away,
                            starts_at=starts_at,
                        ),
                        commission=self.commission,
                    )
                )
        return out

    @staticmethod
    def _parse_market(
        market: dict[str, Any], sport: str, total_type: str, home: str, away: str
    ) -> tuple[str, Decimal | None, dict[str, str]] | None:
        """(our market type, line, runner id -> selection), or None to skip the market."""
        runners = market.get("runners") or []
        if _is_full_time_total(market):
            line = finite(market.get("handicap"))
            sides = {str(r["id"]): sel for r in runners if (sel := _selection(r)) is not None}
            if line is None or set(sides.values()) != {"over", "under"}:
                return None
            return total_type, line, sides
        mtype, name = market.get("market-type"), market.get("name", "").strip()
        if mtype == "money_line" and name == "Moneyline" and sport != "football":
            sides = {}
            for r in runners:
                side = (
                    "home" if r.get("name") == home else "away" if r.get("name") == away else None
                )
                if side:
                    sides[str(r["id"])] = side
            if set(sides.values()) != {"home", "away"}:
                return None
            return "MONEYLINE", None, sides
        if mtype == "one_x_two" and name == "Match Odds" and sport == "football":
            sides = {}
            for r in runners:
                n = r.get("name")
                side = "home" if n == home else "away" if n == away else None
                if n == "Draw":
                    side = "draw"
                if side:
                    sides[str(r["id"])] = side
            if set(sides.values()) != {"home", "draw", "away"}:
                return None
            return "MATCH_ODDS", None, sides
        if mtype == "handicap" and name == "Handicap":
            # two-way (Asian) handicap, football included.
            # runners: "Los Angeles Chargers +1.0" (handicap 1); line = home team's handicap
            sides, line = {}, None
            for r in runners:
                runner_name = r.get("name", "")
                if runner_name.startswith(home + " "):
                    sides[str(r["id"])] = "home"
                    line = finite(r.get("handicap"))
                elif runner_name.startswith(away + " "):
                    sides[str(r["id"])] = "away"
            if line is None or set(sides.values()) != {"home", "away"}:
                return None
            return "SPREAD", line, sides
        return None

    def runner_id(self, market_id: str, selection: str) -> str | None:
        """Matchbook runner for one side of a market we have listed (for order placement)."""
        for runner, sel in self._sides.get(market_id, {}).items():
            if sel == selection:
                return runner
        return None

    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]:
        wanted = {m for m in venue_market_ids if m in self._event_of}
        event_ids = sorted({self._event_of[m] for m in wanted})
        quotes: list[Quote] = []
        for chunk in _chunks(event_ids, EVENT_BATCH):
            events = await self._events({"ids": ",".join(chunk), **PRICE_PARAMS})
            ts = datetime.now(UTC)
            for event in events:
                for market in event.get("markets") or []:
                    market_id = str(market.get("id"))
                    if market_id not in wanted or market.get("status") != "open":
                        continue
                    sides = self._sides[market_id]
                    for runner in market.get("runners") or []:
                        selection = sides.get(str(runner.get("id")))
                        if selection is None:
                            continue
                        prices = runner.get("prices") or []
                        back_price, back_size = _best(prices, "back")
                        lay_price, lay_size = _best(prices, "lay")
                        quotes.append(
                            Quote(
                                venue=self.name,
                                venue_market_id=market_id,
                                selection=selection,
                                back_price=back_price,
                                back_size=back_size,
                                lay_price=lay_price,
                                lay_size=lay_size,
                                ts=ts,
                                back_depth=_ladder(prices, "back"),
                                lay_depth=_ladder(prices, "lay"),
                            )
                        )
        return quotes
