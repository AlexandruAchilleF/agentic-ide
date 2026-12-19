"""Tests for the ``context-engine explain`` demo command."""

from pathlib import Path

import pytest

from context_engine import Target
from context_engine.cli import main, parse_target


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a/b.py", Target(path="a/b.py")),
        ("a/b.py::Worker.run", Target(path="a/b.py", symbol="Worker.run")),
        ("a/b.py:42", Target(path="a/b.py", line=42)),
    ],
)
def test_parse_target(text: str, expected: Target) -> None:
    assert parse_target(text) == expected


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "models.py").write_text(
        "class Cart:\n    def total(self):\n        return 0\n"
    )
    (tmp_path / "service.py").write_text(
        "from models import Cart\n\n\ndef checkout():\n    return Cart().total()\n"
    )
    return tmp_path


def test_explain_shows_choices_reasons_and_savings(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["explain", "models.py::Cart.total", "--root", str(repo)])

    out = capsys.readouterr().out
    assert code == 0
    assert "target method Cart.total" in out
    assert "imports the target and uses total" in out
    assert "Used " in out
    assert "Whole repository:" in out


def test_explain_lists_what_the_budget_left_out(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["explain", "service.py", "--budget", "20", "--root", str(repo)])

    out = capsys.readouterr().out
    assert "Left out, did not fit the budget:" in out


def test_explain_with_a_query_only(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["explain", "--query", "checkout", "--root", str(repo)]) == 0
    assert "mentions 'checkout'" in capsys.readouterr().out


def test_a_bad_path_is_a_one_line_error(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["explain", "missing.py", "--root", str(repo)])

    assert code == 2
    assert "is not a file in the project" in capsys.readouterr().err
