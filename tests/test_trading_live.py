import json
from decimal import Decimal as D
from typing import Any

import httpx

from parity.trading.live import (
    MatchbookOrders,
    SmarketsOrders,
    dumps_decimal,
    smarkets_body,
    smarkets_price,
    smarkets_quantity,
    worst_odds,
)
from parity.trading.orders import OrderRequest


def test_smarkets_price_gives_one_tick_of_slack() -> None:
    # 3.51 is what the read adapter shows for 2849 and 2850 alike
    assert smarkets_price(D("3.51"), "back") == 2850
    assert smarkets_price(D("3.50"), "lay") == 2857


def test_smarkets_exact_tick_gets_no_slack() -> None:
    assert smarkets_price(D("2.00"), "back") == 5000
    assert smarkets_price(D(10000) / D(2850), "back") == 2850  # already a tick: idempotent


def test_worst_odds_is_what_the_limit_allows() -> None:
    # back 3.51 may fill at 2850 bps = 3.5088 odds
    assert worst_odds("smarkets", D("3.51"), "back") == D(10000) / D(2850)
    assert worst_odds("smarkets", D("3.50"), "lay") == D(10000) / D(2857)
    assert smarkets_price(worst_odds("smarkets", D("3.51"), "back"), "back") == 2850
    assert worst_odds("matchbook", D("3.51"), "back") == D("3.51")


def test_smarkets_quantity_is_payout_units() -> None:
    # £5 at 50% pays out £10 = 100000 units
    assert smarkets_quantity(D("5"), 5000) == 100000
    # rounds down: never more stake than asked
    assert smarkets_quantity(D("1"), 3333) == 30003


def test_smarkets_body_sides_and_types() -> None:
    back = OrderRequest("smarkets", "m1", "over", "back", D("2.0"), D("5"))
    body = smarkets_body(back, "c1", kill=True)
    assert body["side"] == "buy" and body["type"] == "immediate_or_cancel"
    lay = OrderRequest("smarkets", "m1", "over", "lay", D("2.0"), D("5"))
    assert smarkets_body(lay, "c1", kill=False)["side"] == "sell"
    assert smarkets_body(lay, "c1", kill=False)["type"] == "good_til_halted"


def test_dumps_decimal_keeps_exact_numbers() -> None:
    assert json.loads(dumps_decimal({"odds": D("2.10")})) == {"odds": 2.1}
    assert dumps_decimal({"stake": D("0.10"), "s": "x"}) == '{"stake": 0.10, "s": "x"}'


class SmBook:
    def contract_id(self, market_id: str, selection: str) -> str | None:
        return "c-over" if (market_id, selection) == ("m1", "over") else None


class MbBook:
    def runner_id(self, market_id: str, selection: str) -> str | None:
        return "77" if (market_id, selection) == ("m1", "over") else None


def client(handler: Any, base: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(handler))


async def test_smarkets_logs_in_then_places() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if request.url.path.endswith("/sessions/"):
            return httpx.Response(200, json={"token": "tok"})
        assert request.headers["Authorization"] == "Session-Token tok"
        return httpx.Response(
            200, json={"order_id": "o1", "total_executed_quantity": body["quantity"]}
        )

    orders = SmarketsOrders(client(handler, "https://x/v3/"), SmBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("smarkets", "m1", "over", "back", D("2.0"), D("5")))
    assert [p for p, _ in seen] == ["/v3/sessions/", "/v3/orders/"]
    assert seen[1][1]["contract_id"] == "c-over"
    assert fill.status == "matched" and fill.order_id == "o1"
    assert D("4.99") <= fill.matched <= D("5")


async def test_smarkets_rejection_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sessions/"):
            return httpx.Response(200, json={"token": "tok"})
        return httpx.Response(400, json={"error_type": "INSUFFICIENT_FUNDS"})

    orders = SmarketsOrders(client(handler, "https://x/v3/"), SmBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("smarkets", "m1", "over", "back", D("2.0"), D("5")))
    assert fill.status == "rejected" and "INSUFFICIENT_FUNDS" in (fill.error or "")


async def test_smarkets_unknown_contract_never_sends() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not send")

    orders = SmarketsOrders(client(handler, "https://x/v3/"), SmBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("smarkets", "m9", "over", "back", D("2.0"), D("5")))
    assert fill.status == "rejected"


def mb_handler(offer: dict[str, Any], cancelled: dict[str, Any] | None, calls: list[str]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/security/session"):
            return httpx.Response(200, json={"session-token": "tok"})
        assert request.headers["session-token"] == "tok"
        if request.method == "POST":
            sent = json.loads(request.content)["offers"][0]
            assert sent["runner-id"] == 77 and sent["side"] == "back"
            return httpx.Response(200, json={"offers": [offer]})
        if cancelled is None:
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(200, json=cancelled)

    return handler


async def test_matchbook_full_fill_needs_no_cancel() -> None:
    calls: list[str] = []
    offer = {"id": 5, "stake": 5, "remaining": 0, "matched-bets": [{"stake": 5, "odds": 2.1}]}
    http = client(mb_handler(offer, None, calls), "https://mb/")
    orders = MatchbookOrders(http, MbBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("matchbook", "m1", "over", "back", D("2.1"), D("5")))
    assert (fill.status, fill.matched, fill.odds) == ("matched", D("5.00"), D("2.10"))
    assert not any(c.startswith("DELETE") for c in calls)


async def test_matchbook_kill_cancels_remainder_and_reads_final_state() -> None:
    calls: list[str] = []
    offer = {"id": 5, "stake": 5, "remaining": 5}
    final = {"id": 5, "stake": 5, "remaining": 3, "matched-bets": [{"stake": 2, "odds": 2.1}]}
    http = client(mb_handler(offer, final, calls), "https://mb/")
    orders = MatchbookOrders(http, MbBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("matchbook", "m1", "over", "back", D("2.1"), D("5")))
    assert "DELETE /edge/rest/v2/offers/5" in calls
    assert (fill.status, fill.matched) == ("partial", D("2.00"))


async def test_matchbook_failed_cancel_is_unknown() -> None:
    calls: list[str] = []
    offer = {"id": 5, "stake": 5, "remaining": 5}
    http = client(mb_handler(offer, None, calls), "https://mb/")
    orders = MatchbookOrders(http, MbBook(), "u", "p")  # type: ignore[arg-type]
    fill = await orders.place(OrderRequest("matchbook", "m1", "over", "back", D("2.1"), D("5")))
    assert fill.status == "unknown" and "NOT cancelled" in (fill.error or "")
