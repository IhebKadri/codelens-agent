"""Render documentation units into a compact, navigable MkDocs site.

Each :class:`~codelens.models.DocUnit` becomes one Markdown page with its
claims, citation links and (when available) the source lines behind those
citations.  Source text is obtained lazily from the graph store so this module
does not depend on the concrete graph implementation.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from codelens.models import Citation, DocUnit

_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}
_GITHUB_BLOB = "https://github.com/local/blob/main"
_MAX_SNIPPET_LINES = 12
_MAX_SNIPPETS = 8


def _safe_part(value: Any, fallback: str = "item") -> str:
    """Return a portable file-name component derived from ``value``."""
    text = _SAFE_RE.sub("_", str(value or "").strip()).strip("._")
    if not text or text.lower() in _RESERVED_NAMES:
        text = fallback
    return text[:100].rstrip("._") or fallback


def _page_target(doc: DocUnit, used: set[tuple[str, str]]) -> str:
    """Pick a unique ``<kind>/<id>.md`` path inside the docs directory."""
    base = (_safe_part(getattr(doc, "kind", ""), "other"),
            _safe_part(getattr(doc, "id", ""), "doc"))
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = (base[0], f"{base[1]}-{suffix}")
        suffix += 1
    used.add(candidate)
    return f"{candidate[0]}/{candidate[1]}.md"


def _citation_link(citation: Citation) -> str:
    """Markdown link for a citation, using a stable blob URL."""
    file_name = str(citation.file or "unknown")
    start = max(int(citation.start_line or 1), 1)
    end = max(int(citation.end_line or start), start)
    label = f"{file_name}:{start}-{end}" if end > start else f"{file_name}:{start}"
    url = f"{_GITHUB_BLOB}/{quote(file_name, safe='/')}#L{start}"
    if end > start:
        url += f"-L{end}"
    return f"[{label}]({url})"


def _cell(text: Any) -> str:
    """Escape a value so it can live in one Markdown table cell."""
    return re.sub(r"\s+", " ", str(text or "")).replace("\\", "\\\\").replace("|", "\\|").strip()


def _as_citation(value: Any) -> Citation | None:
    if isinstance(value, Citation):
        return value
    if isinstance(value, dict):
        try:
            return Citation.from_dict(value)
        except (TypeError, ValueError):
            return None
    return None


def _citations_of(doc: DocUnit) -> list[Citation]:
    """All unique citations attached to a doc, doc-level ones first."""
    raw: list[Any] = list(getattr(doc, "citations", None) or [])
    for claim in getattr(doc, "claims", None) or []:
        raw.extend(getattr(claim, "citations", None) or [])
    result: list[Citation] = []
    seen: set[tuple[str, int, int, str]] = set()
    for item in raw:
        citation = _as_citation(item)
        if citation is None:
            continue
        key = (citation.file, citation.start_line, citation.end_line, citation.symbol)
        if key not in seen:
            seen.add(key)
            result.append(citation)
    return result


def _split_lines(text: Any) -> list[str]:
    if not isinstance(text, str):
        text = str(text or "")
    return [line.rstrip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def _snippet(citation: Citation, store: Any) -> list[str]:
    """Read a few source lines for ``citation``, symbol first, file second."""
    symbol = str(citation.symbol or "").strip()
    if symbol:
        reader = getattr(store, "read_symbol", None)
        if callable(reader):
            try:
                lines = _split_lines(reader(symbol, max_lines=_MAX_SNIPPET_LINES))
                if lines:
                    return lines[:_MAX_SNIPPET_LINES]
            except Exception:
                pass

    root = getattr(store, "repo_path", None)
    if root is None or not citation.file:
        return []
    try:
        source = (Path(root) / str(citation.file)).read_text(
            encoding="utf-8", errors="replace"
        ).splitlines()
    except (OSError, ValueError, TypeError):
        return []
    start = max(int(citation.start_line or 1) - 1, 0)
    end = max(int(citation.end_line or start + 1), start + 1)
    return [line.rstrip() for line in source[start:end][:_MAX_SNIPPET_LINES]]


def _claim_status(claim: Any) -> str:
    return "verified" if getattr(claim, "supported", None) is True else "unverified"


def _render_page(doc: DocUnit, citations: list[Citation], store: Any) -> str:
    name = str(getattr(doc, "name", "") or getattr(doc, "id", "untitled"))
    summary = str(getattr(doc, "summary", "") or "").strip() or "No summary available."
    lines = [f"# {name}", "", "## Summary", "", summary, "", "## Claims", ""]

    claims = list(getattr(doc, "claims", None) or [])
    if claims:
        lines.extend(["| Claim | Kind | Source | Status |",
                      "| --- | --- | --- | --- |"])
        for claim in claims:
            text = str(getattr(claim, "final_text", "") or getattr(claim, "text", "") or "")
            kind = _cell(getattr(claim, "kind", "purpose"))
            links = "<br>".join(_citation_link(c) for c in _citations_of(claim)) or "-"
            lines.append(
                f"| {_cell(text)} | {kind} | {links} | {_claim_status(claim)} |"
            )
    else:
        lines.append("_No claims recorded._")

    snippets: list[str] = []
    for citation in citations[:_MAX_SNIPPETS]:
        source = _snippet(citation, store)
        if not source:
            continue
        snippets.append(
            f"### {_citation_link(citation)}\n\n"
            f"```python\n" + "\n".join(source) + "\n```"
        )
    if snippets:
        lines.extend(["", "## Source snippets", "", "\n\n".join(snippets)])

    lines.extend([
        "",
        "---",
        "",
        f"Kind: `{getattr(doc, 'kind', '')}`  ",
        f"ID: `{getattr(doc, 'id', '')}`  ",
        f"[Back to index](../index.md) · [Search index](../search_index.md)",
        "",
    ])
    return "\n".join(lines)


def _yaml(value: str) -> str:
    """JSON strings are valid YAML scalars; quoting avoids ambiguous keys."""
    return json.dumps(value, ensure_ascii=False)


def _write_config(out_dir: Path, grouped: dict[str, list[tuple[str, str]]]) -> Path:
    lines = [
        "site_name: CodeLens documentation",
        "docs_dir: docs",
        "nav:",
        f"  - {_yaml('Home')}: {_yaml('index.md')}",
        f"  - {_yaml('Search index')}: {_yaml('search_index.md')}",
    ]
    for kind, pages in grouped.items():
        lines.append(f"  - {_yaml(kind)}:")
        for title, path in pages:
            lines.append(f"      - {_yaml(title)}: {_yaml(path)}")
    config = out_dir / "mkdocs.yml"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config


def render_site(docs: Iterable[DocUnit], store: Any, out_dir: Path) -> Path:
    """Write Markdown pages, an index and ``mkdocs.yml`` below ``out_dir``.

    Returns the path to the generated ``mkdocs.yml`` file.  The store is only
    queried for source text and is never imported or modified.
    """
    out_dir = Path(out_dir)
    docs_dir = out_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    units = [
        DocUnit.from_dict(doc) if isinstance(doc, dict) else doc
        for doc in docs
    ]
    used: set[tuple[str, str]] = set()
    pages: list[tuple[DocUnit, str, str]] = []
    grouped: dict[str, list[tuple[str, str]]] = OrderedDict()

    for doc in units:
        path = _page_target(doc, used)
        kind = str(getattr(doc, "kind", "") or "other")
        title = str(getattr(doc, "name", "") or getattr(doc, "id", "untitled"))
        (docs_dir / path).parent.mkdir(parents=True, exist_ok=True)
        citations = _citations_of(doc)
        (docs_dir / path).write_text(
            _render_page(doc, citations, store), encoding="utf-8"
        )
        pages.append((doc, kind, path))
        grouped.setdefault(kind, []).append((title, path))

    index = [
        "# CodeLens documentation",
        "",
        "Generated from graph-grounded documentation units.",
        "",
        f"- {len(pages)} documented node(s) across {len(grouped)} kind(s).",
        "- [Search index](search_index.md)",
        "",
        "## By kind",
        "",
    ]
    for kind, entries in grouped.items():
        index.append(f"- **{kind}** ({len(entries)}):")
        for title, path in entries:
            index.append(f"  - [{_cell(title)}]({path})")
    (docs_dir / "index.md").write_text("\n".join(index) + "\n", encoding="utf-8")

    search_lines = ["# Search index", ""]
    for doc, kind, path in pages:
        summary = re.sub(r"\s+", " ", str(getattr(doc, "summary", "") or "")).strip()
        if not summary:
            summary = re.sub(r"\s+", " ", str(getattr(doc, "text", "") or "")).strip()
        name = str(getattr(doc, "name", "") or getattr(doc, "id", "untitled"))
        search_lines.append(f"- [{_cell(name)} ({kind})]({path}): {_cell(summary) or 'No summary.'}")
    (docs_dir / "search_index.md").write_text(
        "\n".join(search_lines) + "\n", encoding="utf-8"
    )

    return _write_config(out_dir, grouped)
