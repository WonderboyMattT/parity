"""Cross-venue event matching. Each venue names teams and events differently.

Start simple (normalised names + kick-off window), then add an alias table
backed by the `events` / `venue_markets` tables as mismatches are found.
"""

import re
import unicodedata
from datetime import timedelta
from difflib import SequenceMatcher
from typing import Protocol

from parity.core.models import Event

_SUFFIXES = re.compile(r"\b(fc|afc|cf|sc|the)\b")
KICKOFF_TOLERANCE = timedelta(minutes=15)

# Venue spellings -> one canonical name (after normalising). Grow this from the
# "unpaired" list the scanner prints.
ALIASES = {
    "man utd": "manchester united",
    "man united": "manchester united",
    "man city": "manchester city",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "wolves": "wolverhampton wanderers",
    "nottm forest": "nottingham forest",
    "notts forest": "nottingham forest",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "brighton": "brighton and hove albion",
    "leeds": "leeds united",
    "sheff utd": "sheffield united",
    "sheff wed": "sheffield wednesday",
}


def normalise_team(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", "and")
    s = _SUFFIXES.sub("", s)
    s = re.sub(r"[^a-z0-9 ]", "", s)
    s = re.sub(r"\butd\b", "united", s)
    s = re.sub(r"\b(w|womens|ladies)\b", "women", s)
    s = re.sub(r"(?<= )(17|18|19|20|21|23)$", r"u\1", s)  # "Dortmund 21" -> "dortmund u21"
    s = re.sub(r"\s+", " ", s).strip()
    return ALIASES.get(s, s)


# Tokens that mark a different team (youth, women, reserves): must agree exactly.
_SQUAD_TOKENS = {"u17", "u18", "u19", "u20", "u21", "u23", "women", "w", "ii", "b", "reserves"}
FUZZY_RATIO = 0.9


class KnownNames(Protocol):
    """Learned equivalences, e.g. parity.core.names.NameBook."""

    def same_team(self, a: str, b: str) -> bool: ...


def same_team(a: str, b: str, known: KnownNames | None = None) -> bool:
    na, nb = normalise_team(a), normalise_team(b)
    if na == nb or (known is not None and known.same_team(a, b)):
        return True
    ta, tb = set(na.split()), set(nb.split())
    if ta & _SQUAD_TOKENS != tb & _SQUAD_TOKENS:
        return False
    # "bradford" vs "bradford city": one name contained in the other, same first word
    if (ta <= tb or tb <= ta) and na.split()[0] == nb.split()[0]:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= FUZZY_RATIO


def same_event(a: Event, b: Event, known: KnownNames | None = None) -> bool:
    return (
        a.sport == b.sport
        and abs(a.starts_at - b.starts_at) <= KICKOFF_TOLERANCE
        and same_team(a.home, b.home, known)
        and same_team(a.away, b.away, known)
    )
