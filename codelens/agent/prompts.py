"""Short, structured prompts.

Every prompt uses one wire format so that the offline deterministic provider
(used for smoke tests and for the no-key reproduction mode) can parse the task
and the context without an LLM:

    TASK: <task_name>
    <instruction>

    CONTEXT (JSON):
    {...}

    OUTPUT SCHEMA:
    {...}

Prompts are frozen by the evaluation protocol: changing them after looking at
results requires a new protocol version.
"""

from __future__ import annotations

import json
from typing import Any

from codelens.schemas import SCHEMAS


def build_prompt(task: str, instruction: str, context: dict[str, Any]) -> str:
    """Render the common four-part prompt format."""
    return (
        f"TASK: {task}\n"
        f"{instruction}\n\n"
        "CONTEXT (JSON):\n"
        f"{json.dumps(context, indent=2, ensure_ascii=False)}\n\n"
        "OUTPUT SCHEMA:\n"
        f"{json.dumps(SCHEMAS[task], indent=2)}"
    )


def plan_prompt(symbol: str, kind: str, source: str, tools: list[str]) -> str:
    return build_prompt(
        "explore_plan",
        "Select at most two tools to inspect the target before writing its documentation.",
        {
            "symbol": symbol,
            "kind": kind,
            "source_excerpt": source[:900],
            "available_tools": tools,
        },
    )


def document_prompt(
    name: str,
    kind: str,
    repo: str,
    source: str,
    citation: dict[str, Any],
    related: list[dict[str, str]],
) -> str:
    return build_prompt(
        "write_doc",
        "Document purpose, business logic and design intent. Each claim needs the given citation. Be concise.",
        {
            "name": name,
            "kind": kind,
            "repo": repo,
            "source": source[:4000],
            "citation": citation,
            "related": related[:6],
        },
    )


def batch_plan_prompt(units: list[dict[str, Any]], repo: str) -> str:
    """One planning request for every documentation unit (interactive fast mode)."""

    return build_prompt(
        "batch_explore_plan",
        "For every unit id choose at most two tools from its available_tools and "
        "give a concrete argument. Return exactly one plan object per unit, in order.",
        {"repo": repo, "units": units},
    )


def batch_doc_prompt(units: list[dict[str, Any]], repo: str) -> str:
    """One writing request covering several units (interactive fast mode)."""

    return build_prompt(
        "batch_write_doc",
        "Write one documentation object per unit id. Use only the supplied source. "
        "Keep each claim short and cite the exact file and line range from that unit's citation.",
        {"repo": repo, "units": units},
    )


def verify_prompt(claims: list[dict[str, Any]], snippets: dict[str, str]) -> str:
    return build_prompt(
        "verify",
        "For each claim, decide if the cited code supports it. Rewrite only when a shorter true statement is possible.",
        {"claims": claims, "snippets": snippets},
    )


def answer_prompt(question: str, chunks: list[dict[str, Any]]) -> str:
    return build_prompt(
        "answer",
        "Answer with a short factual response using only the provided documented code. Cite the source chunks used.",
        {"question": question, "chunks": chunks[:5]},
    )


def baseline_prompt(text: str) -> str:
    return build_prompt(
        "baseline_summary",
        "Summarise this code chunk in one short paragraph.",
        {"text": text[:3500]},
    )
