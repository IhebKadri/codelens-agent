"""End-to-end smoke test with the offline deterministic provider."""

from __future__ import annotations

import os
from pathlib import Path

SOURCE = '''
class Greeter:
    """Greets a user."""

    def greet(self, name):
        """Return a greeting string."""
        return "hello " + name

def main():
    return Greeter().greet("world")
'''


def test_offline_pipeline(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODELENS_LLM", "mock/mock-v1")
    from codelens.config import Config
    from codelens.agent.explore import ExplorationAgent
    from codelens.graph.store import GraphStore
    from codelens.llm.client import LLMClient
    from codelens.qa.answer import answer_question
    from codelens.schemas import SCHEMAS
    from codelens.agent.prompts import baseline_prompt
    from codelens.verify import Verifier

    config = Config.from_env()
    config.cache_dir = tmp_path / "cache"
    config.runs_dir = tmp_path / "runs"
    repo = tmp_path / "toy"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "greet.py").write_text(SOURCE, encoding="utf-8")

    store = GraphStore.build(repo, config)
    assert any(n["name"] == "greet" for n in store.nodes(kind="function"))

    llm = LLMClient(config, stage="test")
    result = llm.generate(baseline_prompt("greet returns hello"), schema=SCHEMAS["baseline_summary"],
                          tag="cache-test")
    cached = llm.generate(baseline_prompt("greet returns hello"), schema=SCHEMAS["baseline_summary"],
                          tag="cache-test")
    assert result == cached

    docs = ExplorationAgent(store, llm, config).document_repo(
        max_functions=2, max_modules=1, max_subsystems=1
    )
    assert len(docs) >= 3
    Verifier(store, llm).verify_all(docs)
    assert all(c.supported is not None for d in docs for c in d.claims)

    answer = answer_question(llm, docs, store, "What does greet return?", "toy")
    assert answer.answer
    assert isinstance(answer.citations, list)
