"""Tests for the frozen evaluation protocol (no network, no LLM)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from codelens.agent.prompts import build_prompt
from codelens.eval.fetch_repos import protocol_hash
from codelens.eval.metrics import answer_correct, evidence_hit, load_questions, score_answers
from codelens.models import Citation, QAAnswer
from codelens.schemas import SCHEMAS

ROOT = Path(__file__).resolve().parents[1]


def test_question_set_is_frozen() -> None:
    questions = load_questions(ROOT / "codelens" / "eval" / "questions.json")
    assert len(questions) == 40
    assert len({q["id"] for q in questions}) == 40
    assert sum(q["repo"] == "itsdangerous" for q in questions) == 32
    assert sum(q["repo"] == "pluggy" for q in questions) == 8
    assert protocol_hash()


def test_metrics_are_deterministic() -> None:
    assert answer_correct("Use django-concat by default.", ["django-concat"])
    assert not answer_correct("No idea.", ["django-concat"])
    gold = {"file": "src/x.py", "start_line": 10, "end_line": 20}
    assert evidence_hit([Citation("src/x.py", 12, 13)], gold)
    assert not evidence_hit([Citation("src/y.py", 12, 13)], gold)
    assert not evidence_hit([Citation("src/x.py", 40, 50)], gold)


def test_scoring() -> None:
    questions = load_questions(ROOT / "codelens" / "eval" / "questions.json")
    q = questions[0]
    ans = QAAnswer(
        q["id"], q["question"], q["gold_terms"][0],
        [Citation(
            q["evidence"]["file"], q["evidence"]["start_line"],
            q["evidence"]["end_line"],
        )],
    )
    result = score_answers([ans], [q])
    assert result["answer_accuracy"] == 1.0
    assert result["evidence_hit"] == 1.0


def test_prompt_wire_format() -> None:
    prompt = build_prompt("write_doc", "Be concise.", {"name": "f"})
    assert prompt.startswith("TASK: write_doc\n")
    assert "CONTEXT (JSON):\n{\n" in prompt
    assert "OUTPUT SCHEMA:\n{" in prompt
    match = re.search(r"CONTEXT \(JSON\):\s*(\{.*\})\s*\n\nOUTPUT SCHEMA:", prompt, re.DOTALL)
    assert match and json.loads(match.group(1)) == {"name": "f"}
    assert "write_doc" in SCHEMAS
