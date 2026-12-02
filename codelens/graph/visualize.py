"""Render the code graph as a structured, readable hierarchy.

A force-directed layout turns a real repository into a hairball. This renderer
uses the deterministic ``CONTAINS`` edges the builder already produces:

    file -> module -> class -> method

Functions and classes keep their source line ranges and signature. Calls,
imports and inheritance are shown as compact labelled links on the symbol they
belong to, instead of crossing edges. The output is a single self-contained
HTML file with no CDN or physics engine.
"""

from __future__ import annotations

import html
from collections import defaultdict
from pathlib import Path
from typing import Any

MAX_NODES = 400
MAX_LINKS = 6

_KIND_LABEL = {
    "file": "file",
    "module": "module",
    "class": "class",
    "function": "function",
}
_KIND_ORDER = {"file": 0, "module": 1, "class": 2, "function": 3}


def _kind_of(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().lower()


def _edge_kind(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().upper()


def _short(name: str, limit: int = 58) -> str:
    name = str(name or "")
    return name if len(name) <= limit else name[: limit - 3] + "..."


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _short_id(node_id: str) -> str:
    return str(node_id).split(":", 1)[-1] if ":" in str(node_id) else str(node_id)


def _organise(graph: Any) -> dict[str, Any]:
    nodes = {str(node_id): dict(attrs or {}) for node_id, attrs in graph.nodes(data=True)}
    children: dict[str, list[str]] = defaultdict(list)
    parents: dict[str, str] = {}
    outgoing: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    incoming_calls: dict[str, list[str]] = defaultdict(list)

    for source, target, attrs in graph.edges(data=True):
        source, target = str(source), str(target)
        kind = _edge_kind(attrs or {})
        if kind == "CONTAINS":
            children[source].append(target)
            parents[target] = source
            continue
        if source in nodes and target in nodes:
            outgoing[source][kind].append(target)
            if kind == "CALLS":
                incoming_calls[target].append(source)

    def sort_key(node_id: str) -> tuple[Any, ...]:
        attrs = nodes.get(node_id, {})
        return (
            int(attrs.get("start_line", 0) or 0),
            str(attrs.get("name", "")),
            node_id,
        )

    for ids in children.values():
        ids.sort(key=sort_key)

    roots = [
        node_id for node_id, attrs in nodes.items()
        if _kind_of(attrs) == "file" and node_id not in parents
    ]
    roots.sort(key=sort_key)

    counts = defaultdict(int)
    for attrs in nodes.values():
        counts[_kind_of(attrs)] += 1
    return {
        "nodes": nodes,
        "children": children,
        "outgoing": outgoing,
        "incoming_calls": incoming_calls,
        "roots": roots,
        "counts": dict(counts),
    }


def _links(ids: list[str], nodes: dict[str, dict[str, Any]], limit: int = MAX_LINKS) -> str:
    seen: set[str] = set()
    items: list[str] = []
    for node_id in ids:
        attrs = nodes.get(node_id, {})
        name = str(attrs.get("qualname") or attrs.get("name") or _short_id(node_id))
        if name in seen:
            continue
        seen.add(name)
        items.append(f"<span class='link'>{_esc(_short(name))}</span>")
        if len(items) >= limit:
            break
    if len(ids) > len(items):
        items.append(f"<span class='more'>+{len(ids) - len(items)}</span>")
    return " ".join(items)


def _symbol(
    node_id: str,
    data: dict[str, Any],
    *,
    symbol_count: list[int],
) -> str:
    symbol_count[0] += 1
    nodes = data["nodes"]
    attrs = nodes.get(node_id, {})
    kind = _kind_of(attrs)
    name = str(attrs.get("name") or attrs.get("qualname") or _short_id(node_id))
    signature = str(attrs.get("signature") or "").strip()
    lines = f"{attrs.get('start_line', '?')}-{attrs.get('end_line', '?')}"
    file_name = str(attrs.get("file") or "")

    parts = [f"<div class='symbol {_esc(kind)}' data-kind='{_esc(kind)}'>"]
    parts.append(
        f"<div class='title'><span class='badge {_esc(kind)}'>{_esc(_KIND_LABEL.get(kind, kind))}</span>"
        f"<span class='name'>{_esc(_short(name))}</span>"
        f"<span class='loc'>{_esc(_short(file_name, 34))}:{_esc(lines)}</span></div>"
    )
    if signature and signature != name:
        parts.append(f"<code class='sig'>{_esc(_short(signature, 110))}</code>")
    docstring = str(attrs.get("docstring") or "").strip().splitlines()
    if docstring:
        parts.append(f"<p class='doc'>{_esc(_short(docstring[0], 120))}</p>")

    out = data["outgoing"].get(node_id, {})
    if kind == "module" and out.get("IMPORTS"):
        parts.append(f"<div class='rel'>imports {_links(out['IMPORTS'], nodes)}</div>")
    if kind == "class" and out.get("INHERITS"):
        parts.append(f"<div class='rel'>extends {_links(out['INHERITS'], nodes)}</div>")
    if kind == "function":
        if out.get("CALLS"):
            parts.append(f"<div class='rel'>calls {_links(out['CALLS'], nodes)}</div>")
        callers = data["incoming_calls"].get(node_id, [])
        if callers:
            parts.append(f"<div class='rel'>called by {_links(callers, nodes, 4)}</div>")

    kids = [
        child for child in data["children"].get(node_id, [])
        if _kind_of(nodes.get(child, {})) in ("class", "function")
    ]
    if kids:
        parts.append("<div class='nested'>")
        for child in kids:
            if symbol_count[0] < MAX_NODES:
                parts.append(_symbol(child, data, symbol_count=symbol_count))
        if symbol_count[0] >= MAX_NODES:
            parts.append("<p class='truncated'>Hierarchy truncated — download the graph for the full data.</p>")
        parts.append("</div>")
    parts.append("</div>")
    return "".join(parts)


def _css() -> str:
    return """
:root{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--bg:#f8fafc;--card:#fff;
--function:#2563eb;--class:#16a34a;--module:#d97706;--file:#64748b;--calls:#1d4ed8;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{padding:18px 22px;background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:2}
h1{margin:0 0 6px;font-size:20px}
p.lead{margin:0 0 12px;color:var(--muted)}
.controls{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
input{padding:7px 10px;border:1px solid var(--line);border-radius:7px;min-width:260px;font:inherit}
.legend span{display:inline-block;margin-right:12px;color:var(--muted);font-size:12px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px}
main{padding:18px 22px 40px}
.stats{display:flex;gap:18px;flex-wrap:wrap;margin-bottom:16px;color:var(--muted)}
.stats b{color:var(--ink);font-size:17px}
.files{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:14px;align-items:start}
details.file{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
summary{padding:10px 12px;cursor:pointer;font-weight:600;background:#f1f5f9;border-bottom:1px solid var(--line)}
summary small{color:var(--muted);font-weight:400;margin-left:8px}
.file-body{padding:10px 12px}
.module{border-left:3px solid var(--module);padding-left:10px;margin:6px 0 14px}
.symbol{border-left:2px solid var(--line);padding:6px 0 6px 10px;margin:5px 0}
.symbol.class{border-left-color:var(--class)}
.symbol.function{border-left-color:var(--function)}
.nested{margin-left:14px;border-left:1px dashed var(--line);padding-left:8px}
.title{display:flex;gap:7px;align-items:baseline;flex-wrap:wrap}
.badge{font-size:10px;text-transform:uppercase;letter-spacing:.04em;color:#fff;border-radius:4px;padding:1px 5px;background:var(--muted)}
.badge.function{background:var(--function)}.badge.class{background:var(--class)}
.badge.module{background:var(--module)}.badge.file{background:var(--file)}
.name{font-weight:600;word-break:break-word}
.loc{color:var(--muted);font-size:11px;margin-left:auto}
.sig{display:block;white-space:pre-wrap;word-break:break-word;color:#334155;background:#f8fafc;border-radius:5px;padding:3px 6px;margin-top:3px;font-size:12px}
.doc{margin:4px 0;color:var(--muted);font-size:12px}
.rel{margin-top:3px;font-size:11px;color:#475569}
.link{display:inline-block;background:#eff6ff;border:1px solid #bfdbfe;color:var(--calls);border-radius:9px;padding:0 6px;margin:1px 3px 1px 0}
.more{color:var(--muted)}
.truncated{color:#b45309;font-size:12px}
.hidden{display:none!important}
@media(max-width:700px){.files{grid-template-columns:1fr}.loc{margin-left:0}}
""".strip()


def _js() -> str:
    return """
const box=document.getElementById('filter');
box.addEventListener('input',()=>{
  const q=box.value.trim().toLowerCase();
  document.querySelectorAll('.symbol').forEach(el=>{
    el.classList.toggle('hidden',!!q && !el.textContent.toLowerCase().includes(q));
  });
  document.querySelectorAll('details.file').forEach(d=>{
    if(q && [...d.querySelectorAll('.symbol')].some(s=>!s.classList.contains('hidden'))) d.open=true;
  });
});
""".strip()


def render_graph(store: Any, out_html: Path) -> Path:
    """Write a self-contained hierarchical graph page and return its path."""

    out_html = Path(out_html)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    graph = getattr(store, "graph", None)
    if graph is None:
        graph = __import__("networkx").DiGraph()
    data = _organise(graph)

    repo = str(
        getattr(store, "repo_name", "")
        or graph.graph.get("repo")
        or Path(getattr(store, "repo_path", ".")).name
        or "repository"
    )
    counts = data["counts"]
    stats = (
        f"<div class='stats'>"
        f"<span><b>{counts.get('file', 0)}</b> files</span>"
        f"<span><b>{counts.get('module', 0)}</b> modules</span>"
        f"<span><b>{counts.get('class', 0)}</b> classes</span>"
        f"<span><b>{counts.get('function', 0)}</b> functions</span>"
        f"</div>"
    )

    symbol_count = [0]
    cards: list[str] = []
    for index, file_id in enumerate(data["roots"]):
        attrs = data["nodes"].get(file_id, {})
        name = str(attrs.get("name") or _short_id(file_id))
        children = data["children"].get(file_id, [])
        modules = sum(1 for child in children if _kind_of(data["nodes"].get(child, {})) == "module")
        body = "".join(
            _symbol(child, data, symbol_count=symbol_count)
            for child in children
            if symbol_count[0] < MAX_NODES
        )
        open_attr = " open" if index < 5 else ""
        cards.append(
            f"<details class='file'{open_attr}><summary>{_esc(_short(name, 70))}"
            f"<small>{modules} module(s)</small></summary>"
            f"<div class='file-body'>{body or '<p class=doc>No module node for this file.</p>'}</div></details>"
        )

    truncated = (
        "<p class='truncated'>Showing the first "
        f"{MAX_NODES} symbols. Download graph.html or query the UI for the rest.</p>"
        if symbol_count[0] >= MAX_NODES else ""
    )

    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Code structure · {_esc(_short(repo, 80))}</title>
<style>{_css()}</style></head><body>
<header><h1>Code structure · {_esc(_short(repo, 80))}</h1>
<p class="lead">Read top-down: files contain modules, modules contain classes and functions.
Calls, imports and inheritance are labelled on each symbol instead of drawn as crossing lines.</p>
<div class="controls"><input id="filter" placeholder="Filter symbols by name, call or signature…">
<span class="legend"><span><i style="background:var(--module)"></i>module</span>
<span><i style="background:var(--class)"></i>class</span>
<span><i style="background:var(--function)"></i>function</span>
<span><i style="background:var(--calls)"></i>calls</span></span></div></header>
<main>{stats}{truncated}<div class="files">{''.join(cards)}</div></main>
<script>{_js()}</script></body></html>
"""
    out_html.write_text(document, encoding="utf-8")
    return out_html
