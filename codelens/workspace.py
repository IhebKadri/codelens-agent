"""One-shot local workspace runner.

This is the non-evaluation counterpart to :mod:`codelens.eval.run`: it takes one
local Python repository, produces a complete run directory (graph, layered
documentation, verification, site, graph visualization and optional QA), and
returns the paths so a GUI or CLI can display them.

Mock providers are rejected by default. They remain available to the test suite
via ``allow_mock=True`` only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from codelens.config import Config

Progress = Callable[[str, float], None]


def _noop_progress(message: str, fraction: float) -> None:
    return None


def provider_ready(config: Config) -> bool:
    """Whether at least one configured real provider has a usable key."""

    for name, _model in config.llm:
        if name == "gemini":
            if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
                return True
        elif name == "groq":
            if os.environ.get("GROQ_API_KEY"):
                return True
    return False


def assert_real_providers(config: Config) -> None:
    """Raise when the configuration cannot produce real LLM output."""

    mock_entries = [f"{name}/{model}" for name, model in config.llm if name == "mock"]
    if mock_entries:
        raise ValueError(
            "Mock provider is not allowed here. Configure a real Gemini/Groq key "
            f"and remove: {', '.join(mock_entries)}"
        )
    if not provider_ready(config):
        raise ValueError(
            "No real API key is configured. Set GEMINI_API_KEY or GROQ_API_KEY "
            "in .env before running the local workspace."
        )


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _stats_delta(before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """Return only the call counters produced by this workspace run."""

    delta: dict[str, dict[str, int]] = {}
    for stage, counts in after.items():
        previous = before.get(stage, {})
        values = {
            field: int(counts.get(field, 0)) - int(previous.get(field, 0))
            for field in ("calls", "cache_hits", "api_calls", "errors", "attempts")
        }
        if any(values.values()):
            delta[stage] = values
    return delta


def run_workspace(
    repo: Path,
    out: Path,
    config: Config,
    *,
    use_graph: bool = True,
    use_exploration: bool = True,
    use_verifier: bool = True,
    config_name: str = "full",
    question: str | None = None,
    allow_mock: bool = False,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Run the full local pipeline and write all artifacts under ``out``.

    ``progress`` receives a short message and a fraction in ``[0, 1]`` so a CLI
    or GUI can show live movement during the slow, rate-limited LLM stages.
    """

    progress = progress or _noop_progress

    if not allow_mock:
        assert_real_providers(config)

    repo = Path(repo).expanduser().resolve()
    out = Path(out).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo}")
    progress("Repository checked", 0.02)

    out.mkdir(parents=True, exist_ok=True)

    from codelens.agent.explore import ExplorationAgent
    from codelens.docs.render import render_site
    from codelens.graph.store import GraphStore
    from codelens.graph.visualize import render_graph
    from codelens.llm.client import LLMClient
    from codelens.qa.answer import answer_question
    from codelens.verify import Verifier

    store = GraphStore.build(repo, config)
    graph_path = out / "graph.json"
    store.save(graph_path)
    progress(
        f"Graph built: {store.graph.number_of_nodes()} nodes / "
        f"{store.graph.number_of_edges()} edges",
        0.10,
    )

    llm = LLMClient(config, stage="workspace")
    stats_before = llm.stats()
    agent = ExplorationAgent(store, llm, config)

    def doc_progress(done: int, total: int, node: dict[str, Any]) -> None:
        name = str(node.get("qualname") or node.get("name") or node.get("id", "unit"))
        progress(
            f"Documenting {name} ({done}/{total})",
            0.10 + 0.60 * done / max(total, 1),
        )

    docs = agent.document_repo(
        use_graph=use_graph,
        use_exploration=use_exploration,
        config_name=config_name,
        on_unit=doc_progress,
    )
    if use_verifier:
        def verify_progress(done: int, total: int, doc: Any) -> None:
            progress(
                f"Verifying {getattr(doc, 'name', doc)} ({done}/{total})",
                0.70 + 0.15 * done / max(total, 1),
            )

        Verifier(store, llm).verify_all(docs, on_doc=verify_progress)

    docs_path = out / "docs.json"
    _write_json(docs_path, {"docs": [doc.to_dict() for doc in docs]})

    progress("Rendering documentation site", 0.87)
    site_dir = out / "site"
    site_config = render_site(docs, store, site_dir)
    site_index = site_dir / "docs" / "index.md"
    graph_html = render_graph(store, site_dir / "graph.html")
    progress("Site generated", 0.90)

    answer: dict[str, Any] | None = None
    answer_path = out / "answer.json"
    if question and question.strip():
        progress(f"Answering question: {question.strip()}", 0.93)
        qa = answer_question(
            llm, docs, store, question.strip(), qid="workspace", config=config_name
        )
        answer = qa.to_dict()
        _write_json(answer_path, answer)
    elif answer_path.exists():
        answer_path.unlink()

    stats_after = _stats_delta(stats_before, llm.stats())
    metrics_path = out / "metrics.json"
    metrics: dict[str, Any] = {
        "repo_path": str(repo),
        "providers": [list(entry) for entry in config.llm],
        "flags": {
            "graph": use_graph,
            "exploration": use_exploration,
            "verifier": use_verifier,
        },
        "config_name": config_name,
        "limits": {
            "functions": getattr(config, "max_functions", 16),
            "modules": getattr(config, "max_modules", 10),
            "subsystems": getattr(config, "max_subsystems", 3),
            "claims_per_doc": getattr(config, "max_claims_per_doc", 4),
        },
        "doc_units": len(docs),
        "graph_nodes": store.graph.number_of_nodes(),
        "graph_edges": store.graph.number_of_edges(),
        "calls": stats_after,
    }
    _write_json(metrics_path, metrics)
    progress("Done", 1.0)

    return {
        "out": str(out),
        "repo": str(repo),
        "paths": {
            "graph": str(graph_path),
            "docs": str(docs_path),
            "metrics": str(metrics_path),
            "site": str(site_config),
            "site_index": str(site_index),
            "graph_html": str(graph_html),
            "answer": str(answer_path) if answer is not None else None,
        },
        "doc_units": len(docs),
        "graph_nodes": metrics["graph_nodes"],
        "graph_edges": metrics["graph_edges"],
        "calls": metrics["calls"],
        "answer": answer,
    }
