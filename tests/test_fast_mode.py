"""Fast Full mode keeps 30-unit coverage with a handful of LLM calls."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codelens.config import Config
from codelens.llm.client import LLMClient
from codelens.workspace import run_workspace

SOURCE = '''"""Greeting helpers."""

def greet(name: str) -> str:
    """Return a greeting."""
    return f"hello {name}"
'''


def test_fast_mode_batches_the_pipeline(tmp_path: Path, monkeypatch: Any) -> None:
    calls: list[str] = []
    original = LLMClient.generate

    def counting(self: LLMClient, prompt: str, **kwargs: Any) -> Any:
        calls.append(str(kwargs.get("stage") or self.stage))
        return original(self, prompt, **kwargs)

    monkeypatch.setattr(LLMClient, "generate", counting)

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "greet.py").write_text(SOURCE, encoding="utf-8")

    config = Config(
        llm=[("mock", "mock-v1")],
        cache_dir=str(tmp_path / "cache"),
        runs_dir=str(tmp_path / "runs"),
        max_functions=2,
        max_modules=1,
        max_subsystems=0,
        max_claims_per_doc=2,
    )
    result = run_workspace(
        repo,
        tmp_path / "out",
        config,
        fast=True,
        question="What does greet return?",
        allow_mock=True,
    )

    assert result["doc_units"] >= 3
    assert (tmp_path / "out" / "docs.json").is_file()
    assert calls.count("exploration") == 1
    assert calls.count("documentation") == 1
    assert calls.count("verification") == 1
    assert calls.count("qa") == 1
    assert len(calls) <= 6


def test_thorough_mode_is_unchanged(tmp_path: Path, monkeypatch: Any) -> None:
    calls: list[str] = []
    original = LLMClient.generate

    def counting(self: LLMClient, prompt: str, **kwargs: Any) -> Any:
        calls.append(str(kwargs.get("stage") or self.stage))
        return original(self, prompt, **kwargs)

    monkeypatch.setattr(LLMClient, "generate", counting)

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "greet.py").write_text(SOURCE, encoding="utf-8")
    config = Config(
        llm=[("mock", "mock-v1")],
        cache_dir=str(tmp_path / "cache2"),
        runs_dir=str(tmp_path / "runs2"),
        max_functions=2,
        max_modules=1,
        max_subsystems=0,
    )
    run_workspace(repo, tmp_path / "out2", config, allow_mock=True)
    assert calls.count("exploration") >= 3
