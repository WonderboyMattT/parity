from pathlib import Path

from parity.scope import DEFAULT_PATH, load_competitions


def test_reads_names_and_skips_comments(tmp_path: Path) -> None:
    path = tmp_path / "c.txt"
    path.write_text("# header\nEnglish Premier League\n\n  Spanish La Liga  # top\n")
    assert load_competitions(path) == {"English Premier League", "Spanish La Liga"}


def test_missing_file_means_everything(tmp_path: Path) -> None:
    assert load_competitions(tmp_path / "nope.txt") == frozenset()


def test_shipped_list_has_premier_league() -> None:
    root = Path(__file__).resolve().parent.parent
    assert "English Premier League" in load_competitions(root / DEFAULT_PATH)
