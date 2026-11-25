"""Local workspace runner produces a complete output directory."""

from __future__ import annotations

from pathlib import Path

SOURCE = '''
class Greeter:
    """Greets a user."""

    def greet(self, name):
        """Return a greeting string."""
        return "hello " + name
'''


def test_workspace_writes_all_outputs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODELENS_LLM", "mock/mock-v1")
    from codelens.config import Config
    from codelens.workspace import assert_real_providers, run_workspace

    config = Config.from_env()
    config.cache_dir = str(tmp_path / "cache")
    config.runs_dir = str(tmp_path / "runs")

    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "greet.py").write_text(SOURCE, encoding="utf-8")

    quick = config.quick()
    assert quick.max_functions == 2 and quick.max_modules == 1
    assert quick.max_subsystems == 0
    instant = config.instant()
    assert instant.max_functions == 0 and instant.max_modules == 0
    assert config.max_functions == 16  # original is untouched

    out = tmp_path / "workspace"
    progress: list[tuple[str, float]] = []
    result = run_workspace(
        repo,
        out,
        quick,
        question="What does greet return?",
        allow_mock=True,
        progress=lambda msg, pct: progress.append((msg, pct)),
    )

    assert progress and progress[0][0] == "Repository checked"
    assert progress[-1][0] == "Done" and progress[-1][1] == 1.0
    assert all(0.0 <= value <= 1.0 for _, value in progress)

    for name in ("graph.json", "docs.json", "metrics.json", "answer.json"):
        assert (out / name).is_file(), name
    assert (out / "site" / "graph.html").is_file()
    assert (out / "site" / "docs" / "index.md").is_file()
    assert result["doc_units"] >= 2
    assert result["paths"]["site"] == str(out / "site" / "mkdocs.yml")
    assert result["paths"]["site_index"] == str(out / "site" / "docs" / "index.md")

    # The GUI and local CLI must reject an explicit mock configuration.
    try:
        assert_real_providers(config)
    except ValueError:
        pass
    else:
        raise AssertionError("mock provider was accepted by assert_real_providers")
