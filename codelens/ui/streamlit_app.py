"""Streamlit client for running and exploring CodeLens workspaces.

The client is one guided page: choose a local folder or a public GitHub URL,
select a run depth, start the real-provider pipeline and read the graph,
documentation, answers and downloads without leaving the page. It never falls
back to mock data: API keys come from ``.env`` or the sidebar for the current
browser session only.
"""

from __future__ import annotations

import html as html_lib
import io
import json
import os
import time
import zipfile
from contextlib import contextmanager
from dataclasses import replace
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
from codelens.workspace import parse_github_url

_DEFAULT_CHAIN = "gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b"
_MAX_GRAPH_HTML = 8_000_000
_MAX_DOCS_SHOWN = 200
_MAX_ZIP_BYTES = 64_000_000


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
    keys_ready = _provider_ready(config)
    if keys_ready:
        st.sidebar.success("A real provider key is ready.")
    else:
        st.sidebar.error("No real provider key detected.")
    return config, keys_ready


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


def _citation_markdown(
    citation: Citation, repo_url: str | None = None, ref: str | None = None
) -> str:
    """Render a citation, linking to the analysed GitHub repository when known."""

    file_name = str(citation.file or "unknown")
    start = max(int(citation.start_line or 1), 1)
    end = max(int(citation.end_line or start), start)
    label = f"{file_name}:{start}-{end}" if end > start else f"{file_name}:{start}"
    safe_label = html_lib.escape(label, quote=False)
    if not repo_url:
        return safe_label
    try:
        owner, repo = parse_github_url(repo_url)
    except ValueError:
        return safe_label
    safe_ref = quote(str(ref or "main").strip() or "main", safe="/.")
    url = (
        f"https://github.com/{owner}/{repo}/blob/{safe_ref}/"
        f"{quote(file_name, safe='/')}#L{start}"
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


def _zip_run(run_dir: Path) -> tuple[bytes, int]:
    """Package one complete run into an in-memory ZIP for one-click download."""

    base = Path(run_dir)
    buffer = io.BytesIO()
    total = 0
    skipped = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                skipped += 1
                continue
            if total + len(data) > _MAX_ZIP_BYTES:
                skipped += 1
                continue
            total += len(data)
            archive.writestr(path.relative_to(base).as_posix(), data)
    return buffer.getvalue(), skipped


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

        st.caption(
            "A focused Pyvis map with every file, module, class and function. "
            "Expansion happens in place: packages stay on top, their files grow "
            "underneath, then symbols and members, so nothing is replaced. Open "
            "Relations to filter calls, imports and inheritance per kind, turn "
            "edge labels on or off, or search to jump straight to a symbol. "
            "Layout stays frozen, spaced and readable at every step."
        )
        component_html(raw, height=760, scrolling=True)

    graph_json = (
        Path(paths["graph"])
        if paths and paths.get("graph")
        else Path(run_dir) / "graph.json"
    )

    left, right = st.columns([1, 1])
    with left:
        st.download_button(
            "Download graph.html",
            data=graph_file.read_bytes(),
            file_name="graph.html",
            key=f"{key_prefix}::graph_dl::{run_dir.resolve()}::{graph_file.name}",
        )
    if graph_json.is_file():
        with right:
            if st.button(
                "Regenerate graph",
                key=f"{key_prefix}::graph_regen::{run_dir.resolve()}",
                help="Rebuild this page from the saved graph.json. No LLM calls.",
            ):
                try:
                    from codelens.graph.store import GraphStore
                    from codelens.graph.visualize import render_graph

                    render_graph(GraphStore.load(graph_json), graph_file)
                except (OSError, ValueError) as exc:
                    st.error(f"Could not regenerate the graph: {exc}")
                else:
                    st.rerun()


def _render_docs_inline(
    docs: list[DocUnit], run_dir: Path, key_prefix: str = "docs",
    repo_url: str | None = None, ref: str | None = None,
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
            [str(doc.name or ""), str(doc.summary or ""), str(doc.text or "")]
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
                    _citation_markdown(c, repo_url, ref)
                    for c in (getattr(claim, "citations", []) or [])
                ]
                if cites:
                    st.markdown("Citations: " + ", ".join(cites))
            unit_cites = [
                _citation_markdown(c, repo_url, ref) for c in (doc.citations or [])
            ]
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


def _show_answer(
    answer: dict[str, Any] | None,
    repo_url: str | None = None,
    ref: str | None = None,
) -> None:
    if not answer:
        return
    st.subheader("Answer")
    st.text(str(answer.get("answer") or "Not available."))
    citations = answer.get("citations") or []
    if citations:
        links: list[str] = []
        for item in citations:
            try:
                links.append(_citation_markdown(Citation.from_dict(item), repo_url, ref))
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
    repo_url: str | None = None,
    ref: str | None = None,
) -> None:
    answer_key = f"qa::{run_dir.resolve()}"
    stored = st.session_state.get(answer_key)
    if stored:
        _show_answer(stored, repo_url, ref)
        if st.button("Clear answer", key=f"{key_prefix}::qa_clear::{run_dir.resolve()}"):
            st.session_state.pop(answer_key, None)
            st.rerun()

    question = st.text_input(
        "Ask anything about this codebase",
        placeholder="e.g. Where is the signature verified? Or: explain Signer.unsign",
        key=f"{key_prefix}::qa_input::{run_dir.resolve()}",
    )
    st.caption(
        "Answers search both the generated documentation and the live code "
        "graph. Each new question costs one LLM call; repeated prompts are free "
        "from the disk cache."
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
                    qid="ui-question", use_code=True,
                )
        except Exception as exc:  # noqa: BLE001 - UI must show a clean error
            from codelens.security import redact

            st.error(redact(str(exc)))
            return
    payload = answer.to_dict()
    st.session_state[answer_key] = payload
    _show_answer(payload, repo_url, ref)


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
    source = metrics.get("source") or (result or {}).get("source") or {}
    source = source if isinstance(source, dict) else {}
    repo_url = source.get("url")
    ref = source.get("ref")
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

    zip_data, skipped = _zip_run(run_dir)
    st.download_button(
        "Download all results (ZIP)",
        data=zip_data,
        file_name=f"{run_dir.name}_results.zip",
        key=f"{key_prefix}::zip::{run_dir.resolve()}",
    )
    if skipped:
        st.caption(f"{skipped} large or unreadable files were not included in the ZIP.")

    tabs = st.tabs(["Documentation", "Graph", "Ask / answers", "Files"])
    with tabs[0]:
        _render_docs_inline(
            docs, run_dir, key_prefix=f"{key_prefix}::docs",
            repo_url=repo_url, ref=ref,
        )
    with tabs[1]:
        _render_graph_inline(
            run_dir, paths, key_prefix=f"{key_prefix}::graph",
            allow_inline=allow_inline_graph,
        )
    with tabs[2]:
        _render_qa_inline(
            run_dir, docs, metrics, config, keys_ready,
            key_prefix=f"{key_prefix}::qa", repo_url=repo_url, ref=ref,
        )
        if result and result.get("answer"):
            st.caption("Answer produced during the run:")
            _show_answer(result["answer"], repo_url, ref)
    with tabs[3]:
        details: dict[str, Any] = {
            "repository": metrics.get("repo_path") or (result or {}).get("repo"),
            "github_source": repo_url or "—",
            "source_ref": ref or "—",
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
            ("Code graph", "graph_html"),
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


def _remember_result(result: dict[str, Any]) -> None:
    """Keep the last run in session state and trust its graph for inline use."""

    run_dir = Path(result["out"]).resolve()
    st.session_state["last_run_dir"] = str(run_dir)
    st.session_state["last_result"] = result
    st.session_state.pop(f"qa::{run_dir}", None)
    trusted = set(st.session_state.get("trusted_graph_files", set()))
    graph_file = _graph_file(run_dir, result.get("paths") or {})
    if graph_file is not None:
        trusted.add(str(graph_file.resolve()))
        st.session_state["trusted_graph_files"] = trusted


def _show_result(
    result: dict[str, Any], config: Config, keys_ready: bool, key_prefix: str = "run"
) -> None:
    _remember_result(result)
    _render_results_workspace(
        Path(result["out"]), config, keys_ready, result=result, key_prefix=key_prefix,
        allow_inline_graph=True,
    )


def _render_previous_runs(config: Config, keys_ready: bool) -> None:
    """Open an earlier run inline without asking the user to browse files."""

    with st.expander("Open an earlier run", expanded=False):
        root = st.text_input(
            "Folder containing runs", value="workspace",
            key="workspace::browse_root",
        )
        runs = _run_dirs(Path(root).expanduser())
        if not runs:
            st.info(f"No run directories found under {root}. Run CodeLens above first.")
            return
        selected = st.selectbox(
            "Existing run", [str(path) for path in runs],
            key="workspace::browse_select",
        )
        if st.button("Open selected run", key="workspace::browse_open"):
            st.session_state["selected_run_dir"] = str(Path(selected).resolve())

        active = str(st.session_state.get("selected_run_dir") or "")
        if not active or not Path(active).is_dir():
            return
        last = st.session_state.get("last_result") or {}
        last_dir = str(Path(str(last.get("out") or "")).resolve()) if last.get("out") else ""
        if active == last_dir:
            st.caption("This is the run shown in section 4.")
            return
        _render_results_workspace(
            Path(active), config, keys_ready, key_prefix="browse",
            allow_inline_graph=False,
        )


def _render_workspace(config: Config, keys_ready: bool) -> None:
    """One guided page: source -> depth -> run -> results."""

    st.subheader("1 · Choose the code to analyse")
    source_mode = st.radio(
        "Source type", ["Local folder", "GitHub repository"],
        horizontal=True, key="workspace::source_mode",
    )
    from_github = source_mode == "GitHub repository"
    branch: str | None = None
    reclone = False
    if from_github:
        source_value = st.text_input(
            "GitHub repository URL", placeholder="https://github.com/owner/repo",
            key="workspace::github",
            help="Public HTTPS GitHub repositories only. The clone is saved under data/github/.",
        )
        branch = st.text_input(
            "Branch (optional)", placeholder="main",
            key="workspace::branch",
        ).strip() or None
        reclone = st.checkbox(
            "Refresh the local clone", value=False, key="workspace::reclone",
        )
    else:
        source_value = st.text_input(
            "Local Python repository",
            value=os.environ.get("CODELENS_REPO_PATH", "data/repos/itsdangerous"),
            key="workspace::repo",
        )
        st.caption(
            "Use an absolute path, or a path relative to the folder where you started CodeLens."
        )

    question = st.text_input(
        "Question to answer after the run (optional)",
        placeholder="e.g. What does Signer.unsign do?",
        key="workspace::question",
    )
    out_path = st.text_input(
        "Save results in", value="workspace", key="workspace::out",
        help="All artifacts are written here and can be downloaded from section 4.",
    )

    st.subheader("2 · Choose the depth")
    preset = st.radio(
        "Run depth",
        [
            "Full (fast — 30 units, ~8 calls, ~2 min)",
            "Instant (graph + live Q&A, ~2 calls)",
            "Quick (recommended for a first test)",
            "Full (thorough — 30 units, ~90 calls)",
        ],
        horizontal=True, key="workspace::depth",
    )
    fast_full = preset.startswith("Full (fast")
    instant = preset.startswith("Instant")
    quick = preset.startswith("Quick")
    st.caption(
        "The default Full (fast) keeps all 30 documentation units, tools and "
        "citable claims, but batches the LLM work into about 8 calls (~2 min at "
        "5 RPM). Thorough Full uses 90 calls (~18 min). Nothing is billed until "
        "you press Run."
    )
    with st.expander("Fine-tuning (optional)", expanded=False):
        col1, col2, col3 = st.columns(3)
        use_graph = col1.checkbox("Build / use graph", value=True, key="workspace::graph")
        use_exploration = col2.checkbox(
            "Exploration agent", value=True, key="workspace::explore"
        )
        use_verifier = col3.checkbox("Claim verifier", value=True, key="workspace::verify")
        rpm = st.slider(
            "Requests per minute",
            min_value=1, max_value=30, value=int(getattr(config, "rpm", 5)),
            help="Raise this only if your free tier tolerates it; lower it after a cooldown.",
        )
        batch_verify = st.checkbox(
            "Batch verification (fewer calls, same per-claim verdicts)",
            value=True, key="workspace::batch_verify",
        )
        st.caption(
            "Full (fast) and Full (thorough) both cover 16 functions, 10 modules, "
            "3 subsystems and architecture; fast batches the calls. "
            "Quick covers 2 functions and 1 module (~12 calls). "
            "Instant skips exploration and verification (~2 calls)."
        )

    st.subheader("3 · Run")
    if not keys_ready:
        st.error(
            "No real API key is detected. Add GEMINI_API_KEY or GROQ_API_KEY to .env "
            "or type one in the sidebar. Mock output is disabled."
        )

    if st.button("Run CodeLens", type="primary", key="workspace::run"):
        if not keys_ready:
            return
        if not str(source_value or "").strip():
            st.error("Enter a local folder or a GitHub URL first.")
            return

        from codelens.workspace import github_ref, prepare_source, run_workspace

        progress_bar = st.progress(0.0, text="Preparing source...")
        status = st.empty()
        started = time.monotonic()

        def show_status(message: str) -> None:
            status.caption(f"{message} · {time.monotonic() - started:.0f}s elapsed")

        def source_progress(message: str, fraction: float) -> None:
            show_status(message)
            progress_bar.progress(max(0.0, min(0.05, 0.05 * fraction)))

        def ui_progress(message: str, fraction: float) -> None:
            show_status(message)
            progress_bar.progress(0.05 + 0.95 * max(0.0, min(1.0, fraction)))

        try:
            with st.spinner("Preparing the source and running the LLM stages..."):
                with _temporary_keys():
                    repo = prepare_source(
                        source_value.strip(),
                        config,
                        from_github=from_github,
                        branch=branch,
                        reclone=reclone,
                        progress=source_progress,
                    )
                    run_config = config.instant() if instant else config.quick() if quick else config
                    if fast_full:
                        run_config = replace(run_config, max_claims_per_doc=2)
                    if rpm != run_config.rpm:
                        run_config = replace(run_config, rpm=rpm)
                    result = run_workspace(
                        repo,
                        Path(out_path).expanduser(),
                        run_config,
                        use_graph=use_graph,
                        use_exploration=use_exploration and not instant,
                        use_verifier=use_verifier and not instant,
                        config_name=(
                            "instant" if instant else "quick" if quick
                            else "fast" if fast_full else "full"
                        ),
                        question=question.strip() or None,
                        source_url=source_value.strip() if from_github else None,
                        source_ref=github_ref(repo, branch) if from_github else None,
                        progress=ui_progress,
                        verify_batch_size=(
                            10 if fast_full and batch_verify
                            else 4 if batch_verify else 1
                        ),
                        fast=fast_full,
                    )
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            from codelens.security import redact

            status.caption("Stopped.")
            st.error(redact(str(exc)))
            st.caption(
                "If this was a quota error, wait for the cooldown shown in the error "
                "or lower CODELENS_RPM in .env, then run again."
            )
            return

        progress_bar.progress(1.0, text="Done")
        _remember_result(result)
        st.session_state["selected_run_dir"] = str(Path(result["out"]).resolve())
        st.session_state["flash"] = "CodeLens finished. Everything is shown in section 4."
        st.rerun()

    st.subheader("4 · Results")
    last = st.session_state.get("last_result")
    last_dir = Path(str((last or {}).get("out") or ""))
    if last and last_dir.is_dir():
        trusted = set(st.session_state.get("trusted_graph_files", set()))
        graph_file = _graph_file(last_dir, (last or {}).get("paths") or {})
        allow = graph_file is not None and str(graph_file.resolve()) in trusted
        _render_results_workspace(
            last_dir, config, keys_ready, result=last, key_prefix="last",
            allow_inline_graph=allow,
        )
    else:
        st.info("Complete step 3 to see documentation, the graph and answers right here.")

    _render_previous_runs(config, keys_ready)


def main() -> None:
    """Run the Streamlit application (or print guidance if unavailable)."""

    if st is None:
        print("Streamlit is not installed. Install it with: pip install -r requirements.txt")
        return

    st.set_page_config(page_title="CodeLens", layout="wide")
    st.title("CodeLens — one guided workspace")
    st.caption(
        "Choose a local folder or a GitHub URL, run the analysis, then read and "
        "download every result on this same page."
    )
    flash = st.session_state.pop("flash", None)
    if flash:
        st.success(flash)

    try:
        config, keys_ready = _sidebar_config()
    except ValueError as exc:
        st.error(str(exc))
        return

    _render_workspace(config, keys_ready)


if __name__ == "__main__":
    main()
