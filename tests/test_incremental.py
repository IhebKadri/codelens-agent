"""Incremental update must regenerate changed functions, not the whole run."""

from __future__ import annotations

import subprocess
from pathlib import Path

SOURCE = '''
def alpha(x):
    return x + 1

def beta(x):
    return alpha(x) * 2
'''


def test_git_diff_regenerates_affected_nodes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODELENS_LLM", "mock/mock-v1")
    from codelens.config import Config
    from codelens.graph.store import GraphStore
    from codelens.llm.client import LLMClient
    from codelens.update import apply_update, detect_changes

    config = Config.from_env()
    config.cache_dir = str(tmp_path / "cache")
    config.runs_dir = str(tmp_path / "runs")
    repo = tmp_path / "toy"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "core.py").write_text(SOURCE, encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("add", ".")
    git("commit", "-q", "-m", "first")

    run = tmp_path / "run"
    run.mkdir()
    store = GraphStore.build(repo, config)
    store.save(run / "graph.json")
    llm = LLMClient(config, stage="test")
    report = apply_update(run, repo, llm, config, since="HEAD~1")
    assert "pkg/core.py" in report["changed_files"]

    (repo / "pkg" / "core.py").write_text(SOURCE.replace("x + 1", "x + 100"), encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "change")
    assert detect_changes(repo, "HEAD~1") == ["pkg/core.py"]

    report = apply_update(run, repo, llm, config, since="HEAD~1")
    regenerated = set(report["regenerated_docs"])
    assert "function:pkg/core.py:alpha" in regenerated
    assert "function:pkg/core.py:beta" in regenerated
    assert "module:pkg/core.py" in regenerated
    assert report["total_docs_after_update"] >= len(regenerated)
