"""Adaptive batching for interactive fast modes.

Free tiers cap tokens *per request* (Groq's default is 8,000 TPM). A batch that
fits one provider may be rejected by another, so the fast pipeline splits a
batch in half whenever a provider reports that the request is too large, then
retries the smaller pieces. This changes only request size, never the claim
semantics or the frozen evaluation.
"""

from __future__ import annotations

import re
from typing import Any, Callable

_TOO_LARGE = re.compile(
    r"request too large|tokens? per minute|too many tokens|maximum context"
    r"|context length|413|rate_limit_exceeded",
    re.IGNORECASE,
)


def is_context_too_large(exc: BaseException) -> bool:
    """Whether ``exc`` reports a per-request token/context size rejection."""

    return bool(_TOO_LARGE.search(str(exc)))


def generate_in_chunks(
    llm: Any,
    items: list[Any],
    prompt_for: Callable[[list[Any]], str],
    *,
    schema: dict[str, Any],
    stage: str,
    tag: str,
    max_tokens: int = 2048,
    start_size: int = 10,
) -> list[tuple[list[Any], Any]]:
    """Call ``llm`` per chunk, halving a chunk rejected for being too large."""

    results: list[tuple[list[Any], Any]] = []
    size = max(1, int(start_size))
    index = 0
    total = len(items)
    while index < total:
        group = items[index : index + size]
        try:
            response = llm.generate(
                prompt_for(group),
                schema=schema,
                stage=stage,
                tag=f"{tag}-{index // max(size, 1) + 1}",
                max_tokens=max_tokens,
            )
        except RuntimeError as exc:
            if is_context_too_large(exc) and size > 1:
                size = max(1, size // 2)
                continue
            raise
        results.append((group, response))
        index += size
    return results
