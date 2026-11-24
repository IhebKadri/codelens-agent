"""Streamlit client for running and browsing CodeLens workspaces.

The client runs the same real-provider pipeline as the CLI. It never falls back
to mock data: API keys must come from ``.env`` or be typed into the sidebar for
the current browser session.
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

from codelens.config import Config
from codelens.models import Citation, DocUnit
from codelens.qa.answer import answer_question

_GITHUB_BLOB = "https://github.com/local/blob/main"
_DEFAULT_CHAIN = "gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b"


class _FileOnlyStore:
    """Fallback store when a run has no loadable graph snapshot."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = Path(repo_path)

    def read_symbol(self, node_id: str, max_lines: int = 120) -> str:
        return ""


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _chain_from_config(config: Config) -> str:
    return ",".join(f"{name}/{model}" for name, model in config.llm)


def _sidebar_config() -> tuple[Config, bool]:
    """Read LLM settings from the sidebar and apply them to this session."""

    st.sidebar.title("LLM settings")
    base = Config.from_env()  # loads .env into os.environ via setdefault
    default_chain = _chain_from_config(base) or _DEFAULT_CHAIN

    chain = st.sidebar.text_input(
        "CODELENS_LLM",
        value=default_chain,
        help="One line: provider/model,provider/model. No mock fallback.",
    )
    gemini_key = st.sidebar.text_input(
        "GEMINI_API_KEY", value="", type="password",
        placeholder="leave blank to use .env",
    )
    groq_key = st.sidebar.text_input(
        "GROQ_API_KEY", value="", type="password",
        placeholder="leave blank to use .env",
    )
    st.sidebar.caption("Keys are used for this session only; .env is not modified.")

    if "mock/" in chain.lower():
        raise ValueError("mock is disabled in the GUI. Use a real Gemini/Groq provider.")

    os.environ["CODELENS_LLM"] = chain
    if gemini_key:
        os.environ["GEMINI_API_KEY"] = gemini_key
    if groq_key:
        os.environ["GROQ_API_KEY"] = groq_key

    from codelens.workspace import provider_ready

    config = Config.from_env()
    return config, provider_ready(config)


def _run_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted((path for path in root.iterdir() if path.is_dir()), key=lambda p: p.name)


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
    for name in ("metrics.json", "summary.json"):
        data = _read_json(run_dir / name)
        if isinstance(data, dict):
            return data
    return {}


def _repo_path(run_dir: Path, metrics: dict[str, Any]) -> Path:
    configured = metrics.get("repo_path") or os.environ.get("CODELENS_REPO_PATH")
    if configured:
        candidate = Path(str(configured))
        if candidate.is_absolute():
            return candidate
        relative = Path.cwd() / candidate
        return relative if relative.exists() else candidate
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


def _citation_markdown(citation: Citation) -> str:
    file_name = str(citation.file or "unknown")
    start = max(int(citation.start_line or 1), 1)
    end = max(int(citation.end_line or start), start)
    label = f"{file_name}:{start}-{end}" if end > start else f"{file_name}:{start}"
    url = f"{_GITHUB_BLOB}/{file_name}#L{start}" + (f"-L{end}" if end > start else "")
    return f"[{label}]({url})"


def _show_result(result: dict[str, Any]) -> None:
    st.subheader("Outputs")
    st.json({
        "repository": result["repo"],
        "output": result["out"],
        "documentation units": result["doc_units"],
        "graph nodes": result["graph_nodes"],
        "graph edges": result["graph_edges"],
        "calls": result["calls"],
    })

    paths = result["paths"]
    labels = (
        ("Documentation home", "site_index"),
        ("MkDocs site config", "site"),
        ("Interactive graph", "graph_html"),
        ("Graph snapshot", "graph"),
        ("Documentation JSON", "docs"),
        ("Metrics / call log summary", "metrics"),
    )
    for label, key in labels:
        value = paths.get(key)
        if value and Path(value).exists():
            uri = Path(value).resolve().as_uri()
            st.markdown(f"- [{label}]({uri})")

    docs_path = Path(paths["docs"])
    if docs_path.is_file():
        st.download_button(
            "Download docs.json", data=docs_path.read_bytes(), file_name="docs.json"
        )

    if result.get("answer"):
        st.subheader("Answer")
        st.write(result["answer"].get("answer", ""))
        citations = result["answer"].get("citations") or []
        if citations:
            markdown = ", ".join(
                _citation_markdown(Citation.from_dict(item)) for item in citations
            )
            st.write("Citations: " + markdown)


def _render_run_tab(config: Config, keys_ready: bool) -> None:
    st.subheader("Run CodeLens on a local repository")
    repo_path = st.text_input(
        "Local Python repository",
        value=os.environ.get("CODELENS_REPO_PATH", "data/repos/itsdangerous"),
    )
    out_path = st.text_input("Output working directory", value="workspace")
    question = st.text_input("Optional question", placeholder="e.g. What does Signer.unsign do?")

    col1, col2, col3 = st.columns(3)
    use_graph = col1.checkbox("Use graph", value=True)
    use_exploration = col2.checkbox("Exploration agent", value=True)
    use_verifier = col3.checkbox("Claim verifier", value=True)

    quick = st.checkbox(
        "Quick run (recommended first test: ~12 LLM calls instead of ~90)",
        value=True,
    )
    if quick:
        st.caption(
            "Quick mode documents 2 functions, 1 module and the architecture page. "
            "Uncheck it for the full 30-unit run."
        )

    if not keys_ready:
        st.error(
            "No real API key is configured. Add GEMINI_API_KEY or GROQ_API_KEY "
            "to .env or the sidebar. Mock output is disabled."
        )

    if st.button("Run CodeLens", type="primary"):
        if not keys_ready:
            return
        repo = Path(repo_path).expanduser()
        if not repo.is_dir():
            st.error(f"Repository directory does not exist: {repo}")
            return

        from codelens.workspace import run_workspace

        run_config = config.quick() if quick else config
        config_name = "quick" if quick else "full"
        progress_bar = st.progress(0.0)
        status = st.empty()

        def ui_progress(message: str, fraction: float) -> None:
            status.caption(message)
            progress_bar.progress(max(0.0, min(1.0, fraction)))

        try:
            with st.spinner("Working through the rate-limited LLM stages..."):
                result = run_workspace(
                    repo,
                    Path(out_path).expanduser(),
                    run_config,
                    use_graph=use_graph,
                    use_exploration=use_exploration,
                    use_verifier=use_verifier,
                    config_name=config_name,
                    question=question or None,
                    progress=ui_progress,
                )
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            status.caption("Stopped.")
            st.error(str(exc))
            st.caption(
                "If this was a quota error, wait for the cooldown shown above "
                "or lower CODELENS_RPM in .env, then retry."
            )
            return
        progress_bar.progress(1.0)
        status.empty()
        st.success("CodeLens finished.")
        _show_result(result)


def _render_browse_tab(config: Config, keys_ready: bool) -> None:
    st.subheader("Browse an existing run")
    root = st.text_input("Run root", value="workspace")
    runs = _run_dirs(Path(root).expanduser())
    if not runs:
        st.info(f"No run directories found under {root}.")
        return

    selected = st.selectbox("Run directory", [str(path) for path in runs])
    run_dir = Path(selected)
    docs = _load_docs(run_dir)
    metrics = _load_metrics(run_dir)
    if metrics:
        st.json(metrics)
    st.caption(f"Loaded {len(docs)} documentation unit(s) from {run_dir}.")

    question = st.text_input("Question about this run")
    if st.button("Answer") and question.strip():
        if not keys_ready:
            st.error("A real API key is required for QA. Mock answering is disabled.")
            return
        from codelens.llm.client import LLMClient

        llm = LLMClient(config, stage="qa")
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

    graph_html = run_dir / "site" / "graph.html"
    if not graph_html.is_file():
        graph_html = run_dir / "graph.html"
    if graph_html.is_file():
        st.markdown(f"[Open graph visualization]({graph_html.resolve().as_uri()})")
    else:
        st.caption(f"No graph.html found under {run_dir}.")


def main() -> None:
    """Run the Streamlit application (or print guidance if unavailable)."""

    if st is None:
        print("Streamlit is not installed. Install it with: pip install -r requirements.txt")
        return

    st.set_page_config(page_title="CodeLens", layout="wide")
    st.title("CodeLens — local repository workspace")

    try:
        config, keys_ready = _sidebar_config()
    except ValueError as exc:
        st.error(str(exc))
        return

    tab_run, tab_browse = st.tabs(["Run", "Browse"])
    with tab_run:
        _render_run_tab(config, keys_ready)
    with tab_browse:
        _render_browse_tab(config, keys_ready)


if __name__ == "__main__":
    main()
