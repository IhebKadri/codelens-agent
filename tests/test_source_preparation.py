"""Source picker helpers used by the CLI and the guided UI."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from codelens.config import Config
from codelens.workspace import (
    clone_github_repo,
    github_ref,
    parse_github_url,
    prepare_source,
)


def test_parse_github_url_accepts_common_forms() -> None:
    assert parse_github_url("https://github.com/pallets/itsdangerous") == (
        "pallets", "itsdangerous"
    )
    assert parse_github_url("github.com/owner/repo.git") == ("owner", "repo")
    assert parse_github_url("  HTTPS://GITHUB.COM/Owner/Repo/  ") == ("Owner", "Repo")


@pytest.mark.parametrize(
    "value",
    [
        "",
        "owner/repo",
        "https://gitlab.com/owner/repo",
        "https://github.com/owner",
        "https://github.com/owner/repo/extra",
        "https://github.com/owner/../secret",
        "file:///C:/secret",
    ],
)
def test_parse_github_url_rejects_unsafe_values(value: str) -> None:
    with pytest.raises(ValueError):
        parse_github_url(value)


def test_prepare_source_resolves_and_validates_local_folders(tmp_path: Path) -> None:
    config = Config(data_dir=str(tmp_path / "data"))
    repo = tmp_path / "repo"
    repo.mkdir()

    assert prepare_source(repo, config) == repo.resolve()
    with pytest.raises(FileNotFoundError):
        prepare_source(tmp_path / "missing", config)


def test_clone_reuses_an_existing_clone_without_network(
    tmp_path: Path, monkeypatch: Any
) -> None:
    config = Config(data_dir=str(tmp_path / "data"))
    target = tmp_path / "data" / "github" / "owner__repo"
    (target / ".git").mkdir(parents=True)

    def fail_if_called(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("git clone must not run for an existing clone")

    monkeypatch.setattr("codelens.workspace.subprocess.run", fail_if_called)
    assert clone_github_repo("https://github.com/owner/repo", config) == target


def test_github_ref_uses_requested_branch_or_detects_checkout(
    tmp_path: Path, monkeypatch: Any
) -> None:
    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert command[-1] == "HEAD"
        return subprocess.CompletedProcess(command, 0, "master\n", "")

    monkeypatch.setattr("codelens.workspace.subprocess.run", fake_run)
    assert github_ref(tmp_path) == "master"
    assert github_ref(tmp_path, "dev") == "dev"


def test_clone_builds_a_bounded_shallow_command(
    tmp_path: Path, monkeypatch: Any
) -> None:
    config = Config(data_dir=str(tmp_path / "data"))
    commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        target = Path(command[-1])
        (target / ".git").mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("codelens.workspace.subprocess.run", fake_run)
    path = clone_github_repo(
        "https://github.com/owner/repo.git", config, branch="release/1.0"
    )

    command = commands[0]
    assert command[:4] == ["git", "clone", "--quiet", "--depth"]
    assert "1" in command
    assert command[command.index("--branch") + 1] == "release/1.0"
    assert command[-2:] == ["https://github.com/owner/repo.git", str(path)]
