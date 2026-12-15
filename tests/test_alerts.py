import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx

from parity.alerts import Alerter, format_alert
from parity.core.models import Event
from parity.core.scanner import Leg, Opportunity

T0 = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
GAME = Event(sport="football", home="Peterborough", away="Notts County", starts_at=T0)


def opp(profit: str, odds: str = "3.9") -> Opportunity:
    return Opportunity(
        event=GAME,
        line=D("1.5"),
        kind="back_lay",
        legs=(
            Leg("matchbook", "m1", "under", "back", D(odds), D("230")),
            Leg("smarkets", "s1", "under", "lay", D("3.80"), D("100")),
        ),
        profit_pct=D(profit),
    )


def test_only_alerts_above_threshold() -> None:
    alerter = Alerter("https://ntfy.sh/x", min_profit_pct=D("0.5"))
    picked = alerter.select([opp("1.2"), opp("0.4"), opp("-0.7")], now=T0)
    assert [o.profit_pct for o in picked] == [D("1.2")]


def test_same_arb_not_repeated_within_window() -> None:
    alerter = Alerter("https://ntfy.sh/x", min_profit_pct=D("0"))
    assert len(alerter.select([opp("1.0")], now=T0)) == 1
    assert alerter.select([opp("1.1")], now=T0 + timedelta(minutes=10)) == []
    assert len(alerter.select([opp("1.0")], now=T0 + timedelta(minutes=31))) == 1


def test_price_change_counts_as_new_arb() -> None:
    alerter = Alerter("https://ntfy.sh/x", min_profit_pct=D("0"))
    alerter.select([opp("1.0")], now=T0)
    assert len(alerter.select([opp("2.0", odds="4.0")], now=T0)) == 1


def test_format_mentions_game_legs_and_profit() -> None:
    text = format_alert(opp("1.25"))
    assert "+1.25%" in text
    assert "Peterborough v Notts County" in text
    assert "O/U 1.5" in text
    assert "back under @ 3.9 on matchbook" in text
    assert "lay under @ 3.80 on smarkets" in text


async def test_send_plain_text_for_ntfy() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    alerter = Alerter("https://ntfy.sh/parity-abc", min_profit_pct=D("0"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    await alerter.send([opp("1.25")], http)
    assert sent[0].url == "https://ntfy.sh/parity-abc"
    assert "+1.25%" in sent[0].content.decode()
    assert sent[0].headers["Title"] == "Parity arb +1.25%"


async def test_send_json_for_discord() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(204)

    alerter = Alerter("https://discord.com/api/webhooks/1/abc", min_profit_pct=D("0"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    await alerter.send([opp("1.25")], http)
    assert "+1.25%" in json.loads(sent[0].content)["content"]


async def test_send_failure_is_reported_not_raised() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    alerter = Alerter("https://ntfy.sh/x", min_profit_pct=D("0"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    errors = await alerter.send([opp("1.25")], http)
    assert errors == 1


async def test_no_url_means_no_alerts() -> None:
    alerter = Alerter("", min_profit_pct=D("0"))
    assert alerter.select([opp("5")], now=T0) == []
