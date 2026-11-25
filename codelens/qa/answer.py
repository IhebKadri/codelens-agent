"""Answer evaluation questions from retrieved documentation chunks."""

from __future__ import annotations

import json
from typing import Any

from codelens.models import Citation, QAAnswer
from codelens.schemas import SCHEMAS

from .retrieve import retrieve_chunks, retrieve_code_chunks

_TASK = "answer"
_INSTRUCTION = (
    "Answer the question using only the documentation chunks below, "
    "then cite the files that support the answer."
)
_LIVE_INSTRUCTION = (
    "Answer the question using the documentation chunks and the verified "
    "source chunks below. Prefer exact source lines for symbol-level details "
    "and cite the files that support the answer."
)


def build_answer_prompt(
    question: str,
    chunks: list[dict[str, Any]],
    code_chunks: list[dict[str, Any]] | None = None,
) -> str:
    """Build the strict TASK/CONTEXT/SCHEMA prompt shape used by mock LLMs.

    With no ``code_chunks`` the prompt is byte-identical to the frozen
    evaluation prompt, so interactive improvements never alter the protocol.
    """
    instruction = _INSTRUCTION
    context: dict[str, Any] = {"question": question, "chunks": chunks}
    if code_chunks:
        instruction = _LIVE_INSTRUCTION
        context["source_chunks"] = code_chunks
    return (
        f"TASK: {_TASK}\n"
        f"{instruction}\n\n"
        "CONTEXT (JSON):\n"
        f"{json.dumps(context, indent=2)}\n\n"
        "OUTPUT SCHEMA:\n"
        f"{json.dumps(SCHEMAS['answer'], indent=2)}\n"
    )


def answer_question(
    llm: Any,
    docs: Any,
    store: Any,
    question: str,
    qid: str,
    config: str = "full",
    stage: str = "qa",
    use_code: bool = False,
) -> QAAnswer:
    """Answer ``question`` and attach the citations returned by the LLM.

    Retrieval or model failures degrade to a ``QAAnswer`` with the text
    "Not available." so a batch evaluation never crashes on a single item.
    """
    try:
        chunks = retrieve_chunks(docs, store, question)
        code_chunks = retrieve_code_chunks(store, question) if use_code else []
        prompt = build_answer_prompt(question, chunks, code_chunks)
        schema = SCHEMAS["answer"]
        try:
            result = llm.generate(prompt, schema=schema, stage=stage, tag=qid)
        except TypeError:
            result = llm.generate(prompt, schema=schema)
        if not isinstance(result, dict):
            result = {"answer": str(result)}
        text = str(result.get("answer") or "Not available.")
        raw_citations = result.get("citations") or []
        if isinstance(raw_citations, dict):
            raw_citations = [raw_citations]
        citations = [
            Citation.from_dict(item)
            for item in raw_citations
            if isinstance(item, dict)
        ]
        return QAAnswer(qid, question, text, citations, config=config)
    except Exception:
        return QAAnswer(qid, question, "Not available.", [], config=config)
