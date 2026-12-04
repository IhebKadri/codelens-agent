"""Render a repository graph as a self-contained interactive HTML page.

This keeps the original Pyvis/vis-network renderer: a physics layout with
colour-coded nodes and hover tooltips.  The graph is complete (no node is
dropped) and organised into three levels that the reader can expand:

* packages are collapsed into boxes on load;
* clicking a package reveals one box per file;
* clicking a file reveals its module, classes and functions.

The page is deterministic apart from the physics layout and runs entirely
offline: vis-network is inlined by Pyvis, and no CDN asset is loaded.
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from pyvis.network import Network

NODE_COLORS: dict[str, str] = {
    "function": "#2563eb",
    "class": "#16a34a",
    "module": "#d97706",
    "file": "#64748b",
}
NODE_BORDERS: dict[str, str] = {
    "function": "#1d4ed8",
    "class": "#15803d",
    "module": "#b45309",
    "file": "#475569",
}
EDGE_COLORS: dict[str, str] = {
    "CONTAINS": "#cbd5e1",
    "IMPORTS": "#d97706",
    "CALLS": "#2563eb",
    "INHERITS": "#16a34a",
}
_PRIORITY = {"file": 0, "module": 1, "class": 2, "function": 3}
_PALETTE = [
    "#7c3aed",
    "#2563eb",
    "#16a34a",
    "#d97706",
    "#dc2626",
    "#0891b2",
    "#ca8a04",
    "#db2777",
    "#4f46e5",
    "#059669",
]
_DEFAULT_NODE_COLOR = "#6b7280"
_DEFAULT_EDGE_COLOR = "#6b7280"
_MAX_LINKS = 12

_BOOTSTRAP_LINK = re.compile(
    r'<link\s+href="https://cdn\.jsdelivr\.net/npm/bootstrap[^>]*/?>', re.S
)
_BOOTSTRAP_SCRIPT = re.compile(
    r'<script\s+src="https://cdn\.jsdelivr\.net/npm/bootstrap[^>]*>\s*</script>',
    re.S,
)
_HEADING = re.compile(r"<center>\s*<h1>.*?</h1>\s*</center>", re.S)


def _kind_of(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().lower()


def _edge_kind(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().upper()


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    return html.escape(text.replace("\r", " ").replace("\n", " "), quote=True)


def _short(value: Any, limit: int = 30) -> str:
    text = "" if value is None else str(value).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _basename(value: Any) -> str:
    text = str(value or "").replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1] if text else ""


def _group_key(file_path: Any) -> str:
    parts = [part for part in str(file_path or "").replace("\\", "/").split("/") if part]
    if len(parts) <= 1:
        return "(root)"
    first = parts[0]
    if first in {"src", "lib", "source", "app"} and len(parts) > 2:
        return "/".join(parts[:2])
    return first


def _display_name(node_id: str, attrs: dict[str, Any]) -> str:
    for key in ("qualname", "name", "file"):
        value = str(attrs.get(key) or "").strip()
        if value:
            return value
    return str(node_id).split(":", 1)[-1]


def _node_label(node_id: str, attrs: dict[str, Any]) -> str:
    kind = _kind_of(attrs)
    if kind == "file":
        return _short(_basename(attrs.get("file") or attrs.get("name") or node_id), 30)
    if kind == "module":
        return _short(attrs.get("name") or _display_name(node_id, attrs), 32)
    if kind in {"class", "function"}:
        return _short(attrs.get("qualname") or attrs.get("name") or node_id, 32)
    return _short(_display_name(node_id, attrs), 32)


def _package_color(packages: dict[str, dict[str, Any]]) -> None:
    for index, name in enumerate(sorted(packages, key=lambda value: (value == "(root)", value))):
        packages[name]["color"] = _PALETTE[index % len(_PALETTE)]


def _relation_maps(
    graph: Any,
) -> tuple[
    dict[str, dict[str, list[str]]],
    dict[str, dict[str, list[str]]],
]:
    outgoing: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    incoming: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for source, target, attrs in graph.edges(data=True):
        kind = _edge_kind(attrs or {})
        if kind == "CONTAINS" or not kind:
            continue
        source, target = str(source), str(target)
        outgoing[source][kind].append(target)
        incoming[target][kind].append(source)
    return outgoing, incoming


def _model(graph: Any, repo_name: str) -> dict[str, Any]:
    """Build the JSON model used by the page and by the graph tests."""

    raw = {str(node_id): dict(attrs or {}) for node_id, attrs in graph.nodes(data=True)}
    outgoing, incoming = _relation_maps(graph)

    def names(mapping: dict[str, dict[str, list[str]]], node_id: str, kind: str) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()
        for target in mapping.get(node_id, {}).get(kind, []):
            label = _display_name(target, raw.get(target, {}))
            if label in seen:
                continue
            seen.add(label)
            values.append(label)
            if len(values) >= _MAX_LINKS:
                break
        return values

    def total(mapping: dict[str, dict[str, list[str]]], node_id: str, kind: str) -> int:
        return len(mapping.get(node_id, {}).get(kind, []))

    packages: dict[str, dict[str, Any]] = {}
    for node_id, attrs in raw.items():
        file_name = str(attrs.get("file") or "")
        package = _group_key(file_name or attrs.get("name"))
        entry = packages.setdefault(
            package, {"id": package, "files": set(), "nodes": 0, "kinds": Counter()}
        )
        entry["nodes"] += 1
        entry["kinds"][_kind_of(attrs) or "symbol"] += 1
        if file_name:
            entry["files"].add(file_name)
    _package_color(packages)

    nodes: list[dict[str, Any]] = []
    for node_id, attrs in sorted(
        raw.items(),
        key=lambda item: (
            _group_key(item[1].get("file") or item[1].get("name")),
            _PRIORITY.get(_kind_of(item[1]), 9),
            str(item[1].get("file") or ""),
            int(item[1].get("start_line", 0) or 0),
            str(item[1].get("name") or ""),
            item[0],
        ),
    ):
        kind = _kind_of(attrs) or "symbol"
        file_name = str(attrs.get("file") or "").replace("\\", "/")
        package = _group_key(file_name or attrs.get("name"))
        start = attrs.get("start_line", "?")
        end = attrs.get("end_line", "?")
        lines = f"{start}-{end}" if start != "?" or end != "?" else ""
        qualname = str(attrs.get("qualname") or attrs.get("name") or node_id)
        name = str(attrs.get("name") or _display_name(node_id, attrs))
        signature = _short(str(attrs.get("signature") or "").strip(), 240)
        doc = _short(str(attrs.get("docstring") or "").strip(), 320)
        calls = names(outgoing, node_id, "CALLS")
        called_by = names(incoming, node_id, "CALLS")
        imports = names(outgoing, node_id, "IMPORTS")
        inherits = names(outgoing, node_id, "INHERITS")
        search = " ".join(
            [
                name,
                qualname,
                file_name,
                kind,
                signature,
                doc,
                " ".join(calls + called_by + imports + inherits),
            ]
        ).lower()
        nodes.append(
            {
                "id": node_id,
                "kind": kind,
                "label": _node_label(node_id, attrs),
                "name": name,
                "qualname": qualname,
                "file": file_name,
                "lines": lines,
                "signature": signature,
                "doc": doc,
                "package": package,
                "color": NODE_COLORS.get(kind, _DEFAULT_NODE_COLOR),
                "search": search,
                "calls": calls,
                "called_by": called_by,
                "imports": imports,
                "inherits": inherits,
                "calls_total": total(outgoing, node_id, "CALLS"),
                "called_by_total": total(incoming, node_id, "CALLS"),
                "imports_total": total(outgoing, node_id, "IMPORTS"),
                "inherits_total": total(outgoing, node_id, "INHERITS"),
            }
        )

    edges: list[dict[str, Any]] = []
    edge_counts: Counter[str] = Counter()
    for index, (source, target, attrs) in enumerate(graph.edges(data=True)):
        source, target = str(source), str(target)
        if source not in raw or target not in raw:
            continue
        kind = _edge_kind(attrs or {}) or "EDGE"
        edge_counts[kind] += 1
        edges.append(
            {
                "id": f"edge-{index}",
                "source": source,
                "target": target,
                "kind": kind,
            }
        )
    edges.sort(key=lambda edge: (edge["kind"], edge["source"], edge["target"]))

    kind_counts = Counter(_kind_of(attrs) for attrs in raw.values())
    package_payload = [
        {
            "id": name,
            "label": "root" if name == "(root)" else name,
            "nodes": entry["nodes"],
            "files": len(entry["files"]),
            "color": entry["color"],
            "functions": entry["kinds"].get("function", 0),
            "classes": entry["kinds"].get("class", 0),
        }
        for name, entry in sorted(
            packages.items(), key=lambda item: (item[0] == "(root)", item[0])
        )
    ]
    return {
        "repo": repo_name,
        "nodes": nodes,
        "edges": edges,
        "packages": package_payload,
        "stats": {
            "nodes": len(nodes),
            "edges": len(edges),
            "packages": len(package_payload),
            "files": kind_counts.get("file", 0),
            "modules": kind_counts.get("module", 0),
            "classes": kind_counts.get("class", 0),
            "functions": kind_counts.get("function", 0),
            "contains": edge_counts.get("CONTAINS", 0),
            "calls": edge_counts.get("CALLS", 0),
            "imports": edge_counts.get("IMPORTS", 0),
            "inherits": edge_counts.get("INHERITS", 0),
        },
    }


def _options() -> str:
    return json.dumps(
        {
            "physics": {
                "enabled": False,
                "solver": "barnesHut",
                "stabilization": {
                    "enabled": True,
                    "iterations": 220,
                    "updateInterval": 25,
                    "fit": True,
                },
                "barnesHut": {
                    "gravitationalConstant": -7000,
                    "centralGravity": 0.55,
                    "springLength": 95,
                    "springConstant": 0.055,
                    "damping": 0.16,
                    "avoidOverlap": 0.22,
                },
                "maxVelocity": 32,
                "minVelocity": 0.6,
            },
            "interaction": {
                "hover": True,
                "hoverConnectedEdges": True,
                "tooltipDelay": 140,
                "navigationButtons": False,
                "keyboard": {"enabled": True, "bindToWindow": False},
                "multiselect": False,
            },
            "nodes": {
                "borderWidth": 2,
                "borderWidthSelected": 3,
                "font": {
                    "size": 13,
                    "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                    "color": "#0f172a",
                    "strokeWidth": 4,
                    "strokeColor": "#fbfcfe",
                },
                "shadow": {"enabled": True, "size": 6, "x": 0, "y": 1},
            },
            "edges": {
                "arrows": {"to": {"enabled": True, "scaleFactor": 0.55}},
                "smooth": {"enabled": True, "type": "continuous", "roundness": 0.22},
                "selectionWidth": 1.6,
            },
        }
    )


def _node_title(node: dict[str, Any]) -> str:
    kind = node["kind"] or "node"
    where = node["file"]
    if where and node["lines"]:
        where += f":{node['lines']}"
    parts = [
        f"<b>{_esc(node['qualname'] or node['label'])}</b>",
        f"<span style='color:#94a3b8'>{_esc(kind)}"
        + (f" &middot; {_esc(where)}" if where else "")
        + "</span>",
    ]
    if node["signature"]:
        parts.append(
            "<code style='color:#bfdbfe'>" + _esc(node["signature"]) + "</code>"
        )
    if node["doc"]:
        parts.append(_esc(node["doc"]))
    for label, values, count in (
        ("calls", node["calls"], node["calls_total"]),
        ("called by", node["called_by"], node["called_by_total"]),
        ("imports", node["imports"], node["imports_total"]),
        ("inherits", node["inherits"], node["inherits_total"]),
    ):
        if values:
            more = f" +{count - len(values)}" if count > len(values) else ""
            parts.append(
                f"<b style='color:#93c5fd'>{_esc(label)}</b> "
                + _esc(", ".join(values))
                + more
            )
    return "<br>".join(parts)


def _build_network(model: dict[str, Any]) -> Network:
    net = Network(
        height="100%",
        width="100%",
        directed=True,
        notebook=False,
        cdn_resources="in_line",
        bgcolor="#fbfcfe",
        font_color="#0f172a",
    )
    net.set_options(_options())

    package_colors = {item["id"]: item["color"] for item in model["packages"]}
    for node in model["nodes"]:
        kind = node["kind"]
        border = package_colors.get(node["package"], NODE_BORDERS.get(kind, "#475569"))
        base = node["color"]
        net.add_node(
            node["id"],
            label=node["label"],
            title=_node_title(node),
            shape="dot",
            size={"file": 14, "module": 12, "class": 11, "function": 9}.get(kind, 10),
            color={
                "background": base,
                "border": border,
                "highlight": {"background": "#f59e0b", "border": "#0f172a"},
                "hover": {"background": base, "border": "#0f172a"},
            },
            package=node["package"],
            kind=kind,
            file=node["file"],
            qualname=node["qualname"],
            lines=node["lines"],
            signature=node["signature"],
            doc=node["doc"],
            search=node["search"],
            calls=node["calls"],
            called_by=node["called_by"],
            imports=node["imports"],
            inherits=node["inherits"],
            calls_total=node["calls_total"],
            called_by_total=node["called_by_total"],
            imports_total=node["imports_total"],
            inherits_total=node["inherits_total"],
        )

    for edge in model["edges"]:
        kind = edge["kind"]
        color = EDGE_COLORS.get(kind, _DEFAULT_EDGE_COLOR)
        options: dict[str, Any] = {
            "id": edge["id"],
            "kind": kind,
            "color": {"color": color, "highlight": "#0f172a", "hover": color},
            "title": _esc(kind),
            "smooth": {"enabled": True, "type": "continuous", "roundness": 0.22},
        }
        if kind == "CONTAINS":
            options.update(
                {
                    "width": 0.9,
                    "dashes": [4, 4],
                    "arrows": {"to": {"enabled": False}},
                }
            )
        elif kind == "CALLS":
            options.update({"width": 1.1, "dashes": [6, 3]})
        elif kind == "IMPORTS":
            options.update({"width": 1.0, "dashes": [2, 4]})
        elif kind == "INHERITS":
            options.update({"width": 1.6})
        else:
            options.update({"width": 1.0})
        net.add_edge(edge["source"], edge["target"], **options)
    return net


def _stats_html(model: dict[str, Any]) -> str:
    stats = model["stats"]
    return (
        "<div class='cl-stats'>"
        f"<span><b>{stats['packages']}</b> packages</span>"
        f"<span><b>{stats['files']}</b> files</span>"
        f"<span><b>{stats['classes']}</b> classes</span>"
        f"<span><b>{stats['functions']}</b> functions</span>"
        f"<span><b>{stats['calls']}</b> calls</span>"
        f"<span><b>{stats['imports']}</b> imports</span>"
        "<span><b>"
        f"{stats['inherits']}"
        "</b> inherits</span>"
        "</div>"
    )


def _header_html(repo: str, model: dict[str, Any]) -> str:
    return (
        "<header class='cl-head'>"
        "<div><h1>Code graph &middot; "
        f"{_esc(_short(repo, 80))}</h1>"
        "<p>Every file, module, class and function is in one live graph. "
        "Packages start collapsed: click a package, then a file, to open its "
        "symbols. Hover for signatures and relations, search to jump straight "
        "to a symbol, and use Expand all to see the complete graph.</p></div>"
        f"{_stats_html(model)}"
        "</header>"
    )


def _toolbar_html(model: dict[str, Any]) -> str:
    stats = model["stats"]
    legend = "".join(
        f"<span><i style='background:{color}'></i>{label}</span>"
        for label, color in (
            ("file", NODE_COLORS["file"]),
            ("module", NODE_COLORS["module"]),
            ("class", NODE_COLORS["class"]),
            ("function", NODE_COLORS["function"]),
        )
    )
    return (
        "<div class='cl-bar'>"
        "<div class='cl-search'><input id='cl-search' type='search' "
        "autocomplete='off' placeholder='Search symbols, files, signatures...' "
        "aria-label='Search the graph'></div>"
        "<button id='cl-expand' class='cl-btn primary' type='button'>Expand all</button>"
        "<button id='cl-collapse' class='cl-btn' type='button'>Collapse all</button>"
        "<button id='cl-fit' class='cl-btn' type='button'>Fit</button>"
        "<button id='cl-zoom-out' class='cl-btn' type='button' aria-label='Zoom out'>&minus;</button>"
        "<button id='cl-zoom-in' class='cl-btn' type='button' aria-label='Zoom in'>+</button>"
        "<label class='cl-toggle'><input type='checkbox' id='cl-labels' checked> labels</label>"
        "<span class='cl-toggles'>"
        f"<label class='cl-toggle'><input type='checkbox' data-edge='calls' checked> "
        f"calls <b>{stats['calls']}</b></label>"
        f"<label class='cl-toggle'><input type='checkbox' data-edge='imports' checked> "
        f"imports <b>{stats['imports']}</b></label>"
        f"<label class='cl-toggle'><input type='checkbox' data-edge='inherits' checked> "
        f"inherits <b>{stats['inherits']}</b></label>"
        f"<label class='cl-toggle'><input type='checkbox' data-edge='contains' checked> "
        f"hierarchy <b>{stats['contains']}</b></label>"
        "</span>"
        "<span id='cl-status' class='cl-status'></span>"
        f"<span class='cl-legend'>{legend}</span>"
        "</div>"
        "<aside id='cl-detail' aria-live='polite'>"
        "<button id='cl-detail-close' class='cl-close' type='button' "
        "aria-label='Close details'>&times;</button>"
        "<div id='cl-detail-body'></div>"
        "</aside>"
    )


def _css() -> str:
    return """
:root{
  --ink:#0f172a;--muted:#64748b;--line:#dbe3ef;--bg:#f6f8fb;--card:#fff;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;overflow:hidden;background:var(--bg);
  color:var(--ink);font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.cl-head{flex:0 0 auto;display:flex;gap:20px;justify-content:space-between;
  align-items:flex-start;flex-wrap:wrap;padding:13px 20px 11px;background:var(--card);
  border-bottom:1px solid var(--line);box-shadow:0 1px 8px rgba(15,23,42,.05);z-index:6}
.cl-head h1{margin:0 0 3px;font-size:18px;letter-spacing:-.01em}
.cl-head p{margin:0;max-width:900px;color:var(--muted);font-size:12px}
.cl-stats{display:flex;gap:14px;flex-wrap:wrap;align-items:center;color:var(--muted);
  font-size:12px;padding-top:2px}
.cl-stats b{color:var(--ink);font-size:15px;margin-right:2px}
.cl-bar{flex:0 0 auto;display:flex;gap:8px;align-items:center;flex-wrap:wrap;
  padding:8px 20px;background:var(--card);border-bottom:1px solid var(--line);z-index:6}
.cl-search{position:relative;flex:1 1 250px;max-width:390px}
.cl-search input{width:100%;padding:7px 11px;border:1px solid var(--line);
  border-radius:8px;font:inherit;background:#fff;color:var(--ink);outline:none}
.cl-search input:focus{border-color:#93c5fd;box-shadow:0 0 0 3px rgba(37,99,235,.12)}
.cl-btn{padding:6px 10px;border:1px solid var(--line);border-radius:7px;background:#fff;
  color:#334155;font:inherit;font-size:12px;cursor:pointer;white-space:nowrap}
.cl-btn:hover{border-color:#94a3b8;background:#f8fafc}
.cl-btn.primary{background:#0f172a;border-color:#0f172a;color:#fff}
.cl-btn.primary:hover{background:#1e293b}
.cl-toggles{display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap}
.cl-toggle{display:inline-flex;gap:4px;align-items:center;background:#fff;
  border:1px solid var(--line);border-radius:999px;padding:3px 9px;cursor:pointer;
  user-select:none;font-size:11px;color:#475569}
.cl-toggle input{accent-color:#2563eb;margin:0}
.cl-toggle b{color:var(--ink);font-weight:600}
.cl-status{color:var(--muted);font-size:11px;white-space:nowrap}
.cl-legend{display:inline-flex;gap:9px;align-items:center;flex-wrap:wrap;color:var(--muted);
  font-size:11px;margin-left:auto}
.cl-legend span{white-space:nowrap}
.cl-legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:3px}
body>.card{flex:1 1 auto;min-height:0;width:100%!important;border:0!important;
  background:transparent!important;display:flex;float:none!important}
body>.card>.card-body#mynetwork{flex:1 1 auto;width:100%!important;height:100%!important;
  float:none!important;border:0!important;position:relative!important;
  background-color:#fbfcfe!important;
  background-image:radial-gradient(#dbe3ef 1px,transparent 1px);
  background-size:22px 22px}
#mynetwork canvas{outline:none}
#loadingBar{display:none!important}
.vis-tooltip{max-width:390px!important;white-space:normal!important;
  background:#0f172a!important;color:#f8fafc!important;border:0!important;
  border-radius:9px!important;padding:8px 10px!important;
  font:12px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif!important;
  box-shadow:0 12px 30px rgba(15,23,42,.32)!important}
.vis-tooltip b{color:#fff}
#cl-detail{position:fixed;right:16px;top:220px;bottom:16px;width:350px;
  max-width:calc(100vw - 32px);overflow:auto;background:#fff;border:1px solid var(--line);
  border-radius:12px;box-shadow:0 16px 40px rgba(15,23,42,.2);padding:16px;
  z-index:12;display:none}
#cl-detail h2{margin:2px 30px 4px 0;font-size:16px;word-break:break-word}
#cl-detail .cl-d-kind{color:#94a3b8;font-size:10.5px;text-transform:uppercase;
  letter-spacing:.05em}
#cl-detail .cl-d-file{color:var(--muted);font-size:11.5px;word-break:break-word;
  margin-bottom:8px}
#cl-detail pre{white-space:pre-wrap;word-break:break-word;background:#f8fafc;
  border:1px solid var(--line);border-radius:7px;padding:7px 9px;font-size:11px;
  color:#1e3a8a;margin:8px 0}
#cl-detail p{margin:8px 0;color:#475569;font-size:12px}
#cl-detail .cl-rel{font-size:11.5px;color:#475569;margin:5px 0;word-break:break-word}
#cl-detail .cl-rel span{color:#94a3b8;text-transform:uppercase;font-size:9.5px;
  letter-spacing:.05em;margin-right:4px}
#cl-detail .cl-d-action{margin-top:12px}
.cl-close{position:absolute;right:10px;top:8px;width:26px;height:26px;
  border:1px solid var(--line);border-radius:7px;background:#fff;color:#475569;
  font-size:16px;line-height:1;cursor:pointer;padding:0}
.cl-close:hover{background:#f8fafc}
#cl-empty{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;
  flex-direction:column;gap:6px;color:var(--muted);text-align:center;padding:24px;
  background:var(--bg);z-index:20}
#cl-empty b{color:var(--ink);font-size:16px}
@media(max-width:860px){
  .cl-head{padding:10px 12px}
  .cl-bar{padding:8px 12px}
  .cl-legend{display:none}
  .cl-search{max-width:none}
  #cl-detail{top:158px;right:8px;bottom:8px;width:min(350px,calc(100vw - 16px))}
}
""".strip()


def _js() -> str:
    return r"""
(() => {
'use strict';
const dataEl = document.getElementById('graph-data');
if (!dataEl) return;
const model = JSON.parse(dataEl.textContent);
const network = window.network;
const nodes = window.nodes;
const edges = window.edges;
if (!network || !nodes || !edges) return;

const byId = new Map(model.nodes.map(node => [node.id, node]));
const packageInfo = new Map(model.packages.map(item => [item.id, item]));
const packageIds = model.packages.map(item => item.id);
const clusterMeta = new Map();
const state = { edges: { calls: true, imports: true, inherits: true, contains: true } };
const statusEl = document.getElementById('cl-status');
const searchEl = document.getElementById('cl-search');
const detail = document.getElementById('cl-detail');
const detailBody = document.getElementById('cl-detail-body');
const detailClose = document.getElementById('cl-detail-close');
let searchTimer = null;

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, char => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  ));
}

function packageLabel(pkg) {
  return pkg === '(root)' ? 'root' : pkg;
}

function defaultStatus() {
  const clustered = clusterIds().length;
  return model.stats.nodes + ' nodes · ' + model.stats.packages + ' packages · ' +
    clustered + ' groups collapsed';
}

function setStatus(text) {
  if (statusEl) statusEl.textContent = text;
}

function clusterIds() {
  if (!network.body || !network.body.nodes) return [];
  return Object.keys(network.body.nodes).filter(id => network.isCluster(id));
}

function clusterContaining(nodeId) {
  for (const clusterId of clusterIds()) {
    if (network.getNodesInCluster(clusterId).indexOf(nodeId) !== -1) return clusterId;
  }
  return null;
}

function clusterNodesFor(clusterId) {
  return network.getNodesInCluster(clusterId) || [];
}

function packageOptions(pkg) {
  const info = packageInfo.get(pkg) || { nodes: 0, files: 0, color: '#7c3aed' };
  return {
    joinCondition: options => options.package === pkg && !options.cluster,
    clusterNodeProperties: {
      shape: 'box',
      label: packageLabel(pkg) + '\n' + info.nodes + ' nodes',
      title: '<b>' + esc(packageLabel(pkg)) + '</b><br>' + info.nodes +
        ' nodes · ' + info.files + ' files<br><i>Click to open this package</i>',
      color: {
        background: '#ffffff',
        border: info.color,
        highlight: { background: '#eef2ff', border: '#0f172a' },
        hover: { background: '#f8fafc', border: '#0f172a' }
      },
      borderWidth: 2,
      borderWidthSelected: 3,
      font: { size: 14, color: '#0f172a', bold: true },
      margin: 12,
      package: pkg,
      kind: 'package',
      cluster: true
    },
    clusterEdgeProperties: {
      color: { color: '#cbd5e1', highlight: '#64748b', hover: '#94a3b8' },
      width: 1,
      smooth: { enabled: true, type: 'continuous', roundness: 0.3 }
    }
  };
}

function fileOptions(file, pkg) {
  const info = packageInfo.get(pkg) || { color: '#7c3aed' };
  const members = nodes.get({ filter: node => node.file === file && node.package === pkg });
  return {
    joinCondition: options => options.file === file && options.package === pkg && !options.cluster,
    clusterNodeProperties: {
      shape: 'box',
      label: file.split('/').pop() + '\n' + members.length + ' nodes',
      title: '<b>' + esc(file) + '</b><br>' + members.length +
        ' nodes<br><i>Click to open this file</i>',
      color: {
        background: '#f8fafc',
        border: info.color,
        highlight: { background: '#eff6ff', border: '#0f172a' },
        hover: { background: '#f1f5f9', border: '#0f172a' }
      },
      borderWidth: 1.5,
      borderWidthSelected: 2.5,
      font: { size: 12, color: '#334155' },
      margin: 9,
      package: pkg,
      file: file,
      kind: 'file-cluster',
      cluster: true
    },
    clusterEdgeProperties: {
      color: { color: '#dbe3ef', highlight: '#64748b', hover: '#94a3b8' },
      width: 1
    }
  };
}

function rememberCluster(level, before, extra) {
  const created = clusterIds().filter(id => before.indexOf(id) === -1);
  created.forEach(id => clusterMeta.set(id, Object.assign({ level }, extra)));
  return created;
}

function clusterPackage(pkg) {
  if (clusterIds().some(id => {
    const meta = clusterMeta.get(id);
    return meta && meta.level === 'package' && meta.package === pkg;
  })) return;
  const before = clusterIds();
  network.cluster(packageOptions(pkg));
  rememberCluster('package', before, { package: pkg });
}

function openPackage(pkg, clusterFiles) {
  const clusterId = clusterIds().find(id => {
    const meta = clusterMeta.get(id);
    return meta && meta.level === 'package' && meta.package === pkg;
  });
  if (clusterId) {
    network.openCluster(clusterId);
    clusterMeta.delete(clusterId);
  }
  if (clusterFiles) {
    const files = Array.from(new Set(
      nodes.get({ filter: node => node.package === pkg }).map(node => node.file).filter(Boolean)
    ));
    files.forEach(file => {
      const members = nodes.get({
        filter: node => node.file === file && node.package === pkg && !node.cluster
      });
      if (members.length < 2) return;
      const before = clusterIds();
      network.cluster(fileOptions(file, pkg));
      rememberCluster('file', before, { package: pkg, file });
    });
  }
}

function openFile(clusterId) {
  const meta = clusterMeta.get(clusterId);
  if (meta && meta.level === 'package') {
    openPackage(meta.package, true);
  } else {
    network.openCluster(clusterId);
    clusterMeta.delete(clusterId);
  }
}

function openAllClusters() {
  clusterIds().forEach(id => {
    network.openCluster(id);
    clusterMeta.delete(id);
  });
}

function collapsePackage(pkg) {
  clusterIds().forEach(id => {
    const meta = clusterMeta.get(id);
    if (!meta || meta.package !== pkg) return;
    network.openCluster(id);
    clusterMeta.delete(id);
  });
  clusterPackage(pkg);
}

function collapseAllPackages() {
  openAllClusters();
  packageIds.forEach(clusterPackage);
}

function settle(then) {
  network.setOptions({ physics: { enabled: true } });
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    network.fit({ animation: { duration: 420, easingFunction: 'easeInOutQuad' } });
    if (typeof then === 'function') then();
  };
  network.once('stabilizationIterationsDone', finish);
  network.stabilize(180);
  window.setTimeout(finish, 1800);
}

function applyEdgeFilter() {
  const updates = [];
  edges.forEach(edge => {
    const kind = String(edge.kind || '').toLowerCase();
    if (!(kind in state.edges)) return;
    const hidden = !state.edges[kind];
    if (!!edge.hidden !== hidden) updates.push({ id: edge.id, hidden });
  });
  if (updates.length) edges.update(updates);
}

function relationRows(node) {
  const rows = [];
  const add = (label, values, total) => {
    if (!values || !values.length) return;
    const more = total && total > values.length ? ' +' + (total - values.length) : '';
    rows.push(
      '<div class="cl-rel"><span>' + esc(label) + '</span>' +
      esc(values.join(', ')) + more + '</div>'
    );
  };
  add('calls', node.calls, node.calls_total);
  add('called by', node.called_by, node.called_by_total);
  add('imports', node.imports, node.imports_total);
  add('inherits', node.inherits, node.inherits_total);
  return rows.join('');
}

function showDetail(nodeId) {
  const node = byId.get(nodeId);
  if (!node || !detail) return;
  placeDetail();
  const where = node.file ? node.file + (node.lines ? ':' + node.lines : '') : '';
  let html = '<div class="cl-d-kind">' + esc(node.kind) +
    (node.package ? ' · ' + esc(packageLabel(node.package)) : '') + '</div>' +
    '<h2>' + esc(node.qualname || node.label) + '</h2>' +
    (where ? '<div class="cl-d-file">' + esc(where) + '</div>' : '') +
    (node.signature ? '<pre>' + esc(node.signature) + '</pre>' : '') +
    (node.doc ? '<p>' + esc(node.doc) + '</p>' : '') +
    relationRows(node);
  if (node.package && packageIds.indexOf(node.package) !== -1) {
    html += '<div class="cl-d-action"><button id="cl-d-collapse" class="cl-btn" ' +
      'type="button">Collapse this package</button></div>';
  }
  detailBody.innerHTML = html;
  detail.style.display = 'block';
  const collapse = document.getElementById('cl-d-collapse');
  if (collapse) {
    collapse.onclick = () => {
      collapsePackage(node.package);
      hideDetail();
      setStatus(defaultStatus());
      settle();
    };
  }
}

function hideDetail() {
  if (detail) detail.style.display = 'none';
}

function openPathToNode(nodeId) {
  for (let guard = 0; guard < 8; guard += 1) {
    const clusterId = clusterContaining(nodeId);
    if (!clusterId) return;
    const meta = clusterMeta.get(clusterId);
    network.openCluster(clusterId);
    clusterMeta.delete(clusterId);
    if (meta && meta.level === 'package') return;
  }
}

function runSearch() {
  if (!searchEl) return;
  const query = searchEl.value.trim().toLowerCase();
  if (!query) {
    network.unselectAll();
    hideDetail();
    setStatus(defaultStatus());
    return;
  }
  const matches = model.nodes.filter(node => node.search.indexOf(query) !== -1);
  matches.forEach(node => openPathToNode(node.id));
  if (!matches.length) {
    network.unselectAll();
    setStatus('No matches');
    return;
  }
  network.selectNodes(matches.map(node => node.id));
  setStatus(matches.length + (matches.length === 1 ? ' match' : ' matches'));
  window.setTimeout(() => {
    network.focus(matches[0].id, {
      scale: Math.max(0.55, Math.min(1.15, network.getScale())),
      animation: { duration: 500, easingFunction: 'easeInOutQuad' }
    });
  }, 40);
}

network.on('click', params => {
  if (!params.nodes || !params.nodes.length) {
    hideDetail();
    return;
  }
  const id = params.nodes[0];
  if (network.isCluster(id)) {
    openFile(id);
    hideDetail();
    setStatus(defaultStatus());
    settle();
    return;
  }
  showDetail(id);
});

network.on('selectNode', params => {
  if (params.nodes && params.nodes.length && !network.isCluster(params.nodes[0])) {
    showDetail(params.nodes[0]);
  }
});

if (detailClose) detailClose.onclick = () => {
  hideDetail();
  network.unselectAll();
};

document.querySelectorAll('input[data-edge]').forEach(input => {
  const kind = input.dataset.edge;
  state.edges[kind] = !!input.checked;
  input.addEventListener('change', () => {
    state.edges[kind] = !!input.checked;
    applyEdgeFilter();
  });
});

const labels = document.getElementById('cl-labels');
if (labels) {
  labels.addEventListener('change', () => {
    network.setOptions({ nodes: { font: { size: labels.checked ? 13 : 0 } } });
    network.redraw();
  });
}

const expand = document.getElementById('cl-expand');
if (expand) {
  expand.onclick = () => {
    openAllClusters();
    hideDetail();
    setStatus(defaultStatus());
    settle();
  };
}

const collapse = document.getElementById('cl-collapse');
if (collapse) {
  collapse.onclick = () => {
    collapseAllPackages();
    hideDetail();
    setStatus(defaultStatus());
    settle();
  };
}

const fit = document.getElementById('cl-fit');
if (fit) {
  fit.onclick = () => network.fit({
    animation: { duration: 350, easingFunction: 'easeInOutQuad' }
  });
}

const zoomIn = document.getElementById('cl-zoom-in');
if (zoomIn) {
  zoomIn.onclick = () => network.moveTo({
    scale: network.getScale() * 1.22,
    animation: { duration: 180 }
  });
}

const zoomOut = document.getElementById('cl-zoom-out');
if (zoomOut) {
  zoomOut.onclick = () => network.moveTo({
    scale: network.getScale() / 1.22,
    animation: { duration: 180 }
  });
}

if (searchEl) {
  searchEl.addEventListener('input', () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(runSearch, 160);
  });
  searchEl.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      searchEl.value = '';
      network.unselectAll();
      hideDetail();
      setStatus(defaultStatus());
    }
  });
}

function placeDetail() {
  if (!detail) return;
  const bar = document.querySelector('.cl-bar');
  const top = bar ? Math.round(bar.getBoundingClientRect().bottom + 12) : 220;
  detail.style.top = Math.max(90, top) + 'px';
}
placeDetail();
window.addEventListener('resize', placeDetail);

collapseAllPackages();
setStatus(defaultStatus());
applyEdgeFilter();
settle();
})();
""".strip()


def _empty_document(repo: str) -> str:
    payload = json.dumps(
        {
            "repo": repo,
            "nodes": [],
            "edges": [],
            "packages": [],
            "stats": {
                "nodes": 0,
                "edges": 0,
                "packages": 0,
                "files": 0,
                "modules": 0,
                "classes": 0,
                "functions": 0,
                "contains": 0,
                "calls": 0,
                "imports": 0,
                "inherits": 0,
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Code graph · {_esc(_short(repo, 80))}</title>
<style>{_css()}</style></head><body>
<div id='cl-empty'><b>No code nodes were found.</b>
<span>The graph will appear here after a successful scan.</span></div>
<script id="graph-data" type="application/json">{payload}</script>
</body></html>
"""


def render_graph(store: Any, out_html: Path) -> Path:
    """Write one self-contained interactive graph page and return its path."""

    out_html = Path(out_html)
    out_html.parent.mkdir(parents=True, exist_ok=True)

    graph = getattr(store, "graph", None)
    if graph is None:
        import networkx as nx

        graph = nx.DiGraph()
    repo = str(
        getattr(store, "repo_name", "")
        or graph.graph.get("repo")
        or Path(getattr(store, "repo_path", ".")).name
        or "repository"
    )
    model = _model(graph, repo)
    if not model["nodes"]:
        out_html.write_text(_empty_document(repo), encoding="utf-8")
        return out_html

    net = _build_network(model)
    page = net.generate_html(notebook=False)

    # Pyvis still emits Bootstrap CDN tags and duplicated headings.  Strip
    # them so the page is offline and the shell below owns the layout.
    page = _BOOTSTRAP_LINK.sub("", page)
    page = _BOOTSTRAP_SCRIPT.sub("", page)
    page = _HEADING.sub("", page)

    page = page.replace(
        "</head>",
        f"<title>Code graph &middot; {_esc(_short(repo, 80))}</title>"
        f"<style>{_css()}</style></head>",
        1,
    )
    page = page.replace(
        "<body>",
        "<body>\n" + _header_html(repo, model) + _toolbar_html(model),
        1,
    )

    payload = json.dumps(model, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    injected = (
        f'<script id="graph-data" type="application/json">{payload}</script>\n'
        f"<script>{_js()}</script>\n"
    )
    page = page.replace("</body>", injected + "</body>", 1)
    out_html.write_text(page, encoding="utf-8")
    return out_html
