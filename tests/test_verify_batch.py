"""Batched verification keeps per-claim verdicts while reducing calls."""

from __future__ import annotations

import json
from typing import Any

from codelens.models import Citation, Claim, DocUnit
from codelens.verify.verifier import Verifier


class _Store:
    repo_path = "."

    def read_symbol(self, node_id: str, max_lines: int = 24) -> str:
        return f"  1: # source for {node_id}"


class _LLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def generate(self, prompt: str, **_kwargs: Any) -> dict[str, Any]:
        self.prompts.append(prompt)
        raw = prompt.split("CONTEXT (JSON):\n", 1)[1].split("\n\nOUTPUT SCHEMA:", 1)[0]
        claims = json.loads(raw)["claims"]
        return {
            "results": [
                {"id": claim["id"], "supported": True, "reason": "checked"}
                for claim in claims
            ]
        }


def _doc(index: int) -> DocUnit:
    claim = Claim(
        id=f"doc{index}#c1",
        text="A claim",
        citations=[Citation(file="a.py", start_line=1, end_line=2)],
    )
    return DocUnit(id=f"doc{index}", kind="function", repo="r", name="f", claims=[claim])


def test_batch_size_one_is_unchanged() -> None:
    llm = _LLM()
    docs = [_doc(1), _doc(2), _doc(3)]
    Verifier(_Store(), llm).verify_all(docs)
    assert len(llm.prompts) == 3
    assert all(doc.claims[0].supported for doc in docs)


def test_batch_reduces_calls_and_preserves_verdicts() -> None:
    llm = _LLM()
    docs = [_doc(1), _doc(2), _doc(3), _doc(4)]
    Verifier(_Store(), llm).verify_all(docs, batch_size=4)
    assert len(llm.prompts) == 1
    assert all(doc.claims[0].supported for doc in docs)
    assert all(doc.claims[0].verdict_reason == "checked" for doc in docs)
