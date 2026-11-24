"""Regenerate only documentation nodes touched by a git change.

The graph stage remains deterministic and cheap: this module only replaces
affected documentation, then propagates to reverse dependencies (importers and
callers) so that stale descriptions of dependents are not left behind.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from codelens.agent.explore import ExplorationAgent
from codelens.models import DocUnit
from codelens.verify import Verifier


def git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, check=False, timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def detect_changes(repo_path: str | Path, since: str = "HEAD~1") -> list[str]:
    """Return repo-relative paths changed since `since` (plus working tree)."""
    repo = Path(repo_path)
    paths: set[str] = set()

    committed = git(repo, "diff", "--name-only", since, "HEAD", "--")
    if not committed:
        if git(repo, "rev-parse", "--verify", since):
            committed = git(repo, "diff", "--name-only", since, "--")
        else:
            # Shallow/single-commit repository: treat the first commit as the change.
            committed = git(repo, "show", "--pretty=", "--name-only", "HEAD", "--")
    uncommitted = git(repo, "diff", "--name-only", "--")
    untracked = git(repo, "ls-files", "--others", "--exclude-standard")
    for block in (committed, uncommitted, untracked):
        for line in block.splitlines():
            if line.strip().endswith(".py"):
                paths.add(line.strip().replace("\\", "/"))
    return sorted(paths)


def _load_docs(path: Path) -> list[DocUnit]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload["docs"] if isinstance(payload, dict) and "docs" in payload else payload
    return [DocUnit.from_dict(d) for d in items]


def apply_update(
    run_dir: str | Path,
    repo_path: str | Path,
    llm: Any,
    config: Any,
    *,
    since: str = "HEAD~1",
    use_graph: bool = True,
    use_exploration: bool = True,
    use_verifier: bool = True,
) -> dict[str, Any]:
    """Regenerate affected docs in an existing run directory."""
    from codelens.graph.store import GraphStore

    run = Path(run_dir)
    repo = Path(repo_path).resolve()
    graph_path = run / "graph.json"
    docs_path = run / "docs.json"
    store = GraphStore.load(graph_path)
    # The snapshot may come from a different machine; the explicit --repo path
    # is authoritative for every source read in this update.
    store.repo_path = repo
    docs = _load_docs(docs_path) if docs_path.is_file() else []

    changed = detect_changes(repo_path, since=since)
    mapping = store.changed_nodes(changed)
    affected = {node_id for ids in mapping.values() for node_id in ids}
    affected |= set(store.dependents(affected))

    agent = ExplorationAgent(store, llm, config)
    verifier = Verifier(store, llm) if use_verifier else None
    regenerated: list[DocUnit] = []
    by_id = {d.id: d for d in docs}

    for node_id in sorted(affected):
        node = store.node(node_id)
        if not node:
            continue
        kind = str(node.get("kind", "function"))
        if kind == "file":
            continue
        doc = agent.document_unit(
            node,
            kind,
            use_graph=use_graph,
            use_exploration=use_exploration,
            config_name="incremental",
        )
        if verifier is not None:
            verifier.verify_doc(doc)
        by_id[node_id] = doc
        regenerated.append(doc)

    # Subsystem and architecture summaries are stale whenever a member changed.
    regenerated_ids = {d.id for d in regenerated}
    for doc in docs:
        if doc.kind in {"subsystem", "architecture"} and doc.id in regenerated_ids:
            continue
        if doc.kind in {"subsystem", "architecture"}:
            doc.config = "stale-after-update"

    final_docs = [by_id[key] for key in sorted(by_id)]
    docs_path.parent.mkdir(parents=True, exist_ok=True)
    docs_path.write_text(
        json.dumps({"docs": [d.to_dict() for d in final_docs]}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    report = {
        "since": since,
        "changed_files": changed,
        "affected_nodes": sorted(affected),
        "regenerated_docs": [d.id for d in regenerated],
        "total_docs_after_update": len(final_docs),
        "stale_group_docs": [d.id for d in docs if d.config == "stale-after-update"],
    }
    (run / "update_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
