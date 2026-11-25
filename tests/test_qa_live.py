"""Interactive QA can query live graph symbols without changing evaluation."""

from __future__ import annotations

from typing import Any

from codelens.qa.answer import answer_question, build_answer_prompt
from codelens.qa.retrieve import retrieve_code_chunks


class _Store:
    repo_path = "."

    def search_symbols(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if query == "unsign":
            return [{
                "id": "function:a.py:Signer.unsign",
                "kind": "function",
                "name": "unsign",
                "qualname": "Signer.unsign",
                "file": "a.py",
                "start_line": 2,
                "end_line": 3,
            }]
        return []

    def read_symbol(self, node_id: str, max_lines: int = 60) -> str:
        return "  2: def unsign(self, value):\n  3:     return value.split('.')[0]"


class _LLM:
    def __init__(self) -> None:
        self.prompt = ""

    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.prompt = prompt
        return {"answer": "It splits the value.", "citations": []}


def test_code_retrieval_uses_the_live_graph() -> None:
    chunks = retrieve_code_chunks(_Store(), "What does Signer.unsign do?")
    assert len(chunks) == 1
    assert chunks[0]["citations"][0]["symbol"] == "Signer.unsign"
    assert "def unsign" in chunks[0]["text"]


def test_interactive_answer_includes_source_chunks() -> None:
    llm = _LLM()
    answer = answer_question(llm, [], _Store(), "What does unsign do?", "q1", use_code=True)
    assert answer.answer == "It splits the value."
    assert "source_chunks" in llm.prompt
    assert "def unsign" in llm.prompt


def test_evaluation_prompt_is_unchanged() -> None:
    prompt = build_answer_prompt("q", [])
    assert "source_chunks" not in prompt
    assert "using only the documentation chunks below" in prompt
