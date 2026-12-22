"""Real order placement on Smarkets and Matchbook. Only used when TRADING_MODE=live.

Run this only from Matt's machine, with his yes per arb (scripts/trade.py asks).

Smarkets (v3): POST sessions/ to log in, then POST orders/ with
  {market_id, contract_id, side: buy (back) | sell (lay), price: basis points, quantity,
   type: immediate_or_cancel | good_til_halted}.
  Quantity is the payout in 1/10000 GBP, so stake = quantity x price / 10^8 (as in the
  read adapter). Smarkets needs API trading enabled on the account first.
Matchbook: the read adapter's login, then POST edge/rest/v2/offers. It has no native
  fill-or-kill here, so a kill order is submitted and any unmatched remainder cancelled
  straight away (DELETE edge/rest/v2/offers/{id}).

Both request shapes come from public clients, not a live test: check them with a stake that
cannot match (scripts/order_speed.py) before trusting them.
"""

import json
import re
import time
import uuid
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal
from typing import Any

import httpx

from parity.trading.orders import Fill, OrderRequest, status_for
from parity.venues.matchbook import LOGIN_PATH as MATCHBOOK_LOGIN
from parity.venues.matchbook import MatchbookAdapter
from parity.venues.smarkets import SmarketsAdapter

SCALE = Decimal(10000)
CENT = Decimal("0.01")
TICK_EPSILON = Decimal("1e-9")


def _ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def _error(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    detail = body.get("error_type") or body.get("errors") or body.get("message") or body
    return f"HTTP {response.status_code}: {detail}"[:200]


def dumps_decimal(body: Any) -> str:
    """JSON with Decimals written as exact numbers (json.dumps would need floats)."""
    marked = json.dumps(body, default=lambda d: f"__dec__{d}")
    return re.sub(r'"__dec__(-?[0-9.]+)"', r"\1", marked)


# ---- Smarkets ------------------------------------------------------------------------------


def smarkets_price(odds: Decimal, side: str) -> int:
    """Limit price in basis points, one tick of slack for the read adapter's 2dp rounding.

    Odds 3.51 could have come from 2849 or 2850, so back (buy, pay at most) gets floor + 1 and
    lay (sell, receive at least) gets ceil - 1. The exchange still fills at the best price.
    Odds that already sit on a tick (as worst_odds returns) get no extra slack.
    """
    exact = SCALE / odds
    tick = exact.to_integral_value()
    if abs(exact - tick) < TICK_EPSILON:
        return int(tick)
    if side == "back":
        return int(exact.to_integral_value(ROUND_FLOOR)) + 1
    return int(exact.to_integral_value(ROUND_CEILING)) - 1


def worst_odds(venue: str, odds: Decimal, side: str) -> Decimal:
    """The worst odds an order at these quoted odds may fill at: what plans must assume."""
    if venue == "smarkets":
        return SCALE / smarkets_price(odds, side)
    return odds


def smarkets_quantity(stake: Decimal, price: int) -> int:
    """Backer's stake in GBP -> Smarkets quantity (payout in 1/10000 GBP), rounded down."""
    return int((stake * SCALE * SCALE / price).to_integral_value(ROUND_DOWN))


def smarkets_body(order: OrderRequest, contract_id: str, kill: bool) -> dict[str, Any]:
    price = smarkets_price(order.odds, order.side)
    return {
        "market_id": order.market_id,
        "contract_id": contract_id,
        "side": "buy" if order.side == "back" else "sell",
        "price": price,
        "quantity": smarkets_quantity(order.stake, price),
        "type": "immediate_or_cancel" if kill else "good_til_halted",
        "reference_id": uuid.uuid4().hex[:16],
    }


def smarkets_fill(order: OrderRequest, body: dict[str, Any], sent: dict[str, Any]) -> Fill:
    executed = int(body.get("total_executed_quantity") or 0)
    price = int(body.get("executed_avg_price") or sent["price"])
    matched = (Decimal(executed) * price / SCALE / SCALE).quantize(CENT, ROUND_DOWN)
    odds = (SCALE / price).quantize(CENT) if executed else None
    status = "matched" if executed >= sent["quantity"] else status_for(order.stake, matched)
    return Fill(order, status, matched, odds, order_id=str(body.get("order_id") or ""))


class SmarketsOrders:
    name = "smarkets"

    def __init__(
        self, http: httpx.AsyncClient, book: SmarketsAdapter, username: str, password: str
    ) -> None:
        self._http, self._book = http, book
        self._username, self._password = username, password
        self._token: str | None = None

    async def login(self) -> None:
        response = await self._http.post(
            "sessions/", json={"username": self._username, "password": self._password}
        )
        response.raise_for_status()
        self._token = response.json().get("token")
        if not self._token:
            raise RuntimeError("Smarkets login gave no token")

    async def place(self, order: OrderRequest, kill: bool = True) -> Fill:
        contract = self._book.contract_id(order.market_id, order.selection)
        if contract is None:
            return Fill(order, "rejected", error="no Smarkets contract for this market/side")
        if self._token is None:
            await self.login()
        sent = smarkets_body(order, contract, kill)
        start = time.perf_counter()
        response = await self._http.post(
            "orders/", json=sent, headers={"Authorization": f"Session-Token {self._token}"}
        )
        ms = _ms(start)
        if response.status_code >= 400:
            return Fill(order, "rejected", latency_ms=ms, error=_error(response))
        fill = smarkets_fill(order, response.json(), sent)
        return Fill(fill.request, fill.status, fill.matched, fill.odds, fill.order_id, ms)


# ---- Matchbook -----------------------------------------------------------------------------

OFFERS_PATH = "edge/rest/v2/offers"


def matchbook_body(order: OrderRequest, runner_id: str) -> dict[str, Any]:
    return {
        "odds-type": "DECIMAL",
        "exchange-type": "back-lay",
        "currency": "GBP",
        "offers": [
            {
                "runner-id": int(runner_id),
                "side": order.side,
                "odds": order.odds,
                "stake": order.stake,
                "keep-in-play": False,
            }
        ],
    }


def matchbook_offer(order: OrderRequest, offer: dict[str, Any]) -> Fill:
    if offer.get("errors"):
        return Fill(order, "rejected", error=str(offer["errors"])[:200])
    stake = Decimal(str(offer.get("stake", order.stake)))
    remaining = Decimal(str(offer.get("remaining", stake)))
    matched = (stake - remaining).quantize(CENT)
    bets = offer.get("matched-bets") or []
    odds = None
    if bets:
        total = sum((Decimal(str(b["stake"])) for b in bets), Decimal(0))
        if total:
            weighted = sum((Decimal(str(b["stake"])) * Decimal(str(b["odds"])) for b in bets), 0)
            odds = (Decimal(weighted) / total).quantize(CENT)
    return Fill(order, status_for(order.stake, matched), matched, odds, str(offer.get("id", "")))


def _offer_in(response: httpx.Response) -> dict[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, dict) and "remaining" in body:
        return body
    offers = body.get("offers") if isinstance(body, dict) else None
    return offers[0] if offers else None


class MatchbookOrders:
    name = "matchbook"

    def __init__(
        self, http: httpx.AsyncClient, book: MatchbookAdapter, username: str, password: str
    ) -> None:
        self._http, self._book = http, book
        self._username, self._password = username, password
        self._token: str | None = None

    async def login(self) -> None:
        response = await self._http.post(
            MATCHBOOK_LOGIN, json={"username": self._username, "password": self._password}
        )
        response.raise_for_status()
        body = response.json()
        self._token = body.get("session-token") or body.get("sessionToken")
        if not self._token:
            raise RuntimeError("Matchbook login gave no session token")

    def _headers(self) -> dict[str, str]:
        return {"session-token": self._token or "", "content-type": "application/json"}

    async def place(self, order: OrderRequest, kill: bool = True) -> Fill:
        runner = self._book.runner_id(order.market_id, order.selection)
        if runner is None:
            return Fill(order, "rejected", error="no Matchbook runner for this market/side")
        if self._token is None:
            await self.login()
        start = time.perf_counter()
        response = await self._http.post(
            OFFERS_PATH,
            content=dumps_decimal(matchbook_body(order, runner)),
            headers=self._headers(),
        )
        if response.status_code >= 400:
            return Fill(order, "rejected", latency_ms=_ms(start), error=_error(response))
        offers = response.json().get("offers") or []
        if not offers:
            return Fill(order, "unknown", latency_ms=_ms(start), error="no offer in response")
        fill = matchbook_offer(order, offers[0])
        error = fill.error
        if kill and fill.status in ("partial", "unmatched") and fill.order_id:
            cancel = await self._http.delete(
                f"{OFFERS_PATH}/{fill.order_id}", headers=self._headers()
            )
            if cancel.status_code >= 400:
                # the remainder may still be resting: say so loudly
                error = f"unmatched part NOT cancelled ({_error(cancel)})"
            else:  # more may have matched before the cancel landed: take the final state
                final = _offer_in(cancel)
                if final is not None:
                    fill = matchbook_offer(order, final)
        ms = _ms(start)
        status = "unknown" if error and "NOT cancelled" in error else fill.status
        return Fill(order, status, fill.matched, fill.odds, fill.order_id, ms, error)
