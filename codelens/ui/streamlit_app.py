"""Optional Streamlit UI for browsing a saved CodeLens run.

Streamlit is an optional dependency: importing this module never fails, and
:func:`main` prints a short instruction when Streamlit is unavailable.
Provider-specific imports are deferred until a question is actually answered.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:  # pragma: no cover - depends on the local environment
    import streamlit as st
except ImportError:  # pragma: no cover
    st = None  # type: ignore[assignment]

from codelens.models import Citation, DocUnit
from codelens.qa.answer import answer_question

_GITHUB_BLOB = "https://github.com/local/blob/main"


class _FileOnlyStore:
    """Fallback store when a run has no loadable graph snapshot."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = Path(repo_path)

    def read_symbol(self, node_id: str, max_lines: int = 120) -> str:
        return ""


class _MockLLM:
    """Deterministic stand-in that echoes the top retrieved chunk."""

    def generate(
        self, prompt: str, schema: dict[str, Any] | None = None,
        stage: str | None = None, tag: str | None = None,
    ) -> dict[str, Any]:
        context = _prompt_context(prompt)
        chunks = context.get("chunks") or []
        if not chunks:
            return {"answer": "Not available.", "citations": []}
        chunk = chunks[0] if isinstance(chunks[0], dict) else {}
        text = str(chunk.get("text", "")).strip()
        body = "\n".join(text.splitlines()[1:]).strip()
        answer = " ".join(body.split())[:500] or "Not available."
        citations = [c for c in (chunk.get("citations") or []) if isinstance(c, dict)]
        return {"answer": answer, "citations": citations}


def _prompt_context(prompt: str) -> dict[str, Any]:
    start = prompt.find("CONTEXT (JSON):")
    end = prompt.find("OUTPUT SCHEMA:")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(prompt[start + len("CONTEXT (JSON):"):end].strip())
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _run_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted((path for path in root.iterdir() if path.is_dir()), key=lambda p: p.name)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _load_docs(run_dir: Path | None) -> list[DocUnit]:
    if run_dir is None:
        return []
    data = _read_json(run_dir / "docs.json")
    if isinstance(data, dict):
        data = data.get("docs", [])
    if not isinstance(data, list):
        return []
    docs: list[DocUnit] = []
    for item in data:
        if isinstance(item, DocUnit):
            docs.append(item)
        elif isinstance(item, dict):
            docs.append(DocUnit.from_dict(item))
    return docs


def _load_metrics(run_dir: Path | None) -> dict[str, Any]:
    if run_dir is None:
        return {}
    for name in ("metrics.json", "summary.json", "graph.json", "docs.json"):
        data = _read_json(run_dir / name)
        if not isinstance(data, dict):
            continue
        if name in ("metrics.json", "summary.json"):
            return data
        metrics = data.get("metrics")
        if isinstance(metrics, dict):
            return metrics
    return {}


def _repo_path(run_dir: Path, metrics: dict[str, Any]) -> Path:
    configured = os.environ.get("CODELENS_REPO_PATH") or metrics.get("repo_path")
    if configured:
        candidate = Path(str(configured))
        if candidate.is_absolute():
            return candidate
        root = Path.cwd() / candidate
        return root if root.exists() else candidate
    for candidate in (run_dir / "repo", Path("data/repos") / str(metrics.get("repo", ""))):
        if candidate.exists():
            return candidate
    return Path.cwd()


def _load_store(run_dir: Path, metrics: dict[str, Any]) -> Any:
    snapshot = run_dir / "graph.json"
    if snapshot.exists():
        try:
            from codelens.graph.store import GraphStore

            return GraphStore.load(snapshot)
        except Exception:
            pass
    return _FileOnlyStore(_repo_path(run_dir, metrics))


def _make_llm() -> tuple[Any, bool]:
    """Return (llm, using_mock); use the offline mock without provider keys."""
    keys = [value for name, value in os.environ.items()
            if name.endswith("_API_KEY") and value.strip()]
    spec = os.environ.get("CODELENS_LLM", "").strip().lower()
    if keys and spec and not spec.startswith("mock/"):
        try:
            from codelens.config import Config
            from codelens.llm.client import LLMClient

            return LLMClient(Config.from_env(), stage="qa"), False
        except Exception:
            pass
    return _MockLLM(), True


def _citation_markdown(citation: Citation) -> str:
    file_name = str(citation.file or "unknown")
    start = max(int(citation.start_line or 1), 1)
    end = max(int(citation.end_line or start), start)
    label = f"{file_name}:{start}-{end}" if end > start else f"{file_name}:{start}"
    url = f"{_GITHUB_BLOB}/{file_name}#L{start}" + (f"-L{end}" if end > start else "")
    return f"[{label}]({url})"


def main() -> None:
    """Run the Streamlit application (or print guidance if unavailable)."""
    if st is None:
        print("Streamlit is not installed. Install it with: pip install streamlit")
        return

    st.set_page_config(page_title="CodeLens", layout="wide")
    st.title("CodeLens")
    runs_root = Path(os.environ.get("CODELENS_RUNS_DIR", "runs"))
    runs = _run_dirs(runs_root)
    if not runs:
        st.info(f"No run directories found under {runs_root}.")
        return

    selected = st.sidebar.selectbox("Run directory", [str(path) for path in runs])
    run_dir = Path(selected)
    docs = _load_docs(run_dir)
    metrics = _load_metrics(run_dir)

    if metrics:
        st.subheader("Metrics")
        st.json(metrics)
    st.caption(f"Loaded {len(docs)} documentation unit(s) from {run_dir}.")

    question = st.text_input("Question")
    if st.button("Answer") and question.strip():
        llm, using_mock = _make_llm()
        if using_mock:
            st.caption("No API keys found; answering with the offline mock LLM.")
        with st.spinner("Retrieving documentation and answering..."):
            answer = answer_question(
                llm, docs, _load_store(run_dir, metrics),
                question.strip(), qid="ui-question",
            )
        st.subheader("Answer")
        st.write(answer.answer)
        if answer.citations:
            st.write("Citations: " + ", ".join(_citation_markdown(c) for c in answer.citations))
        else:
            st.caption("No citations were returned.")

    with st.expander(f"Documents ({len(docs)})"):
        for doc in docs:
            st.markdown(f"**{doc.name}** (`{doc.id}`)")
            st.write(doc.summary or "No summary available.")

    st.subheader("Graph")
    graph_html = run_dir / "graph.html"
    if graph_html.is_file():
        st.markdown(f"[Open graph visualization]({graph_html.resolve().as_uri()})")
        st.download_button(
            "Download graph.html", data=graph_html.read_bytes(), file_name="graph.html",
        )
    else:
        st.caption(f"No graph.html in {run_dir}.")


if __name__ == "__main__":
    main()
