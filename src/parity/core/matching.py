"""Cross-venue event matching. Each venue names teams and events differently.

Start simple (normalised names + kick-off window), then add an alias table
backed by the `events` / `venue_markets` tables as mismatches are found.
"""

import re
import unicodedata
from datetime import timedelta

from parity.core.models import Event

_SUFFIXES = re.compile(r"\b(fc|afc|cf|sc|the)\b")
KICKOFF_TOLERANCE = timedelta(minutes=15)


def normalise_team(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", "and")
    s = _SUFFIXES.sub("", s)
    s = re.sub(r"[^a-z0-9 ]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def same_event(a: Event, b: Event) -> bool:
    return (
        a.sport == b.sport
        and normalise_team(a.home) == normalise_team(b.home)
        and normalise_team(a.away) == normalise_team(b.away)
        and abs(a.starts_at - b.starts_at) <= KICKOFF_TOLERANCE
    )
