"""Oversized batches are split without changing claim semantics."""

from __future__ import annotations

from typing import Any

from codelens.llm.batching import generate_in_chunks, is_context_too_large


class _LLM:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.calls: list[int] = []
        self.max_tokens: list[int] = []

    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        size = prompt.count("ITEM")
        self.calls.append(size)
        self.max_tokens.append(int(kwargs.get("max_tokens", 0)))
        if size > self.limit:
            raise RuntimeError(
                "All LLM providers failed: groq returned HTTP 413: "
                "Request too large, Limit 8000, Requested 17443 tokens per minute"
            )
        return {"ok": True, "size": size}


def test_too_large_is_detected() -> None:
    assert is_context_too_large(RuntimeError("HTTP 413 Request too large"))
    assert not is_context_too_large(RuntimeError("cooling down (55s)"))


def test_batch_is_halved_until_it_fits() -> None:
    llm = _LLM(limit=3)
    results = generate_in_chunks(
        llm,
        [f"ITEM{i}" for i in range(10)],
        lambda group: "\n".join(group),
        schema={"type": "object"},
        stage="test",
        tag="batch",
        max_tokens=2048,
        start_size=10,
    )
    assert sum(len(group) for group, _ in results) == 10
    assert all(response["ok"] for _, response in results)
    assert all(value == 2048 for value in llm.max_tokens)
    assert llm.calls[0] == 10 and 2 in llm.calls
