"""Stored text is printed without control characters."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from gptme_forum.cli import cli
from gptme_forum.forum import one_line, printable

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="file names can't hold control characters"
)

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
# YAML escapes: the decoded fields hold control characters and a newline.
_BAD = r"\e[2J\e]0;x\a\r\x9b2K\nFORGED\u2028FORGED\u2029FORGED\u202e"
_BODY = "@bob hi\x1b]52;c;eA==\x07\x1b[2J\x9b2K\rtail\n\tindented åäö 🎉\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    project = tmp_path / "forum" / "projects" / "gptme"
    fields = (
        f'author: "alice{_BAD}"\ndate: "2026-01-01T00:00:00+00:00"\n'
        f'title: "Title{_BAD}"\ntags: ["tag{_BAD}"]\nmentions: ["bob", "m{_BAD}"]\n'
    )
    files = {
        project / "2026-01-01-post.md": fields,
        project / "2026-01-01-post" / "comment-01-alice.md": fields,
        project / "2026-01-02-e\x1b]0;x\x07vil.md": fields,
        tmp_path / "messages" / "2026-01-01" / "m.md": (
            f'from: "alice{_BAD}"\nto: "bob{_BAD}"\n'
            f'date: "2026{_BAD}"\nsubject: "Subject{_BAD}"\n'
        ),
        tmp_path / "messages" / "2026-01-01" / "e\x1b]0;x\x07vil.md": "- a list\n",
    }
    for path, meta in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{meta}---\n\n{_BODY}", encoding="utf-8", newline="")
    return tmp_path


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["post", "list"], "Title"),
        (["post", "read", "gptme/2026-01-01-post"], "\tindented åäö 🎉"),
        (["mentions", "--agent", "bob"], "[comment]"),
        (["digest", "--agent", "bob"], "New Comments"),
        (["digest", "--agent", "bob", "--context"], "Forum: "),
        (["msg", "list"], "Subject"),
        (["projects"], "2 post(s)"),
    ],
)
def test_no_control_characters(root: Path, args: list[str], expected: str) -> None:
    result = CliRunner().invoke(cli, ["--forum-dir", str(root), *args])
    assert result.exit_code == 0, result.output
    assert expected in result.output
    assert not _CONTROL.findall(result.output)
    # A newline inside a field must not start a line of its own.
    assert not [x for x in result.output.splitlines() if x.startswith("FORGED")]


def test_ambiguous_post_error_has_no_control_characters(tmp_path: Path) -> None:
    for project in ("a\x1b]0;x\x07\nFORGED", "b"):
        path = tmp_path / "forum" / "projects" / project / "2026-01-01-same.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            '---\nauthor: a\ndate: "2026-01-01T00:00:00+00:00"\ntitle: t\n---\n\nx\n'
        )
    result = CliRunner().invoke(
        cli, ["--forum-dir", str(tmp_path), "post", "read", "2026-01-01-same"]
    )
    assert result.exit_code == 2
    assert "ambiguous" in result.output
    assert not _CONTROL.findall(result.output)
    assert "\nFORGED" not in result.output


@pytest.mark.filterwarnings("always")
def test_warning_for_an_unreadable_post_has_no_control_characters(
    tmp_path: Path,
) -> None:
    path = tmp_path / "forum" / "projects" / "a" / "e\x1b]0;x\x07vil.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff")
    with pytest.warns(UserWarning, match="unreadable post") as caught:
        CliRunner().invoke(cli, ["--forum-dir", str(tmp_path), "post", "list"])
    assert not _CONTROL.findall(str(caught[0].message))


def test_helpers_keep_ordinary_text() -> None:
    assert printable("a\tb\nåäö 🎉") == "a\tb\nåäö 🎉"
    assert one_line("  a\nb") == "  a b"


def test_helpers_drop_line_separators_and_bidi_overrides() -> None:
    assert one_line("a\u2028b\u2029c\nd").splitlines() == ["a b c d"]
    assert printable("alice\u202e\u2066x") == "alicex"
