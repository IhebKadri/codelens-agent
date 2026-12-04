"""Merge per-run evaluation metrics into one ``results/summary.json``.

``python -m codelens.cli eval --runs <name>`` writes ``results/<name>/metrics.json``
and an incomplete ``summary.json`` containing only that run.  Running the
ablations one at a time (to respect free-tier quotas) therefore needs a merge
step.  This script reads every completed run directory and rebuilds the summary
without re-calling any model.

Usage::

    python scripts/merge_results.py --results results
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import yaml

RUN_ORDER = ("full", "no_graph", "no_exploration", "no_verifier", "naive_baseline")
PROTOCOL = Path(__file__).resolve().parents[1] / "codelens" / "eval" / "protocol.yaml"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _add_primary_subset(results_dir: Path, run: dict[str, Any], protocol: dict[str, Any]) -> None:
    """Add the full run's metrics on the 32-question primary subset.

    The frozen protocol evaluates ``full`` on both repositories (40 questions)
    and the ablations on the primary repository only (32 questions).  Reporting
    the full run on the same 32 questions keeps the ablation deltas honest; no
    model call is made here.
    """

    from codelens.eval.metrics import faithfulness, load_questions, score_answers
    from codelens.models import Citation, DocUnit, QAAnswer

    primary = next(
        (repo["name"] for repo in protocol.get("repositories", []) if repo.get("primary")),
        "itsdangerous",
    )
    subset_ids = {f"q{i:03d}" for i in range(1, 33)}
    questions = [q for q in load_questions() if q["id"] in subset_ids]
    answers_path = results_dir / "full" / "answers.jsonl"
    if not questions or not answers_path.is_file():
        return
    answers: list[QAAnswer] = []
    for line in answers_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data = json.loads(line)
        answers.append(
            QAAnswer(
                question_id=str(data.get("question_id", "")),
                question=str(data.get("question", "")),
                answer=str(data.get("answer", "")),
                citations=[Citation.from_dict(c) for c in data.get("citations", [])],
                config=str(data.get("config", "full")),
            )
        )
    scores = score_answers([a for a in answers if a.question_id in subset_ids], questions)
    run["primary_n_questions"] = scores["n_questions"]
    run["primary_answer_accuracy"] = scores["answer_accuracy"]
    run["primary_evidence_hit"] = scores["evidence_hit"]
    docs_path = results_dir / "full" / primary / "docs.json"
    if docs_path.is_file():
        payload = json.loads(docs_path.read_text(encoding="utf-8"))
        docs = [DocUnit.from_dict(item) for item in payload.get("docs", [])]
        if docs:
            run["primary_faithfulness"] = faithfulness(docs)
            run["primary_initial_faithfulness"] = faithfulness(docs, field="initial")


def merge(results_dir: Path) -> dict[str, Any]:
    results_dir = Path(results_dir)
    summary_path = results_dir / "summary.json"
    existing = _read_json(summary_path) or {}
    backup = _read_json(results_dir / "summary_full_backup.json") or {}
    template = existing if existing.get("runs") else backup

    protocol = yaml.safe_load(PROTOCOL.read_text(encoding="utf-8"))
    runs: dict[str, Any] = {}
    latest = 0.0
    for name in RUN_ORDER:
        metrics = _read_json(results_dir / name / "metrics.json")
        if not metrics:
            continue
        runs[name] = {key: value for key, value in metrics.items() if key != "per_question"}
        latest = max(latest, float(metrics.get("elapsed_seconds", 0) or 0))

    if "full" in runs:
        _add_primary_subset(results_dir, runs["full"], protocol)

    chain = template.get("llm_chain")
    if not chain:
        chain = [
            {"provider": provider, "model": model}
            for provider, model in (template.get("llm") or [])
        ]

    report = {
        "protocol_version": protocol.get("version", template.get("protocol_version")),
        "protocol_hash": template.get("protocol_hash"),
        "timestamp": int(template.get("timestamp") or time.time()),
        "llm_chain": chain or [],
        "seed": protocol.get("seed", template.get("seed", 13)),
        "call_budget": protocol.get("call_budget", template.get("call_budget", {})),
        "runs": runs,
    }
    summary_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = merge(args.results)
    print(f"merged {len(report['runs'])} runs into {args.results / 'summary.json'}")
    for name, data in report["runs"].items():
        print(
            f"  {name}: accuracy={data.get('answer_accuracy')} "
            f"faithfulness={data.get('faithfulness')}"
        )


if __name__ == "__main__":
    main()
