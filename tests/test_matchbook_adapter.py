import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest

from parity.venues.matchbook import MatchbookAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "matchbook"
HUDDERSFIELD_25 = "35129936616901002"


def load(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


class FakeMatchbook:
    def __init__(self, expire_first: bool = False) -> None:
        self.requests: list[httpx.Request] = []
        self.logins = 0
        self.expire_first = expire_first

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/bpapi/rest/security/session" and request.method == "POST":
            self.logins += 1
            return httpx.Response(200, json={"session-token": f"tok{self.logins}"})
        if request.headers.get("session-token") is None:
            return httpx.Response(401)
        if self.expire_first and request.headers["session-token"] == "tok1":
            return httpx.Response(401)
        if path == "/edge/rest/events":
            return httpx.Response(200, json=load("events.json"))
        return httpx.Response(404)


def make(fake: FakeMatchbook) -> MatchbookAdapter:
    http = httpx.AsyncClient(
        base_url="https://api.matchbook.com/", transport=httpx.MockTransport(fake)
    )
    return MatchbookAdapter(http, "user", "pass", pause=0)


async def test_list_markets_only_full_time_totals() -> None:
    adapter = make(FakeMatchbook())
    markets = await adapter.list_markets()
    # 1 line for Al Bukayriyah, 8 for Huddersfield, plus each game's match odds;
    # no outright or 1st-half totals
    assert len(markets) == 11
    assert sum(m.market_type == "MATCH_ODDS" for m in markets) == 2
    markets = [m for m in markets if m.market_type != "MATCH_ODDS"]
    assert all(m.market_type == "OVER_UNDER" for m in markets)
    assert all(m.venue == "matchbook" for m in markets)
    hudd = [m for m in markets if m.event.home == "Huddersfield Town U21"]
    assert sorted(m.line for m in hudd if m.line is not None) == [
        D("1.5"),
        D("2.5"),
        D("3.5"),
        D("4.5"),
        D("5.5"),
        D("6.5"),
        D("7.5"),
        D("8.5"),
    ]
    assert hudd[0].event.away == "Bolton Wanderers FC U21"
    assert hudd[0].event.starts_at == datetime(2026, 12, 15, 13, 0, tzinfo=UTC)
    assert hudd[0].commission == D("0.02")


async def test_list_markets_asks_for_soccer_without_prices() -> None:
    fake = FakeMatchbook()
    await make(fake).list_markets()
    events_call = [r for r in fake.requests if r.url.path == "/edge/rest/events"][0]
    assert events_call.url.params["sport-ids"] == "15"
    assert events_call.url.params["include-prices"] == "false"
    assert fake.logins == 1


async def test_get_quotes_best_back_and_lay() -> None:
    fake = FakeMatchbook()
    adapter = make(fake)
    await adapter.list_markets()
    quotes = await adapter.get_quotes([HUDDERSFIELD_25])
    by_sel = {q.selection: q for q in quotes}
    assert set(by_sel) == {"over", "under"}
    over = by_sel["over"]
    assert (over.back_price, over.back_size) == (D("1.35"), D("14.00"))
    assert (over.lay_price, over.lay_size) == (D("1.38"), D("20.95"))
    under = by_sel["under"]
    assert (under.back_price, under.lay_price) == (D("3.65"), D("3.9"))
    assert all(q.venue_market_id == HUDDERSFIELD_25 for q in quotes)
    price_call = [r for r in fake.requests if r.url.path == "/edge/rest/events"][-1]
    assert price_call.url.params["ids"] == "35120994246800002"
    assert price_call.url.params["include-prices"] == "true"


async def test_get_quotes_one_sided_and_empty_books() -> None:
    adapter = make(FakeMatchbook())
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["35133954283900002", "35138237298900023"])  # 7.5, 8.5
    by_key = {(q.venue_market_id, q.selection): q for q in quotes}
    over_75 = by_key[("35133954283900002", "over")]
    assert over_75.back_price == D("34") and over_75.lay_price is None
    under_75 = by_key[("35133954283900002", "under")]
    assert under_75.back_price is None and under_75.lay_price == D("1.04")
    empty = by_key[("35138237298900023", "over")]
    assert empty.back_price is None and empty.lay_price is None


async def test_get_quotes_unknown_ids_make_no_request() -> None:
    fake = FakeMatchbook()
    adapter = make(fake)
    assert await adapter.get_quotes(["nope"]) == []
    assert fake.requests == []


async def test_logs_in_again_when_session_expires() -> None:
    fake = FakeMatchbook(expire_first=True)
    markets = await make(fake).list_markets()
    assert len(markets) == 11
    assert fake.logins == 2


async def test_login_failure_raises() -> None:
    def deny(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"errors": [{"messages": ["bad credentials"]}]})

    http = httpx.AsyncClient(
        base_url="https://api.matchbook.com/", transport=httpx.MockTransport(deny)
    )
    with pytest.raises(httpx.HTTPStatusError):
        await MatchbookAdapter(http, "user", "wrong", pause=0).list_markets()


def test_commission_comes_from_settings() -> None:
    from parity.config import Settings

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        matchbook_username="u",
        matchbook_password="p",
        matchbook_commission=D("0"),
    )
    assert MatchbookAdapter.from_settings(settings).commission == D("0")
    default = Settings(_env_file=None, matchbook_username="u", matchbook_password="p")  # type: ignore[call-arg]
    assert MatchbookAdapter.from_settings(default).commission == D("0.02")


async def test_get_quotes_skips_suspended_markets() -> None:
    fake = FakeMatchbook()
    adapter = make(fake)
    await adapter.list_markets()
    original = fake.__call__

    def suspended(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.params.get("include-prices") == "true":
            body = json.loads(response.content)
            for event in body["events"]:
                for market in event["markets"]:
                    market["status"] = "suspended"
            return httpx.Response(200, json=body)
        return response

    adapter._http = httpx.AsyncClient(
        base_url="https://api.matchbook.com/", transport=httpx.MockTransport(suspended)
    )
    assert await adapter.get_quotes([HUDDERSFIELD_25]) == []


async def test_get_quotes_includes_depth_and_asks_for_three_levels() -> None:
    fake = FakeMatchbook()
    adapter = make(fake)
    await adapter.list_markets()
    quotes = await adapter.get_quotes([HUDDERSFIELD_25])
    over = next(q for q in quotes if q.selection == "over")
    assert over.back_depth[0] == (D("1.35"), D("14.00"))
    assert over.lay_depth[0] == (D("1.38"), D("20.95"))
    price_call = [r for r in fake.requests if r.url.path == "/edge/rest/events"][-1]
    assert price_call.url.params["price-depth"] == "3"
