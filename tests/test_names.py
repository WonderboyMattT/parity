from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from parity.core.ai_match import ClaudeMatcher, Decision, candidate_pairs, resolve_unpaired
from parity.core.models import Event, VenueMarket
from parity.core.names import NameBook
from parity.core.scanner import pair_markets

T = datetime(2026, 12, 15, 19, 45, tzinfo=UTC)


def mk(venue: str, mid: str, home: str, away: str, line: str = "2.5") -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=mid,
        market_type="OVER_UNDER",
        line=D(line),
        commission=D("0"),
        event=Event(sport="football", home=home, away=away, starts_at=T),
    )


class FakeMatcher:
    def __init__(self, answer: bool, confident: bool = True) -> None:
        self.answer = answer
        self.confident = confident
        self.asked: list[tuple[Event, Event]] = []

    def decide(self, pairs: list[tuple[Event, Event]]) -> list[Decision]:
        self.asked.extend(pairs)
        return [Decision(same=self.answer, confident=self.confident) for _ in pairs]


def test_namebook_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "names.json"
    book = NameBook.load(path)
    assert not book.same_team("G-Osaka", "Gamba Osaka")
    book.add_team_pair("football", "G-Osaka", "Gamba Osaka")
    book.save()
    again = NameBook.load(path)
    assert again.same_team("Gamba Osaka", "G-Osaka")


def test_candidates_pick_best_unpaired_game_at_same_kickoff() -> None:
    bf = [mk("betfair", "b1", "G-Osaka", "Kashiwa"), mk("betfair", "b2", "Leeds", "Derby")]
    sm = [
        mk("smarkets", "s1", "Gamba Osaka", "Kashiwa Reysol"),
        mk("smarkets", "s2", "Hull", "Stoke"),
    ]
    pairs = candidate_pairs(bf + sm, NameBook.memory())
    assert [(a.home, b.home) for a, b in pairs] == [("G-Osaka", "Gamba Osaka")]


def test_candidates_with_three_venues_check_each_venue_pair() -> None:
    # Betfair and Matchbook agree on the name; Smarkets spells it differently.
    bf = [mk("betfair", "b1", "G-Osaka", "Kashiwa")]
    mb = [mk("matchbook", "m1", "G-Osaka", "Kashiwa")]
    sm = [mk("smarkets", "s1", "Gamba Osaka", "Kashiwa Reysol")]
    pairs = candidate_pairs(bf + mb + sm, NameBook.memory())
    venue_pairs = sorted(tuple(sorted((x.home, y.home))) for x, y in pairs)
    assert len(pairs) == 2  # betfair-smarkets and matchbook-smarkets, not betfair-matchbook
    assert venue_pairs == [("G-Osaka", "Gamba Osaka"), ("G-Osaka", "Gamba Osaka")]


def test_resolve_learns_names_and_pairing_uses_them() -> None:
    markets = [
        mk("betfair", "b1", "Paris St-G", "Mamelodi Sundowns"),
        mk("smarkets", "s1", "PSG", "Mamelodi Sundowns"),
    ]
    book = NameBook.memory()
    assert pair_markets(markets, book) == []
    matcher = FakeMatcher(answer=True)
    stats = resolve_unpaired(markets, book, matcher)
    assert (stats.asked, stats.matched) == (1, 1)
    assert len(pair_markets(markets, book)) == 1


def test_resolve_remembers_no_and_never_asks_twice() -> None:
    markets = [
        mk("betfair", "b1", "Odisha", "Sporting Club Delhi"),
        mk("smarkets", "s1", "Odisha FC", "Hyderabad FC"),
    ]
    book = NameBook.memory()
    matcher = FakeMatcher(answer=False)
    first = resolve_unpaired(markets, book, matcher)
    assert (first.asked, first.matched, first.rejected) == (1, 0, 1)
    assert resolve_unpaired(markets, book, matcher).asked == 0
    assert len(matcher.asked) == 1
    assert pair_markets(markets, book) == []


class FakeMessages:
    def __init__(self, parsed: Any) -> None:
        self.parsed = parsed
        self.kwargs: dict[str, Any] = {}

    def parse(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return SimpleNamespace(stop_reason="end_turn", parsed_output=self.parsed)


def test_claude_matcher_maps_answers_in_order() -> None:
    from parity.core.ai_match import Answer, Answers

    parsed = Answers(
        answers=[Answer(id=1, same=False, confident=True), Answer(id=0, same=True, confident=True)]
    )
    messages = FakeMessages(parsed)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    matcher = ClaudeMatcher(client, model="claude-opus-5-5")
    a = Event(sport="football", home="PSG", away="Mamelodi Sundowns", starts_at=T)
    b = Event(sport="football", home="Paris St-G", away="Mamelodi Sundowns", starts_at=T)
    c = Event(sport="football", home="Odisha", away="Sporting Club Delhi", starts_at=T)
    d = Event(sport="football", home="Odisha FC", away="Hyderabad FC", starts_at=T)
    out = matcher.decide([(a, b), (c, d)])
    assert [x.same for x in out] == [True, False]
    assert messages.kwargs["model"] == "claude-opus-5-5"
    assert "Paris St-G" in str(messages.kwargs["messages"])


def test_claude_matcher_refusal_means_no() -> None:
    messages = FakeMessages(None)
    messages.parse = lambda **kw: SimpleNamespace(stop_reason="refusal", parsed_output=None)  # type: ignore[method-assign]
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    a = Event(sport="football", home="A", away="B", starts_at=T)
    out = ClaudeMatcher(client, model="claude-opus-5-5").decide([(a, a)])
    assert [x.same for x in out] == [False]


def test_unsure_or_failed_answers_are_not_remembered() -> None:
    markets = [
        mk("betfair", "b1", "G-Osaka", "Kashiwa"),
        mk("smarkets", "s1", "Gamba Osaka", "Kashiwa Reysol"),
    ]
    book = NameBook.memory()
    matcher = FakeMatcher(answer=False, confident=False)
    stats = resolve_unpaired(markets, book, matcher)
    assert (stats.asked, stats.matched, stats.rejected, stats.unsure) == (1, 0, 0, 1)
    resolve_unpaired(markets, book, matcher)
    assert len(matcher.asked) == 2  # asked again next run


def test_claude_matcher_counts_failed_batches() -> None:
    messages = FakeMessages(None)
    messages.parse = lambda **kw: SimpleNamespace(stop_reason="max_tokens", parsed_output=None)  # type: ignore[method-assign]
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    a = Event(sport="football", home="A", away="B", starts_at=T)
    matcher = ClaudeMatcher(client, model="claude-opus-5-5")
    matcher.decide([(a, a)])
    assert matcher.failures == ["max_tokens"]
