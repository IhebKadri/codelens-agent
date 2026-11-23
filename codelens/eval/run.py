"""Evaluation orchestrator: full system, naive baseline and three ablations."""

from __future__ import annotations

import argparse
import copy
import json
import time
from pathlib import Path
from typing import Any

import yaml

from codelens.agent.explore import ExplorationAgent
from codelens.agent.prompts import baseline_prompt
from codelens.llm.client import LLMClient
from codelens.llm.stats import LOGGER
from codelens.models import Citation, Claim, DocUnit, QAAnswer
from codelens.qa.answer import answer_question
from codelens.schemas import SCHEMAS
from codelens.verify import Verifier

from .fetch_repos import fetch_one, load_specs, protocol_hash
from .metrics import citation_precision, faithfulness, load_questions, score_answers, write_json


def load_protocol() -> dict[str, Any]:
    return yaml.safe_load(Path(__file__).with_name("protocol.yaml").read_text(encoding="utf-8"))


def _load_or_build_graph(repo_path: Path, config: Any, graphs_dir: Path) -> Any:
    from codelens.graph.store import GraphStore

    cache = graphs_dir / f"{repo_path.name}.json"
    if cache.is_file():
        try:
            return GraphStore.load(cache)
        except Exception:
            pass
    store = GraphStore.build(repo_path, config)
    cache.parent.mkdir(parents=True, exist_ok=True)
    store.save(cache)
    return store


def _fmt_metric(value: Any) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "n/a"


def _stats_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    numeric = ("calls", "cache_hits", "api_calls", "errors", "attempts", "failovers")
    out: dict[str, Any] = {}
    for stage, values in after.items():
        if not isinstance(values, dict):
            continue
        prior = before.get(stage, {})
        if not isinstance(prior, dict):
            prior = {}
        out[stage] = {
            key: int(values.get(key, 0)) - int(prior.get(key, 0)) for key in numeric
        }
    return out


def _source_files(repo_path: Path, limit: int) -> list[Path]:
    excluded = {".git", ".venv", "__pycache__", "tests", "test", "docs"}
    files = [
        p for p in repo_path.rglob("*.py")
        if not set(p.relative_to(repo_path).parts[:-1]) & excluded
    ]
    return sorted(files)[:limit]


def naive_baseline(repo_path: Path, llm: LLMClient, config: Any, run_dir: Path) -> list[DocUnit]:
    """Chunk-and-summarize baseline: one LLM call per raw code chunk."""
    chunks: list[tuple[str, str, int, int]] = []
    chunk_size = int(getattr(config, "chunk_chars", 3200))
    for path in _source_files(repo_path, 40):
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(repo_path).as_posix()
        lines = text.splitlines()
        start = 1
        for offset in range(0, len(text), chunk_size):
            piece = text[offset:offset + chunk_size]
            end_line = min(len(lines), start + len(piece.splitlines()) - 1)
            chunks.append((rel, piece, start, max(start, end_line)))
            start = end_line + 1
        if len(chunks) >= int(getattr(config, "baseline_chunks_per_repo", 12)):
            break

    docs: list[DocUnit] = []
    for i, (rel, text, start, end) in enumerate(chunks[:int(getattr(config, "baseline_chunks_per_repo", 12))]):
        response = llm.generate(
            baseline_prompt(text),
            schema=SCHEMAS["baseline_summary"],
            stage="baseline_documentation",
            tag=f"chunk:{rel}:{start}",
        )
        summary = response.get("summary", "") if isinstance(response, dict) else str(response)
        citation = Citation(file=rel, start_line=start, end_line=end)
        docs.append(
            DocUnit(
                id=f"chunk:{rel}:{start}",
                kind="chunk",
                repo=repo_path.name,
                name=f"{rel}:{start}-{end}",
                summary=summary,
                text=summary + "\n" + text[:600],
                claims=[Claim(id=f"chunk:{i}#c1", text=summary, citations=[citation], supported=None)],
                citations=[citation],
                config="naive_baseline",
            )
        )
    write_json(run_dir / "baseline_chunks.json", [
        {"file": c[0], "start_line": c[2], "end_line": c[3]} for c in chunks
    ])
    return docs


def _write_docs(run_dir: Path, docs: list[DocUnit]) -> None:
    write_json(run_dir / "docs.json", {"config": docs[0].config if docs else "", "docs": [d.to_dict() for d in docs]})


def _write_answers(run_dir: Path, answers: list[QAAnswer]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "answers.jsonl").open("w", encoding="utf-8") as fh:
        for answer in answers:
            fh.write(json.dumps(answer.to_dict(), ensure_ascii=False) + "\n")


def run_evaluation(
    config: Any,
    out_dir: str | Path = Path("results"),
    runs: list[str] | None = None,
    progress: bool = True,
) -> dict[str, Any]:
    protocol = load_protocol()
    questions = load_questions()
    specs = load_specs()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    graphs_dir = out / "graphs"
    runs = runs or list(protocol["runs"].keys())

    # Apply the frozen protocol's config caps to the runtime config.
    for key, value in protocol["config"].items():
        if hasattr(config, key):
            setattr(config, key, value)

    repositories: dict[str, Path] = {}
    for spec in specs:
        repositories[spec.name] = fetch_one(spec, Path(config.data_dir))

    llm = LLMClient(config, stage="evaluation")
    report: dict[str, Any] = {
        "protocol_version": protocol["version"],
        "protocol_hash": protocol_hash(),
        "timestamp": int(time.time()),
        "llm_chain": [
            {"provider": provider, "model": model}
            for provider, model in getattr(config, "llm", [])
        ],
        "seed": getattr(config, "seed", 13),
        "runs": {},
    }

    for run_name in runs:
        flags = protocol["runs"].get(run_name)
        if flags is None:
            raise ValueError(f"Unknown run {run_name}")
        started = time.time()
        before = copy.deepcopy(LOGGER.summary())
        scope = specs if run_name == "full" else [s for s in specs if s.primary]
        run_out = out / run_name
        all_docs: list[DocUnit] = []
        stores: dict[str, Any] = {}

        for spec in scope:
            repo_path = repositories[spec.name]
            repo_out = run_out / spec.name
            repo_out.mkdir(parents=True, exist_ok=True)
            store = _load_or_build_graph(repo_path, config, graphs_dir)
            stores[spec.name] = store
            store.save(repo_out / "graph.json")

            if flags.get("chunk_summarize"):
                docs = naive_baseline(repo_path, llm, config, repo_out)
            else:
                agent = ExplorationAgent(store, llm, config)
                docs = agent.document_repo(
                    use_graph=bool(flags.get("graph", True)),
                    use_exploration=bool(flags.get("exploration", True)),
                    config_name=run_name,
                )
                if flags.get("verifier", True):
                    Verifier(store, llm).verify_all(docs)
            _write_docs(repo_out, docs)
            all_docs.extend(docs)
            if progress:
                print(f"[{run_name}/{spec.name}] {len(docs)} documentation units", flush=True)

        subset_ids = {f"q{i:03d}" for i in range(1, 33)} if run_name != "full" else None
        active_questions = [q for q in questions if subset_ids is None or q["id"] in subset_ids]
        answers: list[QAAnswer] = []
        for q in active_questions:
            store = stores[q["repo"]]
            repo_docs = [d for d in all_docs if d.repo == q["repo"]]
            answers.append(
                answer_question(llm, repo_docs, store, q["question"], q["id"],
                                config=run_name, stage="qa")
            )
        _write_answers(run_out, answers)

        scores = score_answers(answers, active_questions)
        verifier_on = bool(flags.get("verifier", True)) and not flags.get("chunk_summarize")
        if verifier_on:
            scores["faithfulness"] = faithfulness(all_docs)
            scores["initial_faithfulness"] = faithfulness(all_docs, field="initial")
        else:
            scores["faithfulness"] = None
            scores["initial_faithfulness"] = None
        precisions = [
            citation_precision([d for d in all_docs if d.repo == name], repositories[name])
            for name in {d.repo for d in all_docs} if name in repositories
        ]
        scores["citation_precision"] = (
            sum(precisions) / len(precisions) if precisions else 0.0
        )
        scores["n_docs"] = len(all_docs)
        scores["n_claims"] = sum(len(d.claims) for d in all_docs)
        scores["verifier_enabled"] = bool(flags.get("verifier", True)) and not flags.get("chunk_summarize")
        scores["llm_calls"] = _stats_diff(before, LOGGER.summary())
        scores["elapsed_seconds"] = round(time.time() - started, 2)
        scores["flags"] = flags
        write_json(run_out / "metrics.json", scores)
        if run_name == "full":
            failures = [
                {
                    "id": r["id"],
                    "type": r["type"],
                    "gold_terms": next((q["gold_terms"] for q in questions if q["id"] == r["id"]), []),
                    "evidence": next((q["evidence"] for q in questions if q["id"] == r["id"]), {}),
                    "answer": r["answer"],
                    "evidence_hit": r["evidence_hit"],
                }
                for r in scores["per_question"] if not r["correct"] or not r["evidence_hit"]
            ]
            write_json(out / "failures.json", failures)
        report["runs"][run_name] = {k: v for k, v in scores.items() if k != "per_question"}
        if progress:
            print(
                f"[{run_name}] accuracy={scores['answer_accuracy']:.3f} "
                f"faithfulness={_fmt_metric(scores['faithfulness'])} "
                f"calls={sum(v.get('calls', 0) for v in scores['llm_calls'].values())}",
                flush=True,
            )

    write_json(out / "summary.json", report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("results"))
    parser.add_argument("--runs", nargs="*", default=None)
    args = parser.parse_args()
    from codelens.config import Config

    run_evaluation(Config.from_env(), args.out, args.runs)


if __name__ == "__main__":
    main()
