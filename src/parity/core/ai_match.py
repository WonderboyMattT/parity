"""AI fallback for names the rules can't match (teams now; players later).

Flow: the rules in core/matching.py run first. For games still unpaired, we pick the
most similar unpaired game on the other venue at the same kick-off and ask Claude
whether they are the same fixture. Yes answers become learned team pairs in the
NameBook; no answers are remembered so the same pairing is never asked again.
"""

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import combinations
from typing import Any, Protocol

from pydantic import BaseModel

from parity.core.matching import _SQUAD_TOKENS, KICKOFF_TOLERANCE, normalise_team, same_event
from parity.core.models import Event, VenueMarket
from parity.core.names import NameBook

MIN_SIMILARITY = 0.4
BATCH_SIZE = 25
MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """You match sports fixtures listed by two betting exchanges.
Each venue may abbreviate, translate or reorder team names (e.g. "Paris St-G" = "PSG",
"G-Osaka" = "Gamba Osaka"). For each numbered pair, decide whether both lines are the
same real-world match: same two teams, same home/away order, same squad level.
A youth (U21, U23), women's, reserve or B team is never the same as the senior team.
If one team clearly differs, answer same=false. Set confident=false whenever you are
not sure; unsure answers are treated as no."""


@dataclass(frozen=True)
class Decision:
    same: bool
    confident: bool


@dataclass
class ResolveStats:
    asked: int = 0
    matched: int = 0  # confident yes: team names learned
    rejected: int = 0  # confident no: remembered, never asked again
    unsure: int = 0  # low confidence or failed call: asked again next run
    matched_games: list[str] = field(default_factory=list)


class Matcher(Protocol):
    def decide(self, pairs: list[tuple[Event, Event]]) -> list[Decision]: ...


class Answer(BaseModel):
    id: int
    same: bool
    confident: bool


class Answers(BaseModel):
    answers: list[Answer]


def _game_key(venue: str, e: Event) -> str:
    return f"{venue}:{e.home}|{e.away}|{e.starts_at:%Y-%m-%dT%H:%M}"


def _pair_key(va: str, a: Event, vb: str, b: Event) -> str:
    return "::".join(sorted([_game_key(va, a), _game_key(vb, b)]))


def _squad(name: str) -> set[str]:
    return set(normalise_team(name).split()) & _SQUAD_TOKENS


def _similarity(a: Event, b: Event) -> float:
    if _squad(a.home) != _squad(b.home) or _squad(a.away) != _squad(b.away):
        return 0.0
    home = SequenceMatcher(None, normalise_team(a.home), normalise_team(b.home)).ratio()
    away = SequenceMatcher(None, normalise_team(a.away), normalise_team(b.away)).ratio()
    return (home + away) / 2


def _unpaired_games(markets: list[VenueMarket], book: NameBook) -> dict[str, list[Event]]:
    games: dict[str, dict[str, Event]] = {}
    for m in markets:
        games.setdefault(m.venue, {})[_game_key(m.venue, m.event)] = m.event
    out: dict[str, list[Event]] = {}
    for venue, events in games.items():
        others = [e for v, es in games.items() if v != venue for e in es.values()]
        out[venue] = [e for e in events.values() if not any(same_event(e, o, book) for o in others)]
    return out


def candidate_pairs(markets: list[VenueMarket], book: NameBook) -> list[tuple[Event, Event]]:
    """Best-matching unpaired game on the other venue at the same kick-off, one each."""
    unpaired = _unpaired_games(markets, book)
    pairs: list[tuple[Event, Event]] = []
    for va, vb in combinations(sorted(unpaired), 2):
        scored = []
        for a in unpaired[va]:
            for b in unpaired[vb]:
                if abs(a.starts_at - b.starts_at) > KICKOFF_TOLERANCE:
                    continue
                if book.is_rejected(_pair_key(va, a, vb, b)):
                    continue
                score = _similarity(a, b)
                if score >= MIN_SIMILARITY:
                    scored.append((score, a, b))
        used: set[int] = set()
        for _, a, b in sorted(scored, key=lambda t: t[0], reverse=True):
            if id(a) in used or id(b) in used:
                continue
            used.update((id(a), id(b)))
            pairs.append((a, b))
    return pairs


def resolve_unpaired(markets: list[VenueMarket], book: NameBook, matcher: Matcher) -> ResolveStats:
    """Ask about likely pairs and record confident answers in the book."""
    venues: dict[int, str] = {}
    for m in markets:
        venues.setdefault(id(m.event), m.venue)
    stats = ResolveStats()
    pairs = candidate_pairs(markets, book)
    if not pairs:
        return stats
    stats.asked = len(pairs)
    for (a, b), decision in zip(pairs, matcher.decide(pairs), strict=True):
        if not decision.confident:
            stats.unsure += 1
        elif decision.same:
            book.add_team_pair(a.sport, a.home, b.home)
            book.add_team_pair(a.sport, a.away, b.away)
            stats.matched += 1
            stats.matched_games.append(f"{a.home} v {a.away} = {b.home} v {b.away}")
        else:
            book.add_rejected(_pair_key(venues[id(a)], a, venues[id(b)], b))
            stats.rejected += 1
    book.save()
    return stats


class ClaudeMatcher:
    """Asks Claude in batches, with structured output. Refusals and gaps count as no."""

    def __init__(self, client: Any, model: str = MODEL) -> None:
        self._client = client
        self._model = model
        self.failures: list[str] = []  # stop reasons of batches with no usable answer

    @classmethod
    def from_api_key(cls, api_key: str = "", model: str = MODEL) -> "ClaudeMatcher":
        import anthropic

        client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        return cls(client, model)

    def decide(self, pairs: list[tuple[Event, Event]]) -> list[Decision]:
        out: list[Decision] = []
        for i in range(0, len(pairs), BATCH_SIZE):
            out.extend(self._decide_batch(pairs[i : i + BATCH_SIZE]))
        return out

    def _decide_batch(self, pairs: list[tuple[Event, Event]]) -> list[Decision]:
        lines = [
            f"{n}. kick-off {a.starts_at:%Y-%m-%d %H:%M} UTC | "
            f"A: {a.home} v {a.away} | B: {b.home} v {b.away}"
            for n, (a, b) in enumerate(pairs)
        ]
        response = self._client.beta.messages.parse(
            model=self._model,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_format=Answers,
            messages=[{"role": "user", "content": "\n".join(lines)}],
        )
        no = Decision(same=False, confident=False)
        if response.stop_reason == "refusal" or response.parsed_output is None:
            self.failures.append(str(response.stop_reason))
            return [no] * len(pairs)
        by_id = {a.id: Decision(a.same, a.confident) for a in response.parsed_output.answers}
        return [by_id.get(n, no) for n in range(len(pairs))]
