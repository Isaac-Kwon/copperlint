"""``copperlint install-skills`` into a temporary folder only."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.cli import main
from copperlint.tools.skills_cli import default_dest, skills_source


def test_skills_have_front_matter_name_and_description() -> None:
    folders = [d for d in skills_source().iterdir() if (d / "SKILL.md").is_file()]
    assert "copperlint-planner" in {d.name for d in folders}
    for d in folders:
        text = (d / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\n")
        head = text.split("---\n")[1]
        assert f"name: {d.name}\n" in head
        assert "description: " in head


def test_install_copies_and_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dest = tmp_path / "skills"
    assert main(["install-skills", "--dest", str(dest)]) == 0
    out = capsys.readouterr().out
    assert "installed copperlint-planner" in out
    assert "claude mcp add copperlint -- copperlint mcp-stdio" in out
    skill = dest / "copperlint-planner"
    assert (skill / "SKILL.md").is_file()
    assert (skill / "references" / "intent-sections.md").is_file()


def test_existing_skill_is_not_overwritten_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "skills"
    mine = dest / "copperlint-planner" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("my edit", encoding="utf-8")
    assert main(["install-skills", "--dest", str(dest), "--only", "copperlint-planner"]) == 0
    assert "skipped   copperlint-planner" in capsys.readouterr().out
    assert mine.read_text(encoding="utf-8") == "my edit"
    assert main(["install-skills", "--dest", str(dest), "--only", "copperlint-planner", "--force"]) == 0
    assert "updated   copperlint-planner" in capsys.readouterr().out
    assert mine.read_text(encoding="utf-8").startswith("---\n")


def test_print_dir_and_unknown_skill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["install-skills", "--dest", str(tmp_path / "x"), "--print-dir"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "x")
    assert not (tmp_path / "x").exists()
    assert main(["install-skills", "--dest", str(tmp_path / "y"), "--only", "nope"]) == 2
    assert not (tmp_path / "y").exists()


def test_default_dest_follows_the_claude_config_dir() -> None:
    assert default_dest({"CLAUDE_CONFIG_DIR": "/c"}) == Path("/c") / "skills"
    assert default_dest({"HOME": "/h"}) == Path("/h") / ".claude" / "skills"
