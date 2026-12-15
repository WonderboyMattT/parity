"""Learned name equivalences (teams now, players later), stored as reviewable JSON.

Each confirmed pair is kept by kind ("football", later "player"), plus a list of
game pairings that were checked and rejected so they are never asked about again.
Edit the file by hand to correct a decision.
"""

import json
from pathlib import Path
from typing import Any

from parity.core.matching import normalise_team

DEFAULT_PATH = Path("data/names.json")


class NameBook:
    def __init__(self, path: Path | None, data: dict[str, Any]) -> None:
        self._path = path
        self._pairs: dict[str, list[list[str]]] = data.get("pairs", {})
        self._rejected: list[str] = data.get("rejected", [])
        self._index = {frozenset((a, b)) for pairs in self._pairs.values() for a, b in pairs}
        self._rejected_set = set(self._rejected)

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "NameBook":
        data = json.loads(path.read_text()) if path.exists() else {}
        return cls(path, data)

    @classmethod
    def memory(cls) -> "NameBook":
        return cls(None, {})

    def same_team(self, a: str, b: str) -> bool:
        return frozenset((normalise_team(a), normalise_team(b))) in self._index

    def add_team_pair(self, kind: str, a: str, b: str) -> None:
        na, nb = normalise_team(a), normalise_team(b)
        if na == nb or frozenset((na, nb)) in self._index:
            return
        self._pairs.setdefault(kind, []).append(sorted([na, nb]))
        self._index.add(frozenset((na, nb)))

    def is_rejected(self, key: str) -> bool:
        return key in self._rejected_set

    def add_rejected(self, key: str) -> None:
        if key not in self._rejected_set:
            self._rejected.append(key)
            self._rejected_set.add(key)

    def save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        body = {"pairs": self._pairs, "rejected": self._rejected}
        self._path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
