"""Deterministic scoring for the frozen evaluation protocol.

There is no LLM judge: answers and evidence are scored with string/line rules
defined in protocol.yaml. This makes ablations reproducible and free.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from codelens.models import Citation, DocUnit, QAAnswer
from codelens.paths import contained_path, safe_read


def load_questions(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or Path(__file__).with_name("questions.json")
    return json.loads(path.read_text(encoding="utf-8"))["questions"]


def answer_correct(answer: str, gold_terms: Iterable[str]) -> bool:
    low = answer.lower()
    return any(str(term).lower() in low for term in gold_terms)


def evidence_hit(citations: list[Citation], gold: dict[str, Any], slack: int = 3) -> bool:
    for cit in citations:
        if Path(cit.file).as_posix() != Path(str(gold["file"])).as_posix():
            continue
        a = max(cit.start_line, int(gold["start_line"]) - slack)
        b = min(cit.end_line, int(gold["end_line"]) + slack)
        if a <= b:
            return True
    return False


def citation_precision(docs: list[DocUnit], repo_root: Path) -> float:
    checks: list[bool] = []
    for doc in docs:
        for cit in doc.citations:
            try:
                path = contained_path(repo_root, cit.file)
                exists = path.is_file()
                n_lines = len(safe_read(repo_root, cit.file).splitlines()) if exists else 0
            except (OSError, ValueError, TypeError):
                exists, n_lines = False, 0
            checks.append(exists and 1 <= cit.start_line <= cit.end_line <= max(n_lines, 1))
    return sum(checks) / len(checks) if checks else 0.0


def faithfulness(docs: list[DocUnit], field: str = "final") -> float:
    """Fraction of claims verified against their cited code.

    field="initial" uses the pre-verification verdict stored in the claim's
    `supported` attribute before rewrites are applied (see Verifier).
    """
    claims = [c for d in docs for c in d.claims]
    if not claims:
        return 0.0
    if field == "initial":
        checks = [getattr(c, "supported_before", c.supported) is True for c in claims]
    else:
        checks = [c.supported is True for c in claims]
    return sum(checks) / len(checks)


def score_answers(
    answers: list[QAAnswer], questions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    questions = questions or load_questions()
    by_id = {q["id"]: q for q in questions}
    per_question: list[dict[str, Any]] = []
    for ans in answers:
        q = by_id.get(ans.question_id)
        if q is None:
            continue
        correct = answer_correct(ans.answer, q["gold_terms"])
        hit = evidence_hit(ans.citations, q["evidence"])
        ans.correct = correct
        per_question.append(
            {
                "id": ans.question_id,
                "repo": q["repo"],
                "type": q["type"],
                "correct": correct,
                "evidence_hit": hit,
                "answer": ans.answer[:220],
            }
        )
    n = len(per_question)
    return {
        "n_questions": n,
        "answer_accuracy": (sum(r["correct"] for r in per_question) / n) if n else 0.0,
        "evidence_hit": (sum(r["evidence_hit"] for r in per_question) / n) if n else 0.0,
        "per_question": per_question,
    }


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
