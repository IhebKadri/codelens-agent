"""Streamlit client for running and exploring CodeLens workspaces.

The client runs the same real-provider pipeline as the CLI. It never falls back
to mock data: API keys must come from ``.env`` or be typed into the sidebar for
the current browser session. After a run, the graph, documentation and QA are
available inline in the same page.
"""

from __future__ import annotations

import html as html_lib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:  # pragma: no cover - depends on the local environment
    import streamlit as st
except ImportError:  # pragma: no cover
    st = None  # type: ignore[assignment]

from codelens.config import Config
from codelens.models import Citation, DocUnit
from codelens.qa.answer import answer_question

_GITHUB_BLOB = "https://github.com/local/blob/main"
_DEFAULT_CHAIN = "gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b"
_MAX_GRAPH_HTML = 8_000_000
_MAX_DOCS_SHOWN = 200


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
    st.sidebar.text_input(
        "GEMINI_API_KEY", type="password",
        placeholder="leave blank to use .env",
        key="key::GEMINI_API_KEY",
    )
    st.sidebar.text_input(
        "GROQ_API_KEY", type="password",
        placeholder="leave blank to use .env",
        key="key::GROQ_API_KEY",
    )
    st.sidebar.caption(
        "Typed keys stay in this browser session and are applied only while a "
        "call is running. .env is never modified."
    )

    if "mock/" in chain.lower():
        raise ValueError("mock is disabled in the GUI. Use a real Gemini/Groq provider.")

    os.environ["CODELENS_LLM"] = chain
    config = Config.from_env()
    return config, _provider_ready(config)


@contextmanager
def _temporary_keys():
    """Apply browser-session keys for one call, then restore the environment."""

    names = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY")
    saved = {name: os.environ.get(name) for name in names}
    for name in names:
        value = str(st.session_state.get(f"key::{name}", "") or "").strip()
        if value:
            os.environ[name] = value
    try:
        yield
    finally:
        for name, previous in saved.items():
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous


def _provider_ready(config: Config) -> bool:
    """Check real keys from .env or from the current browser session."""

    from codelens.workspace import provider_ready

    if provider_ready(config):
        return True
    gemini = bool(
        st.session_state.get("key::GEMINI_API_KEY")
        or st.session_state.get("key::GOOGLE_API_KEY")
    )
    groq = bool(st.session_state.get("key::GROQ_API_KEY"))
    for name, _model in config.llm:
        if name == "gemini" and gemini:
            return True
        if name == "groq" and groq:
            return True
    return False


def _run_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted((path for path in root.iterdir() if path.is_dir()), key=lambda p: p.name)


def _docs_from_file(path: Path) -> list[DocUnit]:
    data = _read_json(path)
    if isinstance(data, dict):
        data = data.get("docs", [])
    if not isinstance(data, list):
        return []
    docs: list[DocUnit] = []
    for item in data:
        if isinstance(item, DocUnit):
            docs.append(item)
        elif isinstance(item, dict):
            try:
                docs.append(DocUnit.from_dict(item))
            except (TypeError, ValueError, KeyError):
                continue
    return docs


def _load_docs(run_dir: Path | None) -> list[DocUnit]:
    if run_dir is None:
        return []
    return _docs_from_file(Path(run_dir) / "docs.json")


def _load_metrics(run_dir: Path | None) -> dict[str, Any]:
    if run_dir is None:
        return {}
    for name in ("metrics.json", "summary.json"):
        data = _read_json(Path(run_dir) / name)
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
    snapshot = Path(run_dir) / "graph.json"
    if snapshot.exists():
        try:
            from codelens.graph.store import GraphStore

            store = GraphStore.load(snapshot)
            store.repo_path = _repo_path(run_dir, metrics)
            return store
        except Exception:
            pass
    return _FileOnlyStore(_repo_path(run_dir, metrics))


def _citation_markdown(citation: Citation) -> str:
    file_name = str(citation.file or "unknown")
    start = max(int(citation.start_line or 1), 1)
    end = max(int(citation.end_line or start), start)
    label = f"{file_name}:{start}-{end}" if end > start else f"{file_name}:{start}"
    safe_label = html_lib.escape(label, quote=False)
    url = (
        f"{_GITHUB_BLOB}/{quote(file_name, safe='/')}#L{start}"
        + (f"-L{end}" if end > start else "")
    )
    return f"[{safe_label}]({url})"


def _graph_file(run_dir: Path, paths: dict[str, Any] | None = None) -> Path | None:
    candidates = [
        Path(paths["graph_html"]) if paths and paths.get("graph_html") else None,
        Path(run_dir) / "site" / "graph.html",
        Path(run_dir) / "graph.html",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate
    return None


def _render_graph_inline(
    run_dir: Path,
    paths: dict[str, Any] | None = None,
    key_prefix: str = "graph",
    allow_inline: bool = False,
) -> None:
    graph_file = _graph_file(run_dir, paths)
    if graph_file is None:
        st.info("No graph.html was found for this run.")
        return

    try:
        raw = graph_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        st.error(f"Could not read the graph: {exc}")
        return

    if not allow_inline:
        st.caption(
            "This run was not generated in the current browser session, so its "
            "HTML is offered as a download only."
        )
    elif len(raw) > _MAX_GRAPH_HTML:
        st.warning("The graph page is unusually large; use the download link below.")
    else:
        from streamlit.components.v1 import html as component_html

        st.caption("Interactive Pyvis graph — drag nodes, zoom and hover for details.")
        component_html(raw, height=760, scrolling=True)

    st.download_button(
        "Download graph.html",
        data=graph_file.read_bytes(),
        file_name="graph.html",
        key=f"{key_prefix}::graph_dl::{run_dir.resolve()}::{graph_file.name}",
    )


def _render_docs_inline(
    docs: list[DocUnit], run_dir: Path, key_prefix: str = "docs"
) -> None:
    if not docs:
        st.info("No documentation units were found in this run.")
        return

    kinds = sorted({str(doc.kind or "other") for doc in docs})
    selected_kinds = st.multiselect(
        "Documentation kinds", kinds, default=kinds,
        key=f"{key_prefix}::doc_kinds::{run_dir.resolve()}",
    )
    needle = st.text_input(
        "Filter documentation", placeholder="name, summary or claim text",
        key=f"{key_prefix}::doc_filter::{run_dir.resolve()}",
    ).strip().lower()

    shown = 0
    for doc in docs:
        if str(doc.kind or "other") not in selected_kinds:
            continue
        haystack = " ".join(
            str(doc.name or ""), str(doc.summary or ""), str(doc.text or "")
        ).lower()
        if needle and needle not in haystack:
            continue
        if shown >= _MAX_DOCS_SHOWN:
            st.warning(f"Showing only the first {_MAX_DOCS_SHOWN} matching units.")
            break
        shown += 1

        with st.expander(f"**{html_lib.escape(str(doc.kind or 'other'))}** · {html_lib.escape(str(doc.name or doc.id))}"):
            st.text(doc.summary or "No summary available.")
            for claim in doc.claims or []:
                text = str(getattr(claim, "text", "") or "")
                supported = bool(getattr(claim, "supported", False))
                status = "supported" if supported else "not supported"
                st.markdown(f"**{html_lib.escape(str(getattr(claim, 'kind', 'claim')))}** · {status}")
                st.text(text or "(empty claim)")
                reason = str(getattr(claim, "verdict_reason", "") or "")
                if reason:
                    st.caption(f"Verifier: {html_lib.escape(reason)}")
                rewrite = str(getattr(claim, "rewritten_text", "") or "")
                if rewrite:
                    st.caption(f"Rewrite: {html_lib.escape(rewrite)}")
                cites = [
                    _citation_markdown(c) for c in (getattr(claim, "citations", []) or [])
                ]
                if cites:
                    st.markdown("Citations: " + ", ".join(cites))
            unit_cites = [_citation_markdown(c) for c in (doc.citations or [])]
            if unit_cites:
                st.markdown("Unit citations: " + ", ".join(unit_cites))
            tools = [str(item) for item in (getattr(doc, "tool_calls", []) or [])]
            if tools:
                st.caption("Exploration tools: " + ", ".join(html_lib.escape(t) for t in tools))

    index_md = Path(run_dir) / "site" / "docs" / "index.md"
    if index_md.is_file():
        with st.expander("Generated Markdown index"):
            try:
                st.code(index_md.read_text(encoding="utf-8"), language="markdown")
            except (OSError, UnicodeError):
                st.caption("Index could not be read.")


def _show_answer(answer: dict[str, Any] | None) -> None:
    if not answer:
        return
    st.subheader("Answer")
    st.text(str(answer.get("answer") or "Not available."))
    citations = answer.get("citations") or []
    if citations:
        links: list[str] = []
        for item in citations:
            try:
                links.append(_citation_markdown(Citation.from_dict(item)))
            except (TypeError, ValueError, KeyError):
                continue
        if links:
            st.markdown("Citations: " + ", ".join(links))
    question = str(answer.get("question") or "").strip()
    if question:
        st.caption(f"Question: {html_lib.escape(question)}")


def _render_qa_inline(
    run_dir: Path,
    docs: list[DocUnit],
    metrics: dict[str, Any],
    config: Config,
    keys_ready: bool,
    key_prefix: str = "qa",
) -> None:
    answer_key = f"qa::{run_dir.resolve()}"
    stored = st.session_state.get(answer_key)
    if stored:
        _show_answer(stored)
        if st.button("Clear answer", key=f"{key_prefix}::qa_clear::{run_dir.resolve()}"):
            st.session_state.pop(answer_key, None)
            st.rerun()

    question = st.text_input(
        "Ask a question about this run",
        placeholder="e.g. What does Signer.unsign do?",
        key=f"{key_prefix}::qa_input::{run_dir.resolve()}",
    )
    if not st.button("Ask", type="primary", key=f"{key_prefix}::qa_ask::{run_dir.resolve()}"):
        return
    if not question.strip():
        st.warning("Type a question first.")
        return
    if not keys_ready:
        st.error("A real API key is required for QA. Mock answering is disabled.")
        return

    from codelens.llm.client import LLMClient

    with st.spinner("Retrieving documentation and answering..."):
        try:
            with _temporary_keys():
                llm = LLMClient(config, stage="qa")
                answer = answer_question(
                    llm, docs, _load_store(run_dir, metrics), question.strip(),
                    qid="ui-question",
                )
        except Exception as exc:  # noqa: BLE001 - UI must show a clean error
            from codelens.security import redact

            st.error(redact(str(exc)))
            return
    payload = answer.to_dict()
    st.session_state[answer_key] = payload
    _show_answer(payload)


def _render_results_workspace(
    run_dir: Path,
    config: Config,
    keys_ready: bool,
    *,
    result: dict[str, Any] | None = None,
    key_prefix: str = "results",
    allow_inline_graph: bool = False,
) -> None:
    run_dir = Path(run_dir)
    metrics = _load_metrics(run_dir) or (result or {})
    paths = (result or {}).get("paths") or {}
    docs = _load_docs(run_dir)
    if not docs and paths.get("docs"):
        docs = _docs_from_file(Path(paths["docs"]))

    st.subheader("Run results")
    cols = st.columns(4)
    cols[0].metric("Doc units", metrics.get("doc_units", len(docs)))
    cols[1].metric("Graph nodes", metrics.get("graph_nodes", "—"))
    cols[2].metric("Graph edges", metrics.get("graph_edges", "—"))
    calls = metrics.get("calls") or {}
    cols[3].metric("LLM stages", len(calls) if isinstance(calls, dict) else "—")

    tabs = st.tabs(["Documentation", "Graph", "Ask / answers", "Files"])
    with tabs[0]:
        _render_docs_inline(docs, run_dir, key_prefix=f"{key_prefix}::docs")
    with tabs[1]:
        _render_graph_inline(
            run_dir, paths, key_prefix=f"{key_prefix}::graph",
            allow_inline=allow_inline_graph,
        )
    with tabs[2]:
        _render_qa_inline(run_dir, docs, metrics, config, keys_ready, key_prefix=f"{key_prefix}::qa")
        if result and result.get("answer"):
            st.caption("Answer produced during the run:")
            _show_answer(result["answer"])
    with tabs[3]:
        details: dict[str, Any] = {
            "repository": metrics.get("repo_path") or (result or {}).get("repo"),
            "output": str(run_dir),
            "limits": metrics.get("limits", {}),
            "flags": metrics.get("flags", {}),
            "calls": calls,
        }
        st.json(details)
        for label, key in (
            ("Documentation JSON", "docs"),
            ("Metrics JSON", "metrics"),
            ("Graph snapshot", "graph"),
            ("MkDocs config", "site"),
            ("Documentation home", "site_index"),
            ("Interactive graph", "graph_html"),
        ):
            value = paths.get(key) or (run_dir / f"{key}.json")
            path = Path(value)
            if path.is_file():
                st.download_button(
                    f"Download {label}",
                    data=path.read_bytes(),
                    file_name=path.name,
                    key=f"{key_prefix}::dl::{run_dir.resolve()}::{key}",
                )


def _show_result(
    result: dict[str, Any], config: Config, keys_ready: bool, key_prefix: str = "run"
) -> None:
    run_dir = Path(result["out"])
    st.session_state["last_run_dir"] = str(run_dir)
    st.session_state["last_result"] = result
    st.session_state.pop(f"qa::{run_dir.resolve()}", None)
    trusted = set(st.session_state.get("trusted_graph_files", set()))
    graph_file = _graph_file(run_dir, result.get("paths") or {})
    if graph_file is not None:
        trusted.add(str(graph_file.resolve()))
        st.session_state["trusted_graph_files"] = trusted
    _render_results_workspace(
        run_dir, config, keys_ready, result=result, key_prefix=key_prefix,
        allow_inline_graph=True,
    )


def _render_run_tab(config: Config, keys_ready: bool) -> None:
    just_rendered = False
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
                with _temporary_keys():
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
            from codelens.security import redact

            status.caption("Stopped.")
            st.error(redact(str(exc)))
            st.caption(
                "If this was a quota error, wait for the cooldown shown above "
                "or lower CODELENS_RPM in .env, then retry."
            )
            return
        progress_bar.progress(1.0)
        status.empty()
        st.success("CodeLens finished. Results are shown below.")
        _show_result(result, run_config, keys_ready, key_prefix="run")
        just_rendered = True

    last_dir = st.session_state.get("last_run_dir")
    if not just_rendered and last_dir and Path(last_dir).is_dir():
        trusted = set(st.session_state.get("trusted_graph_files", set()))
        graph_file = _graph_file(Path(last_dir))
        allow = graph_file is not None and str(graph_file.resolve()) in trusted
        with st.expander("Reopen the last run results", expanded=False):
            _render_results_workspace(
                Path(last_dir), config, keys_ready, key_prefix="last",
                allow_inline_graph=allow,
            )


def _render_browse_tab(config: Config, keys_ready: bool) -> None:
    st.subheader("Browse an existing run")
    root = st.text_input("Run root", value="workspace")
    runs = _run_dirs(Path(root).expanduser())
    if not runs:
        st.info(f"No run directories found under {root}.")
        return
    selected = st.selectbox("Run directory", [str(path) for path in runs])
    _render_results_workspace(Path(selected), config, keys_ready, key_prefix="browse")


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
