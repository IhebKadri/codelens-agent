"""Streamlit client for running and exploring CodeLens workspaces.

The client is one guided page: choose a local folder or a public GitHub URL,
run the real-provider pipeline, then explore the answer in a chatbot, the
generated documentation, the interactive graph and the source files. The four
views are connected: every citation can jump to the graph, the docs or the
file it came from. API keys come from ``.env`` or the sidebar for the current
browser session only, and mock output is always disabled.
"""

from __future__ import annotations

import html as html_lib
import io
import json
import math
import os
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable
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
_MAX_FILE_BYTES = 2_000_000
_MAX_FILE_LINES = 260
_MAX_CHAT_MESSAGES = 60
_VIEWS = ("Ask", "Documentation", "Graph", "Files")
_DOCS_PER_PAGE = 8
_KIND_ORDER = {"architecture": 0, "subsystem": 1, "module": 2, "class": 3, "function": 4}
_CSS = """
<style>
  :root {
    --cl-ink: #e6e8ee;
    --cl-muted: #a0a8b8;
    --cl-line: #2a2f3a;
    --cl-surface: #171a23;
    --cl-surface-2: #0f1117;
    --cl-surface-3: #1d2230;
    --cl-accent: #7c8cff;
    --cl-accent-soft: rgba(124, 140, 255, 0.14);
    --cl-good: #7dd3a8;
    --cl-good-bg: rgba(34, 197, 94, 0.12);
    --cl-warn: #f0c36a;
    --cl-warn-bg: rgba(245, 158, 11, 0.12);
  }
  .block-container { padding-top: 2rem; padding-bottom: 2.5rem; max-width: 1400px; }
  [data-testid="stAppViewContainer"] { background: var(--cl-surface-2); color: var(--cl-ink); }
  [data-testid="stHeader"] { background: transparent; }
  [data-testid="stSidebar"] { background: #12151d; border-right: 1px solid var(--cl-line); }
  [data-testid="stSidebar"] > div:first-child { padding-top: 1.25rem; }

  /* Typography / surfaces */
  .cl-muted { color: var(--cl-muted); font-size: 0.86rem; line-height: 1.5; }
  .cl-title { font-weight: 600; font-size: 0.95rem; color: var(--cl-ink); }
  .cl-path {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.78rem; color: #d7dbea; background: #1b2030;
    border: 1px solid #343b4d; border-radius: 6px; padding: 0.1rem 0.45rem;
    word-break: break-word;
  }
  .cl-stat { display:inline-block; margin: 0.2rem 0.85rem 0.2rem 0; font-size: 0.82rem; color: var(--cl-muted); }
  .cl-stat b { color: var(--cl-ink); font-weight: 600; }

  /* Badges */
  .cl-chip {
    display:inline-flex; align-items:center; gap:.3rem; border-radius: 999px;
    padding: 0.12rem 0.6rem; font-size: 0.7rem; font-weight: 600;
    letter-spacing: 0.01em; background: var(--cl-accent-soft); color: #c7d2fe;
    border: 1px solid #3b4266; margin-right: 0.35rem; white-space: nowrap;
  }
  .cl-chip.green { background: var(--cl-good-bg); color: #9ae6b4; border-color: #2f6b4f; }
  .cl-chip.amber { background: var(--cl-warn-bg); color: #f6d48a; border-color: #7a5a1f; }
  .cl-chip.slate { background: #232836; color: #c5ccda; border-color: #3a4152; }
  .cl-card-title { display:flex; align-items:center; flex-wrap:wrap; gap:0.4rem; margin-bottom: 0.25rem; }
  .cl-breadcrumb {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.8rem; color: var(--cl-muted); margin-bottom: 0.35rem;
  }
  .cl-breadcrumb b { color: var(--cl-ink); font-weight: 600; }
  .cl-breadcrumb span { color: #5b6785; margin: 0 0.3rem; }
  .cl-file-name { font-weight: 600; color: var(--cl-ink); }
  .cl-count { color: var(--cl-muted); font-size: 0.78rem; margin-left: 0.3rem; }

  /* Chat */
  div[data-testid="stChatMessage"] {
    border: none;
    border-radius: 0;
    padding: 0.55rem 0.25rem;
    margin: 0.1rem 0;
    background: transparent;
    box-shadow: none;
  }
  div[data-testid="stChatMessage"] p,
  div[data-testid="stChatMessage"] li,
  div[data-testid="stChatMessage"] span,
  div[data-testid="stChatMessage"] label,
  div[data-testid="stChatMessage"] code { color: var(--cl-ink); }
  div[data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] { color: var(--cl-ink); line-height: 1.65; }
  div[data-testid="stChatMessage"] [data-testid="stChatMessageAvatarUser"],
  div[data-testid="stChatMessage"] [data-testid="stChatMessageAvatarAssistant"] { border-radius: 10px; }

  .cl-suggest-label {
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #8b93a6;
    margin: 0.2rem 0 0.65rem 0;
    text-align: center;
  }
  .cl-empty-wrap { max-width: 720px; margin: 2.2rem auto 0.5rem auto; text-align: center; }
  .cl-empty-icon {
    width: 44px;
    height: 44px;
    margin: 0 auto 0.9rem auto;
    border-radius: 14px;
    background: #1e2433;
    border: 1px solid #343b4d;
    display: flex;
    align-items: center;
    justify-content: center;
    color: #c7d2fe;
    font-size: 1.1rem;
    font-weight: 700;
  }
  .cl-empty-title { font-size: 1.6rem; font-weight: 650; color: #f3f4f8; margin: 0 0 0.35rem 0; letter-spacing: -0.01em; }
  .cl-empty-sub { color: #9aa3b5; font-size: 0.94rem; margin-bottom: 1.5rem; line-height: 1.6; }
  .cl-source-label {
    color: #8b93a6;
    font-size: 0.7rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin: 0.55rem 0 0.25rem 0;
  }

  /* Buttons */
  .stButton > button {
    border-radius: 10px; border: 1px solid #343b4d;
    background: #171b24; color: #d7dbea; font-weight: 500;
    padding: 0.55rem 0.85rem; min-height: 2.5rem;
    transition: background 120ms ease, border-color 120ms ease, color 120ms ease;
  }
  .stButton > button:hover {
    border-color: #5b6785; background: #1f2532; color: #ffffff;
  }
  .stButton > button[kind="primary"] {
    background: var(--cl-accent); color: #0f1117; border-color: var(--cl-accent);
    font-weight: 600;
  }
  .stButton > button[kind="primary"]:hover {
    background: #98a4ff; border-color: #98a4ff; color: #0f1117;
  }
  /* Chat input */
  [data-testid="stChatInput"] > div {
    border-radius: 14px !important;
  }
  [data-testid="stChatInput"] textarea {
    font-size: 0.94rem !important;
  }

  /* Inputs */
  div[data-baseweb="input"] > div,
  div[data-baseweb="select"] > div,
  div[data-baseweb="base-input"] > div,
  div[data-baseweb="textarea"] > div {
    background: #171b24 !important; color: var(--cl-ink) !important;
    border-color: #3a4152 !important;
  }
  div[data-baseweb="input"] input,
  div[data-baseweb="select"] input,
  div[data-baseweb="textarea"] textarea,
  textarea, input { color: var(--cl-ink) !important; -webkit-text-fill-color: var(--cl-ink) !important; }
  div[data-baseweb="select"] * { color: var(--cl-ink) !important; }
  label, .stMarkdown p, .stMarkdown li, .stMarkdown h1, .stMarkdown h2, .stMarkdown h3,
  .stMarkdown h4, .stCaption, [data-testid="stMetricLabel"],
  [data-testid="stMetricValue"], [data-testid="stWidgetLabel"] p { color: var(--cl-ink); }
  [data-testid="stCaptionContainer"] * { color: var(--cl-muted) !important; }

  /* Segmented control / pills */
  div[data-testid="stSegmentedControl"] button,
  div[data-testid="stPills"] button {
    color: #d7dbea !important; background: #171b24 !important;
    border: 1px solid #3a4152 !important;
  }
  div[data-testid="stSegmentedControl"] button:hover,
  div[data-testid="stPills"] button:hover {
    background: #232938 !important; color: #ffffff !important;
  }
  div[data-testid="stSegmentedControl"] button[aria-pressed="true"],
  div[data-testid="stPills"] button[aria-pressed="true"] {
    background: rgba(124, 140, 255, 0.18) !important; color: #dbe1ff !important;
    border-color: #6f7de6 !important; font-weight: 600;
  }

  /* Containers / expanders / alerts */
  div[data-testid="stExpander"], details {
    background: #171a23; border: 1px solid var(--cl-line); border-radius: 10px;
  }
  div[data-testid="stAlert"] { border-radius: 10px; }
  div[data-testid="stVerticalBlockBorderWrapper"] { background: #171a23; border-color: var(--cl-line); }
  div[data-testid="stNotification"] { color: var(--cl-ink); }

  /* Metrics */
  div[data-testid="stMetric"] {
    background: #171a23; border: 1px solid var(--cl-line);
    border-radius: 10px; padding: 0.75rem 1rem;
  }
  div[data-testid="stMetricValue"] { color: var(--cl-ink); font-size: 1.5rem; }
  div[data-testid="stMetricLabel"] { color: var(--cl-muted); }

  /* Code blocks / misc */
  pre, code, [data-testid="stCode"] { color: #dbe2f1; }
  pre, [data-testid="stCode"] { background: #12151d !important; border: 1px solid var(--cl-line); }
  hr { border-color: var(--cl-line); }
  a { color: #9aa8ff; }
</style>
"""


class _FileOnlyStore:
    """Fallback store when a run has no loadable graph snapshot."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = Path(repo_path)

    def read_symbol(self, node_id: str, max_lines: int = 120) -> str:
        return ""


# ---------------------------------------------------------------------------
# Run loading and shared pure helpers
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _chain_from_config(config: Config) -> str:
    return ",".join(f"{name}/{model}" for name, model in config.llm)


_RUN_MARKERS = ("metrics.json", "graph.json", "docs.json")


def _is_run_dir(path: Path) -> bool:
    path = Path(path)
    return any((path / name).is_file() for name in _RUN_MARKERS)


def _run_dirs(root: Path, max_depth: int = 3) -> list[Path]:
    """Find CodeLens runs, whether ``root`` is one run or a folder of runs."""

    root = Path(root)
    if not root.is_dir():
        return []
    if _is_run_dir(root):
        return [root]
    base = len(root.resolve().parts)
    found: list[Path] = []
    for dirpath, dirnames, _files in os.walk(root, onerror=lambda _exc: None):
        path = Path(dirpath)
        try:
            depth = len(path.resolve().parts) - base
        except OSError:
            dirnames[:] = []
            continue
        if depth >= max_depth:
            dirnames[:] = []
        if depth > 0 and _is_run_dir(path):
            found.append(path)
    found.sort(key=lambda p: str(p))
    return found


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


# A completed run is immutable: zip it once, not on every docs/detail rerun.
_zip_run_cached = st.cache_data(show_spinner=False, ttl=600)(_zip_run) if st is not None else _zip_run


def _package_for_file(path: str) -> str:
    """Mirror the graph's package grouping so cross-links hit the right card."""

    parts = [part for part in str(path or "").replace("\\", "/").split("/") if part]
    if len(parts) <= 1:
        return "(root)"
    if parts[0] in {"src", "lib", "source", "app"} and len(parts) > 2:
        return "/".join(parts[:2])
    return parts[0]


def _kind_priority(kind: str) -> int:
    return _KIND_ORDER.get(str(kind or ""), 9)


def _doc_search_index(docs: list[DocUnit]) -> dict[str, dict[str, str]]:
    """Build a tiny normalized index once so filtering stays O(docs), not O(text²)."""

    index: dict[str, dict[str, str]] = {}
    for doc in docs:
        doc_id = str(doc.id or "")
        primary = " ".join([doc_id, str(doc.name or ""), str(doc.kind or "")]).lower()
        files = " ".join(str(c.file or "") for c in _doc_citations(doc))
        secondary = " ".join([str(doc.summary or ""), files]).lower()
        claims = " ".join(
            str(getattr(claim, "text", "") or "") for claim in (doc.claims or [])
        )
        full = " ".join([primary, secondary, str(doc.text or ""), claims]).lower()
        index[doc_id] = {"primary": primary, "secondary": secondary, "full": full}
    return index


def _filter_docs(
    docs: list[DocUnit],
    search_index: dict[str, dict[str, str]],
    query: str,
    kind: str,
    file_choice: str,
) -> list[tuple[DocUnit, int]]:
    """AND-match every search token and rank name/id hits above body hits."""

    tokens = [token for token in str(query or "").lower().split() if token]
    kind_filter = str(kind or "All")
    file_filter = str(file_choice or "All files")
    want_exact_file = "/" in file_filter
    wanted_file = file_filter.lower()

    results: list[tuple[DocUnit, int]] = []
    for doc in docs:
        if kind_filter not in {"All", ""} and str(doc.kind or "other") != kind_filter:
            continue
        if file_filter not in {"All files", ""}:
            cited = [str(c.file or "").lower() for c in _doc_citations(doc)]
            matched = (
                any(value == wanted_file for value in cited)
                if want_exact_file
                else any(
                    value == wanted_file or value.endswith("/" + wanted_file)
                    for value in cited
                )
            )
            if not matched:
                continue
        blobs = search_index.get(str(doc.id or ""))
        if tokens:
            if not blobs or not all(token in blobs["full"] for token in tokens):
                continue
            score = sum(
                3 if token in blobs["primary"] else 2 if token in blobs["secondary"] else 1
                for token in tokens
            )
        else:
            score = 0
        results.append((doc, score))

    results.sort(
        key=lambda pair: (
            -pair[1], _kind_priority(pair[0].kind), str(pair[0].name or pair[0].id)
        )
    )
    return results


def _group_files_by_folder(paths: Iterable[str]) -> dict[str, list[str]]:
    """Group normalized paths into directory buckets for a readable file tree."""

    folders: dict[str, list[str]] = {}
    for raw in paths:
        path = str(raw or "").replace("\\", "/").strip()
        if not path:
            continue
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        folders.setdefault(parent or "(root)", []).append(path)
    return {name: sorted(items) for name, items in sorted(folders.items())}


def _file_breadcrumb(path: str) -> str:
    parts = [part for part in str(path or "").replace("\\", "/").split("/") if part]
    if not parts:
        return "(root)"
    if len(parts) == 1:
        return html_lib.escape(parts[0])
    parent = html_lib.escape("/".join(parts[:-1]))
    return f"{parent}<span>›</span><b>{html_lib.escape(parts[-1])}</b>"


def _doc_citations(doc: DocUnit) -> list[Citation]:
    citations = list(doc.citations or [])
    for claim in doc.claims or []:
        citations.extend(getattr(claim, "citations", []) or [])
    return citations


def _shorten(value: Any, limit: int = 46) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _badge(kind: str, extra: str = "") -> str:
    tone = {
        "function": "", "class": "green", "module": "amber",
        "subsystem": "slate", "architecture": "slate", "file": "slate",
    }.get(str(kind or ""), "slate")
    label = html_lib.escape(str(kind or "doc"))
    if extra:
        label += " · " + html_lib.escape(str(extra))
    return f"<span class='cl-chip {tone}'>{label}</span>"


# ---------------------------------------------------------------------------
# Cross-view state and navigation
# ---------------------------------------------------------------------------


def _ui(prefix: str, name: str, default: Any) -> Any:
    key = f"{prefix}::{name}"
    if key not in st.session_state:
        st.session_state[key] = default() if callable(default) else default
    return st.session_state[key]


def _ui_set(prefix: str, name: str, value: Any) -> None:
    st.session_state[f"{prefix}::{name}"] = value


def _navigate(
    prefix: str,
    view: str | None = None,
    *,
    focus: dict[str, Any] | None = None,
    doc: str | None = None,
    file_path: str | None = None,
    question: str | None = None,
) -> None:
    """Queue a cross-view jump, then rerun so the view selector updates."""

    if view is not None:
        st.session_state[f"{prefix}::pending_view"] = view
    if focus is not None:
        st.session_state[f"{prefix}::pending_focus"] = focus
    if doc is not None:
        st.session_state[f"{prefix}::pending_doc"] = doc
    if file_path is not None:
        st.session_state[f"{prefix}::pending_file"] = file_path
    if question is not None:
        st.session_state[f"{prefix}::pending_question"] = question
    st.rerun()


def _apply_pending(prefix: str) -> None:
    pending_view = st.session_state.pop(f"{prefix}::pending_view", None)
    if pending_view in _VIEWS:
        st.session_state[f"{prefix}::view"] = pending_view

    focus = st.session_state.pop(f"{prefix}::pending_focus", None)
    if focus is not None:
        _ui_set(prefix, "graph_focus", focus)

    doc = st.session_state.pop(f"{prefix}::pending_doc", None)
    if doc is not None:
        _ui_set(prefix, "doc_focus", doc)

    file_path = st.session_state.pop(f"{prefix}::pending_file", None)
    if file_path is not None:
        _ui_set(prefix, "files_path", file_path)
        _ui_set(prefix, "files_query", "")
        _ui_set(prefix, "files_filter", "All files")

    question = st.session_state.pop(f"{prefix}::pending_question", None)
    if question:
        chat = _ui(prefix, "chat", list)
        if not chat or chat[-1].get("content") != question or chat[-1].get("role") != "user":
            chat.append({"role": "user", "content": question})
        _ui_set(prefix, "chat_pending", {"question": question})


def _submit_question(prefix: str, question: str) -> None:
    question = str(question or "").strip()
    if not question:
        return
    chat = _ui(prefix, "chat", list)
    chat.append({"role": "user", "content": question})
    _ui_set(prefix, "chat_pending", {"question": question})
    st.rerun()


# ---------------------------------------------------------------------------
# Graph / docs / files cross-links
# ---------------------------------------------------------------------------


def _nodes_by_id(store: Any) -> dict[str, dict[str, Any]]:
    loader = getattr(store, "nodes", None)
    if not callable(loader):
        return {}
    try:
        return {str(node.get("id", "")): node for node in loader() if node.get("id")}
    except Exception:
        return {}


def _overlaps(start: int, end: int, other_start: int, other_end: int) -> bool:
    return max(start, other_start) <= min(end, other_end)


def _citation_focus(citation: Citation, nodes: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    file_name = str(citation.file or "")
    symbol = str(citation.symbol or "").strip()
    if symbol and symbol in nodes:
        return {"kind": "symbol", "id": symbol}

    candidates: list[tuple[int, int, str]] = []
    for node_id, node in nodes.items():
        if str(node.get("file") or "") != file_name:
            continue
        if symbol and symbol in {
            str(node.get("id")), str(node.get("qualname")), str(node.get("name")),
        }:
            candidates.append((0, int(node.get("start_line", 0) or 0), node_id))
            continue
        kind = str(node.get("kind") or "")
        if kind not in {"module", "class", "function"}:
            continue
        start = int(node.get("start_line", 0) or 0)
        end = int(node.get("end_line", start) or start)
        if _overlaps(int(citation.start_line or 1), int(citation.end_line or 1), start, end):
            span = max(1, end - start)
            candidates.append((1, span, node_id))
    if candidates:
        candidates.sort()
        return {"kind": "symbol", "id": candidates[0][2]}
    if file_name:
        return {"kind": "file", "path": file_name}
    return None


def _doc_target(doc: DocUnit, nodes: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if doc.id and doc.id in nodes:
        return {"kind": "symbol", "id": doc.id}
    for citation in _doc_citations(doc):
        target = _citation_focus(citation, nodes)
        if target:
            if str(doc.id or "").startswith("subsystem:"):
                package = str(doc.id).split(":", 1)[1]
                if package:
                    return {"kind": "package", "name": package}
            if str(doc.id or "").startswith("architecture:"):
                target = _citation_focus(citation, nodes)
                if target and target.get("kind") == "file":
                    return {"kind": "package", "name": _package_for_file(target.get("path", ""))}
            return target
    if doc.id and ":" in doc.id:
        prefix, rest = doc.id.split(":", 1)
        if prefix in {"subsystem", "architecture"} and rest:
            return {"kind": "package", "name": rest}
    return None


def _docs_for_file(docs: Iterable[DocUnit], path: str) -> list[DocUnit]:
    matches: list[DocUnit] = []
    for doc in docs:
        if any(str(c.file or "") == path for c in _doc_citations(doc)):
            matches.append(doc)
    matches.sort(key=lambda doc: (_kind_priority(doc.kind), str(doc.name or doc.id)))
    return matches


def _docs_for_citation(docs: Iterable[DocUnit], citation: Citation) -> list[DocUnit]:
    symbol = str(citation.symbol or "")
    file_name = str(citation.file or "")
    start = int(citation.start_line or 1)
    end = int(citation.end_line or start)
    exact: list[DocUnit] = []
    overlapping: list[DocUnit] = []
    same_file: list[DocUnit] = []
    for doc in docs:
        if symbol and doc.id == symbol:
            exact.append(doc)
            continue
        for item in _doc_citations(doc):
            if str(item.file or "") != file_name:
                continue
            if _overlaps(start, end, int(item.start_line or 1), int(item.end_line or 1)):
                overlapping.append(doc)
                break
            same_file.append(doc)
            break
    for group in (exact, overlapping, same_file):
        if group:
            group.sort(key=lambda doc: (_kind_priority(doc.kind), str(doc.name or doc.id)))
            return group
    return []


def _focus_file(focus: dict[str, Any] | None, nodes: dict[str, dict[str, Any]]) -> str:
    if not focus:
        return ""
    kind = str(focus.get("kind") or "")
    if kind == "file":
        return str(focus.get("path") or "")
    if kind == "symbol":
        node = nodes.get(str(focus.get("id") or ""))
        return str((node or {}).get("file") or "")
    return ""


def _focus_label(focus: dict[str, Any] | None, nodes: dict[str, dict[str, Any]]) -> str:
    if not focus:
        return ""
    kind = str(focus.get("kind") or "")
    if kind == "package":
        return f"package {focus.get('name', '')}"
    if kind == "file":
        return f"file {focus.get('path', '')}"
    if kind == "query":
        return f"search “{focus.get('query', '')}”"
    node = nodes.get(str(focus.get("id") or ""))
    if node:
        return f"{node.get('kind', 'symbol')} {node.get('qualname') or node.get('name') or focus.get('id')}"
    return str(focus.get("id") or "symbol")


def _focus_doc(
    focus: dict[str, Any] | None,
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
) -> DocUnit | None:
    if not focus:
        return None
    if focus.get("kind") == "symbol":
        wanted = str(focus.get("id") or "")
        for doc in docs:
            if doc.id == wanted:
                return doc
    file_name = _focus_file(focus, nodes)
    if file_name:
        matches = _docs_for_file(docs, file_name)
        if matches:
            return matches[0]
    return None


# ---------------------------------------------------------------------------
# Files index
# ---------------------------------------------------------------------------


def _file_index(store: Any, docs: list[DocUnit]) -> dict[str, dict[str, Any]]:
    """Build one searchable row per source file, enriched from graph + docs."""

    index: dict[str, dict[str, Any]] = {}

    def entry(path: str) -> dict[str, Any]:
        path = str(path or "").replace("\\", "/").strip()
        row = index.setdefault(
            path,
            {
                "path": path,
                "package": _package_for_file(path),
                "file_id": "",
                "symbols": [],
                "counts": Counter(),
                "docs": [],
            },
        )
        return row

    for node in _nodes_by_id(store).values():
        path = str(node.get("file") or "").replace("\\", "/")
        if not path:
            continue
        row = entry(path)
        kind = str(node.get("kind") or "")
        if kind == "file":
            row["file_id"] = str(node.get("id") or "")
            continue
        if kind in {"module", "class", "function"}:
            row["symbols"].append(node)
            row["counts"][kind] += 1

    for doc in docs:
        for citation in _doc_citations(doc):
            if citation.file:
                row = entry(str(citation.file))
                if doc.id not in row["docs"]:
                    row["docs"].append(doc.id)

    for row in index.values():
        row["symbols"].sort(
            key=lambda node: (
                {"module": 0, "class": 1, "function": 2}.get(str(node.get("kind")), 9),
                int(node.get("start_line", 0) or 0),
                str(node.get("name") or ""),
            )
        )
        row["docs"].sort()
    return dict(sorted(index.items(), key=lambda item: item[0]))


def _file_text(store: Any, path: str, start: int = 1, end: int | None = None) -> str:
    base = Path(str(getattr(store, "repo_path", ".") or "."))
    target = base / path
    try:
        if target.stat().st_size > _MAX_FILE_BYTES:
            return ""
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    first = max(1, int(start or 1))
    last = min(len(lines), int(end or len(lines)), first + _MAX_FILE_LINES - 1)
    if last < first:
        return ""
    return "\n".join(f"{number:4d}  {lines[number - 1]}" for number in range(first, last + 1))


def _symbol_label(node: dict[str, Any]) -> str:
    kind = str(node.get("kind") or "symbol")
    name = str(node.get("qualname") or node.get("name") or node.get("id") or "")
    line = int(node.get("start_line", 0) or 0)
    suffix = f" · line {line}" if line else ""
    return f"{kind} · {_shorten(name, 64)}{suffix}"


def _chat_context(chat: list[dict[str, Any]], question: str) -> str:
    """Give short follow-ups the previous turn without changing the protocol."""

    words = question.strip().lower().split()
    follow = len(words) <= 9 or question.strip().lower().startswith(
        ("and ", "what about", "why ", "how about", "then ", "explain that", "more ")
    )
    if not follow:
        return question
    previous_answer = ""
    for message in reversed(chat):
        if message.get("role") == "assistant" and not message.get("error"):
            previous_answer = str(message.get("content") or "")
            break
    if not previous_answer:
        return question
    return (
        f"{question}\n\nPrevious answer in this conversation (use it only if relevant):\n"
        f"{previous_answer[:1400]}"
    )


# ---------------------------------------------------------------------------
# Graph rendering with cross-view focus injection
# ---------------------------------------------------------------------------


def _inject_graph_focus(raw: str, focus: dict[str, Any] | None) -> str:
    if not focus:
        return raw
    payload = json.dumps(focus, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    script = f"""
<script>
(function () {{
  var target = {payload};
  function attempt(remaining) {{
    if (typeof window.__clFocus === 'function' && window.__clFocus(target)) return;
    if (remaining > 0) window.setTimeout(function () {{ attempt(remaining - 1); }}, 150);
  }}
  function start() {{ attempt(24); }}
  if (document.readyState === 'complete') start();
  else window.addEventListener('load', start);
}})();
</script>"""
    if "</body>" in raw:
        return raw.replace("</body>", script + "\n</body>", 1)
    return raw + script


def _render_graph_inline(
    run_dir: Path,
    paths: dict[str, Any] | None,
    key_prefix: str,
    *,
    allow_inline: bool = False,
    focus: dict[str, Any] | None = None,
) -> None:
    graph_file = _graph_file(run_dir, paths)
    if graph_file is None:
        st.info("No graph.html was found for this run. Regenerate it from graph.json below.")
        return

    try:
        raw = graph_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        st.error(f"Could not read the graph: {exc}")
        return

    if allow_inline:
        if len(raw) > _MAX_GRAPH_HTML:
            st.warning("The graph page is unusually large; use the download link below.")
        else:
            from streamlit.components.v1 import html as component_html

            component_html(_inject_graph_focus(raw, focus), height=780, scrolling=True)
    else:
        st.info(
            "This earlier run is not trusted in the current browser session yet. "
            "Open it once below to render the interactive graph, or download the file."
        )
        if st.button(
            "Open graph in this session",
            key=f"{key_prefix}::graph_trust::{run_dir.resolve()}",
            type="primary",
        ):
            trusted = set(st.session_state.get("trusted_graph_files", set()))
            trusted.add(str(graph_file.resolve()))
            st.session_state["trusted_graph_files"] = trusted
            st.rerun()

    graph_json = (
        Path(paths["graph"])
        if paths and paths.get("graph")
        else Path(run_dir) / "graph.json"
    )
    with st.expander("Graph file options", expanded=False):
        left, right = st.columns([1, 1])
        with left:
            st.download_button(
                "Download graph.html",
                data=graph_file.read_bytes(),
                file_name=f"{run_dir.name}_graph.html",
                key=f"{key_prefix}::graph_dl::{run_dir.resolve()}::{graph_file.name}",
            )
        if graph_json.is_file():
            with right:
                if st.button(
                    "Regenerate from graph.json",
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
                        trusted = set(st.session_state.get("trusted_graph_files", set()))
                        trusted.add(str(graph_file.resolve()))
                        st.session_state["trusted_graph_files"] = trusted
                        st.rerun()


# ---------------------------------------------------------------------------
# Ask view (chatbot)
# ---------------------------------------------------------------------------


def _seed_chat(
    prefix: str, metrics: dict[str, Any], docs: list[DocUnit], nodes: dict[str, dict[str, Any]]
) -> None:
    if st.session_state.get(f"{prefix}::seeded"):
        return
    repo = str(metrics.get("repo") or metrics.get("source", {}).get("repo") or "this repository")
    chat = _ui(prefix, "chat", list)
    if not chat:
        chat.append(
            {
                "role": "assistant",
                "content": (
                    f"Hi! I can explain **{html_lib.escape(repo)}** from its generated "
                    f"documentation ({len(docs)} units) and its code graph "
                    f"({len(nodes)} symbols). Ask about a symbol, a file or how the "
                    "pieces fit together. Every source is one click away from the "
                    "graph, the docs and the file."
                ),
                "citations": [],
                "welcome": True,
            }
        )
    st.session_state[f"{prefix}::seeded"] = True


def _render_citation_actions(
    prefix: str,
    citations: list[Any],
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    key_suffix: str,
) -> None:
    parsed: list[Citation] = []
    for item in citations[:5]:
        try:
            parsed.append(item if isinstance(item, Citation) else Citation.from_dict(item))
        except (TypeError, ValueError, KeyError):
            continue
    if not parsed:
        return

    st.markdown("<div class='cl-source-label'>Sources</div>", unsafe_allow_html=True)
    for index, citation in enumerate(parsed):
        target = _citation_focus(citation, nodes)
        matches = _docs_for_citation(docs, citation)
        label = (
            f"{citation.file}:{citation.start_line}-{citation.end_line}"
            if citation.end_line > citation.start_line
            else f"{citation.file}:{citation.start_line}"
        )
        cols = st.columns([4.2, 0.72, 0.72, 0.72], vertical_alignment="center")
        with cols[0]:
            st.markdown(
                f"<div style='padding:0.15rem 0'><span class='cl-path'>{html_lib.escape(label)}</span></div>",
                unsafe_allow_html=True,
            )
        if target and cols[1].button("Graph", key=f"{prefix}::cite::{key_suffix}::{index}::graph", help="Open in graph"):
            _navigate(prefix, "Graph", focus=target)
        if matches and cols[2].button("Docs", key=f"{prefix}::cite::{key_suffix}::{index}::docs", help="Open documentation"):
            _navigate(prefix, "Documentation", doc=matches[0].id)
        if citation.file and cols[3].button("File", key=f"{prefix}::cite::{key_suffix}::{index}::file", help="Open source file"):
            _navigate(prefix, "Files", file_path=citation.file)


def _render_chat_message(
    prefix: str,
    message: dict[str, Any],
    index: int,
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
) -> None:
    role = str(message.get("role") or "assistant")
    with st.chat_message(role):
        st.markdown(str(message.get("content") or ""))
        if message.get("error"):
            st.caption("Check the provider key/quota, then try again.")
        _render_citation_actions(
            prefix, list(message.get("citations") or []), docs, nodes, f"m{index}"
        )


def _run_chat_pending(
    prefix: str,
    docs: list[DocUnit],
    store: Any,
    metrics: dict[str, Any],
    config: Config,
    keys_ready: bool,
    nodes: dict[str, dict[str, Any]],
) -> None:
    pending = _ui(prefix, "chat_pending", None)
    if not pending:
        return
    question = str(pending.get("question") or "").strip()
    if not question:
        _ui_set(prefix, "chat_pending", None)
        return

    chat = _ui(prefix, "chat", list)
    answer_text = ""
    citations: list[Citation] = []
    error = False

    with st.chat_message("assistant"):
        with st.status("Thinking…", expanded=False) as status:
            st.write("Searching docs and code graph…")
            if not keys_ready:
                answer_text = (
                    "A real Gemini or Groq key is required to answer questions. "
                    "Add `GEMINI_API_KEY` or `GROQ_API_KEY` in Settings. "
                    "Mock answers are disabled."
                )
                error = True
                status.update(label="Provider key missing", state="error")
            elif not docs and not nodes:
                answer_text = "This run has no documentation or graph to search yet."
                error = True
                status.update(label="Nothing to search", state="error")
            else:
                status.update(label="Generating answer…")
                try:
                    from codelens.llm.client import LLMClient

                    with _temporary_keys():
                        llm = LLMClient(config, stage="qa")
                        answer = answer_question(
                            llm,
                            docs,
                            store,
                            _chat_context(chat, question),
                            qid=f"ui-chat-{int(time.time())}",
                            use_code=True,
                        )
                    answer_text = str(answer.answer or "").strip()
                    citations = list(answer.citations or [])
                    if answer_text in {"", "Not available."} and not citations:
                        answer_text = (
                            "I couldn’t produce a grounded answer for that. "
                            "Try asking about a specific file, symbol, or behavior in this repo."
                        )
                        error = True
                        status.update(label="No grounded answer", state="error")
                    else:
                        status.update(label="Answer ready", state="complete")
                except Exception as exc:  # noqa: BLE001 - UI must show a clean error
                    from codelens.security import redact

                    answer_text = "The provider call failed. " + redact(str(exc))
                    error = True
                    status.update(label="Provider error", state="error")

        st.markdown(answer_text)
        if citations:
            _render_citation_actions(prefix, citations, docs, nodes, f"pending{len(chat)}")
        if error:
            st.caption("Check the key/quota or rephrase the question, then try again.")

    chat.append(
        {
            "role": "assistant",
            "content": answer_text,
            "citations": [citation.to_dict() for citation in citations],
            "error": error,
        }
    )
    if len(chat) > _MAX_CHAT_MESSAGES:
        del chat[: len(chat) - _MAX_CHAT_MESSAGES]
    _ui_set(prefix, "chat", chat)
    _ui_set(prefix, "chat_pending", None)


def _render_ask_view(
    prefix: str,
    docs: list[DocUnit],
    store: Any,
    metrics: dict[str, Any],
    config: Config,
    keys_ready: bool,
    nodes: dict[str, dict[str, Any]],
) -> None:
    _seed_chat(prefix, metrics, docs, nodes)
    chat = _ui(prefix, "chat", list)

    _, center, side = st.columns([0.4, 6.0, 0.8], vertical_alignment="center")
    with center:
        st.markdown(
            "<div style='max-width:860px;margin:0.1rem auto 0 auto;'>"
            "<div style='font-size:1.1rem;font-weight:650;color:#f3f4f8;'>Ask CodeLens</div>"
            "<div class='cl-muted'>Grounded answers from this repository’s docs and code graph.</div>"
            "</div>",
            unsafe_allow_html=True,
        )
    with side:
        if st.button("New chat", key=f"{prefix}::chat_clear", use_container_width=True):
            _ui_set(prefix, "chat", [])
            _ui_set(prefix, "seeded", False)
            _ui_set(prefix, "chat_pending", None)
            st.rerun()

    _, body, _ = st.columns([0.4, 6.0, 0.4])
    with body:
        show_empty = len(chat) <= 1 and not _ui(prefix, "chat_pending", None)
        if show_empty:
            repo = str(metrics.get("repo") or "this repository")
            st.markdown(
                "<div class='cl-empty-wrap'>"
                "<div class='cl-empty-icon'>C</div>"
                "<div class='cl-empty-title'>What do you want to understand?</div>"
                f"<div class='cl-empty-sub'>Ask about architecture, behavior, or a specific symbol in <b>{html_lib.escape(repo)}</b>.</div>"
                "</div>",
                unsafe_allow_html=True,
            )
            st.markdown("<div class='cl-suggest-label'>Suggested prompts</div>", unsafe_allow_html=True)
            suggestions = [
                "What is the main entry point of this repository?",
                "How do the main modules fit together?",
                "Where is the most important business logic implemented?",
            ]
            function_docs = [doc for doc in docs if str(doc.kind) == "function"]
            if function_docs:
                suggestions[2] = f"Explain {function_docs[0].name}."
            s1, s2 = st.columns(2, gap="small")
            for index, suggestion in enumerate(suggestions):
                col = s1 if index % 2 == 0 else s2
                with col:
                    if st.button(
                        suggestion,
                        key=f"{prefix}::suggest::{index}",
                        use_container_width=True,
                    ):
                        _submit_question(prefix, suggestion)
            st.markdown("<div style='height:0.75rem'></div>", unsafe_allow_html=True)

        for index, message in enumerate(chat):
            if show_empty and message.get("welcome"):
                continue
            _render_chat_message(prefix, message, index, docs, nodes)

        if _ui(prefix, "chat_pending", None):
            _run_chat_pending(prefix, docs, store, metrics, config, keys_ready, nodes)

    prompt = st.chat_input("Ask about this codebase…")
    if prompt:
        _submit_question(prefix, prompt)


# ---------------------------------------------------------------------------
# Documentation view
# ---------------------------------------------------------------------------


def _render_doc_details(
    prefix: str,
    doc: DocUnit,
    nodes: dict[str, dict[str, Any]],
    repo_url: str | None,
    ref: str | None,
    key_suffix: str,
    *,
    expanded: bool = False,
) -> None:
    st.markdown(
        f"<div class='cl-card-title'>{_badge(doc.kind)}"
        f"<span class='cl-title'>{html_lib.escape(str(doc.name or doc.id))}</span></div>",
        unsafe_allow_html=True,
    )
    summary = str(doc.summary or doc.text or "No summary available.").strip()
    st.markdown(_shorten(summary, 260) + ("…" if len(summary) > 260 else ""))

    actions = st.columns(3)
    target = _doc_target(doc, nodes)
    if target and actions[0].button(
        "Show in graph", key=f"{prefix}::doc::{key_suffix}::graph",
    ):
        _navigate(prefix, "Graph", focus=target, doc=doc.id)
    if actions[1].button(
        "Ask about this", key=f"{prefix}::doc::{key_suffix}::ask",
    ):
        _navigate(
            prefix,
            "Ask",
            doc=doc.id,
            question=f"Explain {doc.name or doc.id} in this repository.",
        )
    citation_file = next((c.file for c in _doc_citations(doc) if c.file), "")
    if citation_file and actions[2].button(
        "Open file", key=f"{prefix}::doc::{key_suffix}::file",
    ):
        _navigate(prefix, "Files", file_path=citation_file, doc=doc.id)

    # A native expander opens in the browser: no st.rerun() and no full rebuild.
    with st.expander("Details", expanded=expanded):
        if doc.text and str(doc.text).strip() != str(doc.summary or "").strip():
            st.markdown(str(doc.text))
        unit_citations = list(doc.citations or [])
        if unit_citations:
            links = [_citation_markdown(c, repo_url, ref) for c in unit_citations]
            st.markdown("**Citations** · " + ", ".join(links))
        for claim in doc.claims or []:
            supported = bool(getattr(claim, "supported", False))
            kind = str(getattr(claim, "kind", "claim"))
            status = "supported" if supported else "not supported"
            tone = "green" if supported else "amber"
            st.markdown(
                f"<span class='cl-chip {tone}'>{html_lib.escape(kind)} · "
                f"{html_lib.escape(status)}</span>",
                unsafe_allow_html=True,
            )
            st.write(str(getattr(claim, "text", "") or "(empty claim)"))
            reason = str(getattr(claim, "verdict_reason", "") or "")
            if reason:
                st.caption(f"Verifier: {html_lib.escape(reason)}")
            rewrite = str(getattr(claim, "rewritten_text", "") or "")
            if rewrite:
                st.caption(f"Rewrite: {html_lib.escape(rewrite)}")
            claim_cites = [
                _citation_markdown(c, repo_url, ref)
                for c in (getattr(claim, "citations", []) or [])
            ]
            if claim_cites:
                st.markdown("Citations: " + ", ".join(claim_cites))
        tools = [str(item) for item in (getattr(doc, "tool_calls", []) or [])]
        if tools:
            st.caption("Exploration tools: " + ", ".join(html_lib.escape(t) for t in tools))


def _render_docs_view(
    prefix: str,
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    run_dir: Path,
    repo_url: str | None,
    ref: str | None,
) -> None:
    if not docs:
        st.info("No documentation was generated for this run.")
        return

    st.markdown("#### Documentation")
    st.caption("Search every field, then open a unit in Graph, Files, or Ask.")

    kinds = sorted({str(doc.kind or "other") for doc in docs}, key=_kind_priority)
    files = sorted({c.file for doc in docs for c in _doc_citations(doc) if c.file})
    search_index = _doc_search_index(docs)

    # Filters stay visible: hidden controls were the main usability complaint.
    _ui(prefix, "docs_query", "")
    _ui(prefix, "docs_kind", "All")
    _ui(prefix, "docs_file", "All files")
    search_col, kind_col, file_col, clear_col = st.columns(
        [2.3, 1.0, 1.8, 0.65], vertical_alignment="bottom"
    )
    query = search_col.text_input(
        "Search", key=f"{prefix}::docs_query",
        placeholder="Name, summary, claim or file",
    )
    kind = kind_col.selectbox("Kind", ["All"] + kinds, key=f"{prefix}::docs_kind")
    file_choice = file_col.selectbox(
        "File", ["All files"] + files, key=f"{prefix}::docs_file",
        format_func=lambda value: _shorten(value, 46),
    )
    if clear_col.button("Clear", key=f"{prefix}::docs_clear", use_container_width=True):
        _ui_set(prefix, "docs_query", "")
        _ui_set(prefix, "docs_kind", "All")
        _ui_set(prefix, "docs_file", "All files")
        _ui_set(prefix, "docs_page", 0)
        st.rerun()

    filtered = _filter_docs(docs, search_index, query, kind, file_choice)
    st.caption(
        f"{len(filtered)} of {len(docs)} documentation units"
        + (" · every search term must match" if str(query or "").strip() else "")
    )

    signature = (str(query or ""), str(kind or "All"), str(file_choice or "All files"))
    if st.session_state.get(f"{prefix}::docs_signature") != signature:
        st.session_state[f"{prefix}::docs_signature"] = signature
        _ui_set(prefix, "docs_page", 0)

    focus_id = _ui(prefix, "doc_focus", None)
    focused = next((doc for doc in docs if doc.id == focus_id), None)
    if focused is not None:
        with st.container(border=True):
            st.caption("Opened from another view")
            _render_doc_details(
                prefix, focused, nodes, repo_url, ref, "focused", expanded=True
            )
            if st.button(
                "Back to all documentation", key=f"{prefix}::docs_clear_focus"
            ):
                _ui_set(prefix, "doc_focus", None)
                st.rerun()

    if not filtered:
        st.info("No unit matches these filters. Try fewer words or press Clear.")
        return

    pages = max(1, math.ceil(len(filtered) / _DOCS_PER_PAGE))
    page = min(max(0, int(_ui(prefix, "docs_page", 0))), pages - 1)
    _ui_set(prefix, "docs_page", page)
    page_docs = [doc for doc, _ in filtered[page * _DOCS_PER_PAGE : (page + 1) * _DOCS_PER_PAGE]]

    nav = st.columns([1, 2, 1])
    if nav[0].button("← Previous", key=f"{prefix}::docs_prev", disabled=page <= 0):
        _ui_set(prefix, "docs_page", page - 1)
        st.rerun()
    nav[1].caption(
        f"Showing {page * _DOCS_PER_PAGE + 1}–"
        f"{min(len(filtered), (page + 1) * _DOCS_PER_PAGE)} of {len(filtered)} units"
    )
    if nav[2].button("Next →", key=f"{prefix}::docs_next", disabled=page >= pages - 1):
        _ui_set(prefix, "docs_page", page + 1)
        st.rerun()

    for doc in page_docs:
        if focused is not None and doc.id == focused.id:
            continue
        with st.container(border=True):
            _render_doc_details(prefix, doc, nodes, repo_url, ref, str(doc.id))

    index_md = Path(run_dir) / "site" / "docs" / "index.md"
    if index_md.is_file():
        with st.expander("Generated Markdown index"):
            try:
                st.code(index_md.read_text(encoding="utf-8"), language="markdown")
            except (OSError, UnicodeError):
                st.caption("Index could not be read.")


# ---------------------------------------------------------------------------
# Files view
# ---------------------------------------------------------------------------


def _render_file_detail(
    prefix: str,
    path: str,
    row: dict[str, Any],
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    store: Any,
    repo_url: str | None,
    ref: str | None,
) -> None:
    counts = row.get("counts") or Counter()
    file_docs = [doc for doc in docs if doc.id in set(row.get("docs") or [])]
    if not file_docs:
        file_docs = _docs_for_file(docs, path)

    st.markdown(
        f"<div class='cl-breadcrumb'>{_file_breadcrumb(path)}</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        f"<div class='cl-stat'>package <b>{html_lib.escape(str(row.get('package') or '—'))}</b></div>"
        f"<div class='cl-stat'>classes <b>{counts.get('class', 0)}</b></div>"
        f"<div class='cl-stat'>functions <b>{counts.get('function', 0)}</b></div>"
        f"<div class='cl-stat'>modules <b>{counts.get('module', 0)}</b></div>"
        f"<div class='cl-stat'>docs <b>{len(file_docs)}</b></div>",
        unsafe_allow_html=True,
    )

    actions = st.columns(3)
    if actions[0].button("Show in graph", key=f"{prefix}::file::{path}::graph"):
        _navigate(prefix, "Graph", focus={"kind": "file", "path": path})
    if file_docs and actions[1].button(
        "Open documentation", key=f"{prefix}::file::{path}::docs"
    ):
        _navigate(prefix, "Documentation", doc=file_docs[0].id)
    if actions[2].button("Ask about this file", key=f"{prefix}::file::{path}::ask"):
        _navigate(
            prefix,
            "Ask",
            question=f"Explain the role of {path} in this repository.",
        )

    if file_docs:
        st.markdown("<div class='cl-suggest'>Documentation citing this file</div>", unsafe_allow_html=True)
        doc_columns = st.columns(min(3, len(file_docs)))
        for index, doc in enumerate(file_docs[:6]):
            with doc_columns[index % len(doc_columns)]:
                st.markdown(
                    f"{_badge(doc.kind)} <span class='cl-title'>"
                    f"{html_lib.escape(_shorten(doc.name or doc.id, 34))}</span>",
                    unsafe_allow_html=True,
                )
                if st.button(
                    "Open unit", key=f"{prefix}::file::{path}::doc::{doc.id}",
                    use_container_width=True,
                ):
                    _navigate(prefix, "Documentation", doc=doc.id)
    else:
        st.caption("No generated documentation cites this file yet.")

    symbols = list(row.get("symbols") or [])
    if symbols:
        options = ["Whole file"] + [str(node.get("id") or "") for node in symbols]
        state_name = f"files_symbol::{path}"
        if f"{prefix}::{state_name}" not in st.session_state:
            _ui_set(prefix, state_name, "Whole file")
        chosen = st.selectbox(
            "Inspect a symbol", options, key=f"{prefix}::{state_name}",
            format_func=lambda value: value if value == "Whole file" else _symbol_label(
                next((node for node in symbols if str(node.get("id")) == value), {})
            ),
        )
        if chosen != "Whole file":
            node = next((item for item in symbols if str(item.get("id")) == chosen), None)
            if node:
                st.markdown(
                    f"{_badge(node.get('kind'))} <span class='cl-path'>"
                    f"{html_lib.escape(str(node.get('qualname') or node.get('name') or chosen))}"
                    f"</span>",
                    unsafe_allow_html=True,
                )
                signature = str(node.get("signature") or "").strip()
                if signature:
                    st.code(signature, language="python")
                docstring = str(node.get("docstring") or "").strip()
                if docstring:
                    st.markdown(html_lib.escape(docstring))
                start = int(node.get("start_line", 1) or 1)
                end = int(node.get("end_line", start) or start)
                source = ""
                reader = getattr(store, "read_symbol", None)
                if callable(reader):
                    source = str(reader(chosen, max_lines=160) or "")
                if not source:
                    source = _file_text(store, path, start, end)
                if source:
                    with st.expander("Source", expanded=False):
                        st.code(source, language="python")
                callers = getattr(store, "callers", None)
                callees = getattr(store, "callees", None)
                if callable(callers):
                    names = [str(nodes.get(item, {}).get("name") or item) for item in callers(chosen, 6)]
                    if names:
                        st.caption("Called by: " + ", ".join(names))
                if callable(callees):
                    names = [str(nodes.get(item, {}).get("name") or item) for item in callees(chosen, 6)]
                    if names:
                        st.caption("Calls: " + ", ".join(names))
                return

    source = _file_text(store, path)
    if source:
        with st.expander("Source preview", expanded=False):
            st.code(source, language="python")
            if source.count("\n") + 1 >= _MAX_FILE_LINES:
                st.caption(f"Preview truncated at {_MAX_FILE_LINES} lines.")
    else:
        st.info("Source is unavailable for this run, but the graph and docs still work.")


def _render_files_view(
    prefix: str,
    index: dict[str, dict[str, Any]],
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    store: Any,
    repo_url: str | None,
    ref: str | None,
) -> None:
    if not index:
        st.info("No source files were indexed for this run.")
        return

    st.markdown("#### Files")
    st.caption("Choose a folder, then a file. Search narrows the whole tree.")

    _ui(prefix, "files_query", "")
    _ui(prefix, "files_filter", "All files")
    search_col, filter_col, clear_col = st.columns(
        [2.2, 1.5, 0.65], vertical_alignment="bottom"
    )
    query = search_col.text_input(
        "Search files", key=f"{prefix}::files_query",
        placeholder="Path, package or symbol",
    )
    filter_choice = filter_col.pills(
        "Coverage", ["All files", "Documented", "Undocumented"],
        selection_mode="single", key=f"{prefix}::files_filter",
    )
    if clear_col.button("Clear", key=f"{prefix}::files_clear", use_container_width=True):
        _ui_set(prefix, "files_query", "")
        _ui_set(prefix, "files_filter", "All files")
        st.rerun()

    tokens = [token for token in str(query or "").lower().split() if token]
    paths: list[str] = []
    for path, row in index.items():
        if filter_choice == "Documented" and not row.get("docs"):
            continue
        if filter_choice == "Undocumented" and row.get("docs"):
            continue
        haystack = " ".join(
            [path, str(row.get("package") or "")]
            + [str(node.get("name") or "") for node in (row.get("symbols") or [])]
            + list(row.get("docs") or [])
        ).lower()
        if tokens and not all(token in haystack for token in tokens):
            continue
        paths.append(path)

    st.caption(
        f"{len(paths)} of {len(index)} files"
        + (" · every search term must match" if tokens else "")
    )
    if not paths:
        st.info("No file matches. Try fewer words or press Clear.")
        return

    # Two clear levels (folder → file) replace the flat, confusing radio list.
    folders = _group_files_by_folder(paths)
    folder_names = list(folders)
    selected_key = f"{prefix}::files_path"
    selected = str(st.session_state.get(selected_key) or "")
    if selected not in paths:
        selected = paths[0]
        st.session_state[selected_key] = selected
    current_folder = selected.rsplit("/", 1)[0] if "/" in selected else "(root)"
    if current_folder not in folders:
        current_folder = folder_names[0]
        selected = folders[current_folder][0]
        st.session_state[selected_key] = selected

    left, right = st.columns([1.05, 2.45])
    with left:
        chosen_folder = st.selectbox(
            "Folder", folder_names, index=folder_names.index(current_folder),
            format_func=lambda name: (
                "Project root" if name == "(root)"
                else f"{name}  ·  {len(folders[name])} files"
            ),
        )
        if chosen_folder != current_folder:
            selected = folders[chosen_folder][0]
            st.session_state[selected_key] = selected
            current_folder = chosen_folder
        st.caption(f"{len(folders[current_folder])} files here")
        selected = st.radio(
            "File", folders[current_folder], key=selected_key,
            format_func=lambda value: (
                f"{value.rsplit('/', 1)[-1]}  ·  "
                f"{len(index[value].get('symbols') or [])} symbols"
            ),
            label_visibility="collapsed",
        )

    with right:
        row = index.get(str(selected))
        if row is None:
            st.info("Choose a file on the left.")
        else:
            with st.container(border=True):
                _render_file_detail(prefix, str(selected), row, docs, nodes, store, repo_url, ref)


# ---------------------------------------------------------------------------
# Graph view
# ---------------------------------------------------------------------------


def _graph_overview(nodes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize top packages so the graph view explains the architecture first."""
    packages: dict[str, dict[str, Any]] = {}
    for node in nodes.values():
        kind = str(node.get("kind") or "")
        if kind not in {"file", "module", "class", "function"}:
            continue
        path = str(node.get("file") or "").replace("\\", "/")
        pkg = _package_for_file(path) if path else "(unknown)"
        row = packages.setdefault(pkg, {"name": pkg, "files": set(), "classes": 0, "functions": 0, "modules": 0})
        if path:
            row["files"].add(path)
        if kind == "class":
            row["classes"] += 1
        elif kind == "function":
            row["functions"] += 1
        elif kind == "module":
            row["modules"] += 1
    rows = []
    for row in packages.values():
        files = len(row.pop("files"))
        symbols = row["classes"] + row["functions"] + row["modules"]
        rows.append({**row, "files": files, "symbols": symbols})
    rows.sort(key=lambda item: (-item["symbols"], -item["files"], item["name"]))
    return rows


def _render_graph_view(
    prefix: str,
    run_dir: Path,
    paths: dict[str, Any],
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    allow_inline: bool,
    repo_url: str | None,
    ref: str | None,
) -> None:
    st.markdown("#### Architecture graph")
    st.caption(
        "Start at packages, expand into files and symbols, then turn on Relations to see calls/imports."
    )

    overview = _graph_overview(nodes)
    if overview:
        top = overview[:6]
        cols = st.columns(min(3, len(top)))
        for i, row in enumerate(top):
            with cols[i % len(cols)]:
                st.markdown(
                    "<div style='background:#171a23;border:1px solid #2a2f3a;border-radius:10px;"
                    "padding:0.65rem 0.8rem;margin-bottom:0.5rem;'>"
                    f"<div style='font-weight:600;color:#e6e8ee;font-size:0.9rem;'>"
                    f"{html_lib.escape(str(row['name']))}</div>"
                    f"<div class='cl-muted'>{row['files']} files · {row['symbols']} symbols"
                    f" · {row['classes']} classes · {row['functions']} functions</div>"
                    "</div>",
                    unsafe_allow_html=True,
                )

    focus = _ui(prefix, "graph_focus", None)
    if focus:
        with st.container(border=True):
            st.markdown(
                f"<span class='cl-chip'>Focused</span> <span class='cl-muted'>{html_lib.escape(_focus_label(focus, nodes))}</span>",
                unsafe_allow_html=True,
            )
            actions = st.columns([1, 1, 1, 2])
            doc = _focus_doc(focus, docs, nodes)
            file_name = _focus_file(focus, nodes)
            if doc and actions[0].button("Open doc", key=f"{prefix}::graph::docs"):
                _navigate(prefix, "Documentation", doc=doc.id)
            if file_name and actions[1].button("Open file", key=f"{prefix}::graph::file"):
                _navigate(prefix, "Files", file_path=file_name)
            if actions[2].button("Clear focus", key=f"{prefix}::graph::clear"):
                _ui_set(prefix, "graph_focus", None)
                st.rerun()
            if file_name:
                cited = _docs_for_file(docs, file_name)
                if cited:
                    with st.expander("Documentation citing this file", expanded=False):
                        for item in cited[:8]:
                            st.markdown(
                                f"{_badge(item.kind)} {html_lib.escape(str(item.name or item.id))}"
                            )
                            if st.button(
                                "Open unit", key=f"{prefix}::graph::doc::{item.id}",
                            ):
                                _navigate(prefix, "Documentation", doc=item.id)

    with st.container(border=True):
        _render_graph_inline(
            run_dir, paths, f"{prefix}::graph",
            allow_inline=allow_inline, focus=focus,
        )


# ---------------------------------------------------------------------------
# Results workspace
# ---------------------------------------------------------------------------


def _render_run_header(
    prefix: str,
    run_dir: Path,
    metrics: dict[str, Any],
    docs: list[DocUnit],
    nodes: dict[str, dict[str, Any]],
    source: dict[str, Any],
) -> None:
    repo = str(metrics.get("repo") or source.get("repo") or run_dir.name)
    url = str(source.get("url") or "")
    ref = str(source.get("ref") or "")

    with st.container(border=True):
        head, download = st.columns([3.6, 1.1], vertical_alignment="center")
        with head:
            st.markdown(
                f"<div style='font-size:1.1rem;font-weight:650;color:#e6e8ee;margin-bottom:0.15rem;'>"
                f"{html_lib.escape(repo)}</div>",
                unsafe_allow_html=True,
            )
            origin = (
                f"<a href='{html_lib.escape(url)}' target='_blank'>{html_lib.escape(url)}</a>"
                if url.startswith("http")
                else html_lib.escape(str(metrics.get("repo_path") or url or "Local repository"))
            )
            ref_text = f" · <span class='cl-muted'>ref {html_lib.escape(ref)}</span>" if ref else ""
            st.markdown(
                f"<div class='cl-muted'>{origin}{ref_text}</div>",
                unsafe_allow_html=True,
            )
            st.markdown(
                f"<span class='cl-stat'><b>{len(docs)}</b> docs</span>"
                f"<span class='cl-stat'><b>{len(nodes)}</b> graph nodes</span>"
                f"<span class='cl-stat'><b>{metrics.get('graph_edges', '—')}</b> edges</span>",
                unsafe_allow_html=True,
            )
        with download:
            zip_data, skipped = _zip_run_cached(run_dir)
            st.download_button(
                "Download ZIP",
                data=zip_data,
                file_name=f"{run_dir.name}_results.zip",
                key=f"{prefix}::zip::{run_dir.resolve()}",
                use_container_width=True,
            )
            if skipped:
                st.caption(f"{skipped} files skipped.")


def _render_results_workspace(
    run_dir: Path,
    config: Config,
    keys_ready: bool,
    *,
    result: dict[str, Any] | None = None,
    key_prefix: str = "results",
    allow_inline_graph: bool = False,
) -> None:
    run_dir = Path(run_dir).resolve()
    prefix = f"{key_prefix}::{run_dir}"
    metrics = _load_metrics(run_dir) or (result or {})
    paths = (result or {}).get("paths") or {}
    source = metrics.get("source") or (result or {}).get("source") or {}
    source = source if isinstance(source, dict) else {}
    repo_url = source.get("url")
    ref = source.get("ref")

    docs = _load_docs(run_dir)
    if not docs and paths.get("docs"):
        docs = _docs_from_file(Path(paths["docs"]))
    store = _load_store(run_dir, metrics)
    nodes = _nodes_by_id(store)
    index = _file_index(store, docs)

    _apply_pending(prefix)

    # Seed a pipeline answer once so the chat opens with something concrete.
    seed_answer = (result or {}).get("answer") or {}
    if seed_answer and not st.session_state.get(f"{prefix}::seeded_run_answer"):
        chat = _ui(prefix, "chat", list)
        question = str(seed_answer.get("question") or "").strip()
        text = str(seed_answer.get("answer") or "").strip()
        if question and text:
            chat.append({"role": "user", "content": question})
            chat.append(
                {
                    "role": "assistant",
                    "content": text,
                    "citations": list(seed_answer.get("citations") or []),
                }
            )
        st.session_state[f"{prefix}::seeded_run_answer"] = True

    _render_run_header(prefix, run_dir, metrics, docs, nodes, source)

    _ui(prefix, "view", "Ask")
    view = st.segmented_control(
        "View", _VIEWS, selection_mode="single", key=f"{prefix}::view",
        label_visibility="collapsed",
    )

    if view == "Documentation":
        _render_docs_view(prefix, docs, nodes, run_dir, repo_url, ref)
    elif view == "Graph":
        _render_graph_view(
            prefix, run_dir, paths, docs, nodes, allow_inline_graph, repo_url, ref
        )
    elif view == "Files":
        _render_files_view(prefix, index, docs, nodes, store, repo_url, ref)
    else:
        _render_ask_view(prefix, docs, store, metrics, config, keys_ready, nodes)


# ---------------------------------------------------------------------------
# Sidebar, runs and main page
# ---------------------------------------------------------------------------


def _sidebar_config() -> tuple[Config, bool]:
    """Read LLM settings from the sidebar and apply them to this session."""

    st.sidebar.header("Settings")
    st.sidebar.caption("Only needed if your API keys are not in `.env`.")
    base = Config.from_env()  # loads .env into os.environ via setdefault
    default_chain = _chain_from_config(base) or _DEFAULT_CHAIN

    with st.sidebar.expander("API keys", expanded=False):
        st.text_input(
            "GEMINI_API_KEY",
            type="password",
            placeholder="Use value from .env",
            key="key::GEMINI_API_KEY",
        )
        st.text_input(
            "GROQ_API_KEY",
            type="password",
            placeholder="Use value from .env",
            key="key::GROQ_API_KEY",
        )
        st.caption("Keys stay in this browser session only. `.env` is never changed.")

    with st.sidebar.expander("Model (advanced)", expanded=False):
        chain = st.text_input(
            "Provider chain",
            value=default_chain,
            help="Format: provider/model,provider/model. Mock is disabled.",
            key="workspace::llm_chain",
        )
    chain = str(st.session_state.get("workspace::llm_chain") or default_chain)

    if "mock/" in chain.lower():
        raise ValueError("Mock providers are disabled. Use a real Gemini or Groq model.")

    os.environ["CODELENS_LLM"] = chain
    config = Config.from_env()
    keys_ready = _provider_ready(config)
    if keys_ready:
        st.sidebar.caption("✅ Provider key ready")
    else:
        st.sidebar.caption("⚠️ Add a Gemini or Groq API key to run analysis.")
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


def _render_previous_runs_picker(config: Config, keys_ready: bool) -> None:
    """Pick and open an earlier run."""

    root = st.text_input(
        "Run folder or folder containing runs",
        value="workspace",
        key="workspace::browse_root",
    )
    runs = _run_dirs(Path(root).expanduser())
    if not runs:
        st.info("No run found. Point to a folder with `metrics.json`, `graph.json`, or `docs.json`.")
        return
    selected = st.selectbox("Available runs", [str(path) for path in runs], key="workspace::browse_select")
    if st.button("Open run", key="workspace::browse_open"):
        st.session_state["selected_run_dir"] = str(Path(selected).resolve())
        st.rerun()

    active = str(st.session_state.get("selected_run_dir") or "")
    if not active or not Path(active).is_dir():
        return
    last = st.session_state.get("last_result") or {}
    last_dir = str(Path(str(last.get("out") or "")).resolve()) if last.get("out") else ""
    if active == last_dir:
        st.caption("This run is already shown above.")
        return
    trusted = set(st.session_state.get("trusted_graph_files", set()))
    graph_file = _graph_file(Path(active))
    allow = graph_file is not None and str(graph_file.resolve()) in trusted
    _render_results_workspace(
        Path(active), config, keys_ready, key_prefix="browse",
        allow_inline_graph=allow,
    )


def _render_workspace(config: Config, keys_ready: bool) -> None:
    """One guided page: run an analysis, then explore the results."""

    last = st.session_state.get("last_result")
    last_dir = Path(str((last or {}).get("out") or ""))
    has_result = bool(last and last_dir.is_dir())

    def _analysis_form() -> None:
        source_mode = st.radio(
            "Source",
            ["Local folder", "GitHub repository"],
            horizontal=True,
            key="workspace::source_mode",
            label_visibility="collapsed",
        )
        from_github = source_mode == "GitHub repository"

        if from_github:
            source_value = st.text_input(
                "GitHub repository URL",
                placeholder="https://github.com/owner/repo",
                key="workspace::github",
            )
        else:
            source_value = st.text_input(
                "Local repository folder",
                value=os.environ.get("CODELENS_REPO_PATH", "data/repos/itsdangerous"),
                key="workspace::repo",
            )

        question = st.text_input(
            "Question to answer (optional)",
            placeholder="e.g. What does Signer.unsign do?",
            key="workspace::question",
        )

        with st.expander("Options", expanded=False):
            preset = st.radio(
                "Analysis depth",
                [
                    "Fast (recommended)",
                    "Instant (graph + Q&A only)",
                    "Quick",
                    "Thorough (slower)",
                ],
                key="workspace::depth",
            )
            out_path = st.text_input(
                "Save results to",
                value="workspace",
                key="workspace::out",
            )
            branch = ""
            reclone = False
            if from_github:
                branch = st.text_input(
                    "Branch (optional)",
                    placeholder="main",
                    key="workspace::branch",
                ).strip()
                reclone = st.checkbox("Refresh local clone", value=False, key="workspace::reclone")
            rpm = st.slider(
                "Requests per minute",
                min_value=1,
                max_value=30,
                value=int(getattr(config, "rpm", 5)),
                help="Lower this if you hit free-tier rate limits.",
            )

            with st.expander("Advanced", expanded=False):
                col1, col2, col3 = st.columns(3)
                use_graph = col1.checkbox("Use graph", value=True, key="workspace::graph")
                use_exploration = col2.checkbox("Exploration", value=True, key="workspace::explore")
                use_verifier = col3.checkbox("Verifier", value=True, key="workspace::verify")
                batch_verify = st.checkbox(
                    "Batch verification (fewer calls)",
                    value=True,
                    key="workspace::batch_verify",
                )
        # Defaults when options expander was never opened / values missing.
        preset = str(st.session_state.get("workspace::depth") or "Fast (recommended)")
        out_path = str(st.session_state.get("workspace::out") or "workspace")
        branch = str(st.session_state.get("workspace::branch") or "").strip() or None
        reclone = bool(st.session_state.get("workspace::reclone", False))
        rpm = int(st.session_state.get("workspace::rpm", getattr(config, "rpm", 5)) or getattr(config, "rpm", 5))
        use_graph = bool(st.session_state.get("workspace::graph", True))
        use_exploration = bool(st.session_state.get("workspace::explore", True))
        use_verifier = bool(st.session_state.get("workspace::verify", True))
        batch_verify = bool(st.session_state.get("workspace::batch_verify", True))

        if not keys_ready:
            st.warning("Add a Gemini or Groq API key in Settings to run an analysis.")

        run_clicked = st.button("Run analysis", type="primary", key="workspace::run", use_container_width=False)
        return {
            "run_clicked": run_clicked,
            "from_github": from_github,
            "source_value": str(source_value or "").strip(),
            "question": str(question or "").strip(),
            "out_path": out_path,
            "preset": preset,
            "branch": branch,
            "reclone": reclone,
            "rpm": rpm,
            "use_graph": use_graph,
            "use_exploration": use_exploration,
            "use_verifier": use_verifier,
            "batch_verify": batch_verify,
        }

    # --- Show results first when available (less overwhelming) ---
    if has_result:
        st.markdown("#### Results")
        trusted = set(st.session_state.get("trusted_graph_files", set()))
        graph_file = _graph_file(last_dir, (last or {}).get("paths") or {})
        allow = graph_file is not None and str(graph_file.resolve()) in trusted
        _render_results_workspace(
            last_dir, config, keys_ready, result=last, key_prefix="last",
            allow_inline_graph=allow,
        )

        with st.expander("New analysis", expanded=False):
            form = _analysis_form()
        with st.expander("Open another run", expanded=False):
            _render_previous_runs_picker(config, keys_ready)
    else:
        with st.container(border=True):
            st.markdown("#### Analyze a repository")
            st.caption("Choose a local folder or a public GitHub repo, then run.")
            form = _analysis_form()

        with st.expander("Open an existing run", expanded=False):
            _render_previous_runs_picker(config, keys_ready)

    form = locals().get("form")
    if not form or not form.get("run_clicked"):
        return
    if not keys_ready:
        return
    if not form["source_value"]:
        st.error("Enter a local folder or a GitHub URL first.")
        return

    from codelens.workspace import github_ref, prepare_source, run_workspace

    preset = form["preset"]
    fast_full = preset.startswith("Fast")
    instant = preset.startswith("Instant")
    quick = preset.startswith("Quick")

    progress_bar = st.progress(0.0, text="Preparing...")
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
        with st.spinner("Running analysis..."):
            with _temporary_keys():
                repo = prepare_source(
                    form["source_value"],
                    config,
                    from_github=form["from_github"],
                    branch=form["branch"],
                    reclone=form["reclone"],
                    progress=source_progress,
                )
                run_config = config.instant() if instant else config.quick() if quick else config
                if fast_full:
                    run_config = replace(run_config, max_claims_per_doc=2)
                if form["rpm"] != run_config.rpm:
                    run_config = replace(run_config, rpm=form["rpm"])
                result = run_workspace(
                    repo,
                    Path(form["out_path"]).expanduser(),
                    run_config,
                    use_graph=form["use_graph"],
                    use_exploration=form["use_exploration"] and not instant,
                    use_verifier=form["use_verifier"] and not instant,
                    config_name=(
                        "instant" if instant else "quick" if quick
                        else "fast" if fast_full else "full"
                    ),
                    question=form["question"] or None,
                    source_url=form["source_value"] if form["from_github"] else None,
                    source_ref=github_ref(repo, form["branch"]) if form["from_github"] else None,
                    progress=ui_progress,
                    verify_batch_size=(
                        10 if fast_full and form["batch_verify"]
                        else 4 if form["batch_verify"] else 1
                    ),
                    fast=fast_full,
                )
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        from codelens.security import redact

        status.caption("Stopped.")
        st.error(redact(str(exc)))
        st.caption("If this was a quota/rate-limit error, wait a moment or lower Requests per minute in Options.")
        return

    progress_bar.progress(1.0, text="Done")
    _remember_result(result)
    st.session_state["selected_run_dir"] = str(Path(result["out"]).resolve())
    st.session_state["flash"] = "Analysis ready. Start with a question, or open Docs/Graph/Files."
    st.rerun()


def main() -> None:
    """Run the Streamlit application (or print guidance if unavailable)."""

    if st is None:
        print("Streamlit is not installed. Install it with: pip install -r requirements.txt")
        return

    st.set_page_config(
        page_title="CodeLens",
        page_icon="🧭",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    st.markdown(_CSS, unsafe_allow_html=True)
    st.markdown(
        "<div style='margin-bottom:0.25rem'>"
        "<span style='color:#a0a8b8;font-size:0.82rem;letter-spacing:.04em;text-transform:uppercase;'>CodeLens</span>"
        "<h1 style='margin:0.15rem 0 0.2rem 0;font-size:1.9rem;line-height:1.2;'>Understand a codebase, fast.</h1>"
        "<p style='margin:0;color:#a0a8b8;font-size:0.95rem;max-width:52rem;'>"
        "Run an analysis, then ask questions and jump between answers, docs, graph, and source.</p></div>",
        unsafe_allow_html=True,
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
