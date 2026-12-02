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
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from codelens.config import Config
from codelens.security import redact

Progress = Callable[[str, float], None]
GIT_TIMEOUT = 180

# Only ordinary HTTPS GitHub repositories are accepted. This keeps the GUI/CLI
# source picker from becoming an arbitrary git-URL or local-path fetcher.
_GITHUB_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")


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


def parse_github_url(value: str) -> tuple[str, str]:
    """Return ``(owner, repo)`` for a normal HTTPS GitHub repository URL."""

    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Paste a GitHub URL such as https://github.com/owner/repo")
    if raw.lower().startswith("github.com/"):
        raw = "https://" + raw
    match = _GITHUB_RE.match(raw)
    if not match:
        raise ValueError(
            "Use an HTTPS GitHub URL such as https://github.com/owner/repo"
        )
    owner = match.group("owner")
    repo = match.group("repo")
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError("Invalid GitHub repository name")
    return owner, repo


def clone_github_repo(
    url: str,
    config: Config,
    *,
    branch: str | None = None,
    reclone: bool = False,
    progress: Progress | None = None,
) -> Path:
    """Clone a public GitHub repository under ``CODELENS_DATA_DIR/github``.

    An existing clone is reused by default so a second run does not download the
    repository again. ``reclone`` explicitly replaces that local copy.
    """

    progress = progress or _noop_progress
    owner, repo = parse_github_url(url)
    branch = str(branch or "").strip() or None
    if branch and (not _BRANCH_RE.fullmatch(branch) or branch.startswith("-")):
        raise ValueError("Branch names may only contain letters, digits, _, ., / and -")

    target = (
        Path(config.data_dir).expanduser().resolve()
        / "github"
        / f"{owner}__{repo}"
    )
    if branch:
        target = target.with_name(target.name + "__" + branch.replace("/", "_"))

    if reclone and target.exists():
        shutil.rmtree(target)
    if target.is_dir() and (target / ".git").exists():
        progress(f"Using existing clone: {owner}/{repo}", 1.0)
        return target
    if target.exists():
        raise ValueError(
            f"{target} already exists and is not a CodeLens clone; choose another "
            "repository or enable Refresh clone"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    command = ["git", "clone", "--quiet", "--depth", "1"]
    if branch:
        command += ["--branch", branch]
    command += [f"https://github.com/{owner}/{repo}.git", str(target)]
    progress(f"Cloning {owner}/{repo}", 0.0)
    try:
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            redact(f"git clone failed for {owner}/{repo}: {exc.stderr.strip()}")
        ) from exc
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RuntimeError(f"git clone timed out for {owner}/{repo}") from exc
    progress(f"Cloned {owner}/{repo}", 1.0)
    return target


def github_ref(repo: Path, requested: str | None = None) -> str | None:
    """Return the requested branch, or the branch checked out in a clone."""

    requested = str(requested or "").strip()
    if requested:
        return requested
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value if value and value != "HEAD" else None


def prepare_source(
    source: str | Path,
    config: Config,
    *,
    from_github: bool = False,
    branch: str | None = None,
    reclone: bool = False,
    progress: Progress | None = None,
) -> Path:
    """Resolve a local folder or clone a GitHub URL into a local source path."""

    if from_github:
        return clone_github_repo(
            str(source), config, branch=branch, reclone=reclone, progress=progress
        )
    path = Path(source).expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {path}")
    return path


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
    source_url: str | None = None,
    source_ref: str | None = None,
    allow_mock: bool = False,
    progress: Progress | None = None,
    verify_batch_size: int = 1,
    fast: bool = False,
) -> dict[str, Any]:
    """Run the full local pipeline and write all artifacts under ``out``.

    ``progress`` receives a short message and a fraction in ``[0, 1]`` so a CLI
    or GUI can show live movement during the slow, rate-limited LLM stages.
    ``source_url`` and ``source_ref`` record GitHub provenance so citations can
    link back to the repository the user actually analysed. ``verify_batch_size``
    groups claims from several docs into one verification request; it is a local
    speed optimisation and is never used by the frozen evaluation. ``fast=True``
    uses the batched documenter (same 30 units, eight LLM calls).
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
    from codelens.agent.fastdocs import FastExplorationAgent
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

    def doc_progress(done: int, total: int, node: dict[str, Any]) -> None:
        name = str(node.get("qualname") or node.get("name") or node.get("id", "unit"))
        progress(
            f"Documenting {name} ({done}/{total})",
            0.10 + 0.60 * done / max(total, 1),
        )

    if fast:
        agent: Any = FastExplorationAgent(store, llm, config)
        docs = agent.document_repo_fast(
            use_graph=use_graph,
            use_exploration=use_exploration,
            config_name=config_name,
            on_unit=doc_progress,
        )
        verify_batch_size = 10 if verify_batch_size <= 1 else verify_batch_size
    else:
        agent = ExplorationAgent(store, llm, config)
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

        verifier = Verifier(store, llm, snippet_chars=300 if fast else 2500)
        verifier.verify_all(
            docs,
            on_doc=verify_progress,
            batch_size=verify_batch_size,
            max_tokens=2048 if fast else 1024,
        )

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
        "source": {"url": source_url, "ref": source_ref},
        "providers": [list(entry) for entry in config.llm],
        "flags": {
            "graph": use_graph,
            "exploration": use_exploration,
            "verifier": use_verifier,
            "fast": fast,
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
        "source": metrics["source"],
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
