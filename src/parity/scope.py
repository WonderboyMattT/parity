"""Which competitions to scan: a plain text list in config/competitions.txt."""

from pathlib import Path

DEFAULT_PATH = Path("config/competitions.txt")


def load_competitions(path: Path = DEFAULT_PATH) -> frozenset[str]:
    """Competition names, one per line; blank lines and # comments ignored. No file = all."""
    if not path.exists():
        return frozenset()
    names = (line.split("#", 1)[0].strip() for line in path.read_text().splitlines())
    return frozenset(n for n in names if n)
