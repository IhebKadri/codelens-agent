"""Render the code graph as one interactive, expandable node-link canvas.

The repository is a single graph. A synthetic root holds one node per package;
packages hold files, files hold modules, and modules hold classes and functions.
Every node lives in one SVG canvas. Clicking a branch node expands or collapses
its children, the tidy tree is laid out again, and the canvas can be panned,
zoomed, searched, expanded or collapsed as a whole.

The output is deterministic and self-contained: layout runs in the page with
plain JavaScript, and there is no CDN, physics engine or external asset.
"""

from __future__ import annotations

import html
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

NODE_W = 236
NODE_H = 40
X_STEP = 292
Y_STEP = 54
MAX_LINKS = 8

KIND_COLOR = {
    "repo": "#0f172a",
    "package": "#7c3aed",
    "file": "#64748b",
    "module": "#d97706",
    "class": "#16a34a",
    "function": "#2563eb",
}
KIND_FILL = {
    "repo": "#0f172a",
    "package": "#f5f3ff",
    "file": "#f8fafc",
    "module": "#fffbeb",
    "class": "#f0fdf4",
    "function": "#eff6ff",
}
EDGE_COLOR = {
    "CONTAINS": "#cbd5e1",
    "CALLS": "#2563eb",
    "IMPORTS": "#d97706",
    "INHERITS": "#16a34a",
}
PALETTE = [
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


# ---------------------------------------------------------------------------
# small helpers


def _kind_of(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().lower()


def _edge_kind(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().upper()


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    return html.escape(text.replace("\r", " ").replace("\n", " "), quote=True)


def _short(value: Any, limit: int = 58) -> str:
    text = "" if value is None else str(value).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _short_id(node_id: str) -> str:
    text = str(node_id)
    return text.split(":", 1)[-1] if ":" in text else text


def _display_name(node_id: str, attrs: dict[str, Any]) -> str:
    for key in ("qualname", "name", "file"):
        value = str(attrs.get(key) or "").strip()
        if value:
            return value
    return _short_id(node_id)


def _file_name(attrs: dict[str, Any]) -> str:
    return str(attrs.get("file") or "").replace("\\", "/")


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


def _slug(value: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in value)
    return "-".join(part for part in out.split("-") if part)[:60] or "root"


def _sort_key(nodes: dict[str, dict[str, Any]], node_id: str) -> tuple[Any, ...]:
    attrs = nodes.get(node_id, {})
    return (
        int(attrs.get("start_line", 0) or 0),
        str(attrs.get("name", "")),
        node_id,
    )


# ---------------------------------------------------------------------------
# graph model handed to the page


def _build_model(graph: Any, repo_name: str) -> dict[str, Any]:
    """Turn the NetworkX graph into one renderable tree plus relation edges."""

    raw: dict[str, dict[str, Any]] = {
        str(node_id): dict(attrs or {}) for node_id, attrs in graph.nodes(data=True)
    }
    children: dict[str, list[str]] = defaultdict(list)
    parents: dict[str, str] = {}
    outgoing: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    incoming: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    relation_edges: list[dict[str, str]] = []

    for source, target, attrs in graph.edges(data=True):
        source, target = str(source), str(target)
        if source not in raw or target not in raw:
            continue
        kind = _edge_kind(attrs or {})
        if kind == "CONTAINS":
            if target in parents or source == target:
                continue
            parents[target] = source
            children[source].append(target)
            continue
        if not kind:
            continue
        outgoing[source][kind].append(target)
        incoming[target][kind].append(source)
        relation_edges.append({"source": source, "target": target, "kind": kind})

    for ids in children.values():
        ids.sort(key=lambda node_id: _sort_key(raw, node_id))
    for kinds in outgoing.values():
        for ids in kinds.values():
            ids.sort(key=lambda node_id: _sort_key(raw, node_id))
    relation_edges.sort(
        key=lambda edge: (edge["kind"], edge["source"], edge["target"])
    )

    roots = [node_id for node_id in raw if node_id not in parents]
    roots.sort(key=lambda node_id: _sort_key(raw, node_id))

    package_of: dict[str, str] = {}
    package_members: dict[str, list[str]] = defaultdict(list)
    package_roots: dict[str, list[str]] = defaultdict(list)
    package_files: dict[str, set[str]] = defaultdict(set)
    package_symbols: Counter[str] = Counter()

    def attach(node_id: str, group: str) -> None:
        if node_id in package_of:
            return
        package_of[node_id] = group
        package_members[group].append(node_id)
        attrs = raw.get(node_id, {})
        file_name = _file_name(attrs)
        if file_name:
            package_files[group].add(file_name)
        package_symbols[group] += 1
        for child in children.get(node_id, []):
            attach(child, group)

    for root in roots:
        attrs = raw.get(root, {})
        file_path = _file_name(attrs)
        if _kind_of(attrs) == "file":
            file_path = file_path or str(attrs.get("name") or root)
        attach(root, _group_key(file_path))

    # Defensive fallback for malformed graphs (cycles or dangling CONTAINS).
    for node_id, attrs in raw.items():
        if node_id in package_of:
            continue
        file_path = _file_name(attrs)
        if _kind_of(attrs) == "file":
            file_path = file_path or str(attrs.get("name") or node_id)
        attach(node_id, _group_key(file_path))

    for group, members in package_members.items():
        package_roots[group] = sorted(
            (node_id for node_id in members if node_id not in parents),
            key=lambda node_id: _sort_key(raw, node_id),
        )

    groups = sorted(
        package_members,
        key=lambda name: (name == "(root)", name.lower()),
    )
    used_ids: set[str] = set()
    package_ids: dict[str, str] = {}
    for index, group in enumerate(groups):
        package_id = f"package:{_slug(group)}"
        if package_id in used_ids:
            package_id = f"{package_id}-{index}"
        used_ids.add(package_id)
        package_ids[group] = package_id

    root_id = "repository:root"
    while root_id in raw or root_id in package_ids.values():
        root_id += "-root"
    used_ids.add(root_id)

    def group_package(node_id: str) -> str:
        return package_ids[package_of[node_id]]

    def relation_names(node_id: str, direction: str, kind: str) -> list[str]:
        source = outgoing if direction == "out" else incoming
        ids = source.get(node_id, {}).get(kind, [])
        values: list[str] = []
        seen: set[str] = set()
        for target in ids:
            label = _display_name(target, raw.get(target, {}))
            if label in seen:
                continue
            seen.add(label)
            values.append(label)
            if len(values) >= MAX_LINKS:
                break
        return values

    def relation_total(node_id: str, direction: str, kind: str) -> int:
        source = outgoing if direction == "out" else incoming
        return len(source.get(node_id, {}).get(kind, []))

    nodes: list[dict[str, Any]] = []
    counts: Counter[str] = Counter(_kind_of(attrs) for attrs in raw.values())

    if raw:
        nodes.append(
            {
                "id": root_id,
                "kind": "repo",
                "name": repo_name,
                "label": repo_name,
                "qualname": repo_name,
                "file": "",
                "lines": "",
                "signature": "",
                "doc": "",
                "children": [package_ids[group] for group in groups],
                "parent": None,
                "package": None,
                "color": KIND_COLOR["repo"],
                "fill": KIND_FILL["repo"],
                "search": repo_name.lower(),
                "meta": {
                    "packages": len(groups),
                    "files": counts.get("file", 0),
                    "symbols": sum(counts.values()),
                },
            }
        )

    for group in groups:
        package_id = package_ids[group]
        member_ids = package_roots.get(group, [])
        package_label = "root" if group == "(root)" else group
        nodes.append(
            {
                "id": package_id,
                "kind": "package",
                "name": package_label,
                "label": package_label,
                "qualname": package_label,
                "file": "",
                "lines": "",
                "signature": "",
                "doc": "",
                "children": member_ids,
                "parent": root_id if raw else None,
                "package": package_id,
                "color": PALETTE[len(nodes) % len(PALETTE)],
                "fill": KIND_FILL["package"],
                "search": f"{group} package".lower(),
                "meta": {
                    "files": len(package_files[group]),
                    "symbols": package_symbols[group],
                },
            }
        )

    for node_id, attrs in raw.items():
        kind = _kind_of(attrs) or "symbol"
        file_name = _file_name(attrs)
        name = str(attrs.get("name") or _short_id(node_id))
        qualname = str(attrs.get("qualname") or name)
        start = attrs.get("start_line", "?")
        end = attrs.get("end_line", "?")
        lines = f"{start}-{end}" if start != "?" or end != "?" else ""
        signature = _short(str(attrs.get("signature") or "").strip(), 220)
        doc = _short(str(attrs.get("docstring") or "").strip(), 280)
        calls = relation_names(node_id, "out", "CALLS")
        imports = relation_names(node_id, "out", "IMPORTS")
        inherits = relation_names(node_id, "out", "INHERITS")
        called_by = relation_names(node_id, "in", "CALLS")
        relation_bits = " ".join(calls + imports + inherits + called_by)
        label = _basename(file_name) if kind == "file" else name
        search = " ".join(
            [label, qualname, file_name, signature, doc, relation_bits, kind]
        ).lower()
        nodes.append(
            {
                "id": node_id,
                "kind": kind,
                "name": name,
                "label": label or name,
                "qualname": qualname,
                "file": file_name,
                "lines": lines,
                "signature": signature,
                "doc": doc,
                "children": children.get(node_id, []),
                "parent": (
                    group_package(node_id)
                    if node_id not in parents
                    else parents[node_id]
                ),
                "package": group_package(node_id),
                "color": KIND_COLOR.get(kind, "#64748b"),
                "fill": KIND_FILL.get(kind, "#f8fafc"),
                "search": search,
                "calls": calls,
                "imports": imports,
                "inherits": inherits,
                "called_by": called_by,
                "calls_total": relation_total(node_id, "out", "CALLS"),
                "imports_total": relation_total(node_id, "out", "IMPORTS"),
                "inherits_total": relation_total(node_id, "out", "INHERITS"),
                "called_by_total": relation_total(node_id, "in", "CALLS"),
            }
        )

    edge_counts = Counter(edge["kind"] for edge in relation_edges)
    package_aggregate: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for edge in relation_edges:
        source_package = group_package(edge["source"])
        target_package = group_package(edge["target"])
        if source_package != target_package:
            package_aggregate[(source_package, target_package)][edge["kind"]] += 1
    package_edges = [
        {
            "source": source_package,
            "target": target_package,
            "calls": kinds.get("CALLS", 0),
            "imports": kinds.get("IMPORTS", 0),
            "inherits": kinds.get("INHERITS", 0),
            "total": sum(kinds.values()),
        }
        for (source_package, target_package), kinds in sorted(package_aggregate.items())
    ]
    return {
        "repo": repo_name,
        "root": root_id if raw else None,
        "nodes": nodes,
        "edges": relation_edges,
        "package_edges": package_edges,
        "stats": {
            "files": counts.get("file", 0),
            "modules": counts.get("module", 0),
            "classes": counts.get("class", 0),
            "functions": counts.get("function", 0),
            "packages": len(groups),
            "nodes": sum(counts.values()),
            "calls": edge_counts.get("CALLS", 0),
            "imports": edge_counts.get("IMPORTS", 0),
            "inherits": edge_counts.get("INHERITS", 0),
        },
    }


# ---------------------------------------------------------------------------
# page shell


def _css() -> str:
    return """
:root{
  --ink:#0f172a;--muted:#64748b;--line:#dbe3ef;--bg:#f6f8fb;--card:#fff;
  --function:#2563eb;--class:#16a34a;--module:#d97706;--file:#64748b;
  --package:#7c3aed;--calls:#2563eb;--imports:#d97706;--inherits:#16a34a;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;overflow:hidden;background:var(--bg);
  color:var(--ink);font:13px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{flex:0 0 auto;padding:13px 20px 12px;background:var(--card);
  border-bottom:1px solid var(--line);box-shadow:0 1px 8px rgba(15,23,42,.05);z-index:6}
.top{display:flex;gap:20px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
h1{margin:0 0 3px;font-size:18px;letter-spacing:-.01em}
p.lead{margin:0;color:var(--muted);max-width:820px;font-size:12px}
.stats{display:flex;gap:15px;flex-wrap:wrap;align-items:center;color:var(--muted);
  font-size:12px;padding-top:2px}
.stats b{color:var(--ink);font-size:15px;margin-right:2px}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:10px}
.search{position:relative;flex:1 1 280px;max-width:430px}
.search input{width:100%;padding:7px 11px 7px 30px;border:1px solid var(--line);
  border-radius:8px;font:inherit;background:#fff;color:var(--ink);outline:none}
.search input:focus{border-color:#93c5fd;box-shadow:0 0 0 3px rgba(37,99,235,.12)}
.search:before{content:"";position:absolute;left:10px;top:9px;width:10px;height:10px;
  border:2px solid #94a3b8;border-radius:50%}
.search:after{content:"";position:absolute;left:20px;top:19px;width:5px;height:2px;
  background:#94a3b8;transform:rotate(45deg)}
.buttons{display:inline-flex;gap:6px;flex-wrap:wrap}
button{padding:6px 10px;border:1px solid var(--line);border-radius:7px;background:#fff;
  color:#334155;font:inherit;font-size:12px;cursor:pointer;white-space:nowrap}
button:hover{border-color:#94a3b8;background:#f8fafc}
button.primary{background:#0f172a;border-color:#0f172a;color:#fff}
button.primary:hover{background:#1e293b}
.toggles{display:inline-flex;gap:8px;align-items:center;flex-wrap:wrap;color:var(--muted);
  font-size:12px}
.toggle{display:inline-flex;gap:4px;align-items:center;background:#fff;border:1px solid var(--line);
  border-radius:999px;padding:3px 9px;cursor:pointer;user-select:none}
.toggle input{accent-color:#2563eb;margin:0}
.toggle b{color:var(--ink);font-weight:600}
.legend{display:inline-flex;gap:9px;align-items:center;flex-wrap:wrap;color:var(--muted);
  font-size:11px;margin-left:auto}
.legend span{white-space:nowrap}
.legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:3px}
main#stage{position:relative;flex:1 1 auto;min-height:0;overflow:hidden;
  background-color:#fbfcfe;
  background-image:radial-gradient(#dbe3ef 1px,transparent 1px);
  background-size:22px 22px}
svg#graph{display:block;width:100%;height:100%;cursor:grab;touch-action:none;outline:none}
svg#graph.dragging{cursor:grabbing}
svg text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  pointer-events:none;user-select:none}
.package-frame{stroke-width:1.1;stroke-dasharray:5 5}
.edge{fill:none;stroke-linecap:round;stroke-linejoin:round}
.edge.contains{stroke:#cbd5e1;stroke-width:1.35}
.edge.calls{stroke:#2563eb;stroke-width:1.15;stroke-dasharray:5 3;opacity:.52}
.edge.imports{stroke:#d97706;stroke-width:1.15;stroke-dasharray:2 3;opacity:.45}
.edge.inherits{stroke:#16a34a;stroke-width:1.45;opacity:.62}
.edge.package-link{stroke:#7c3aed;stroke-width:1.3;stroke-dasharray:7 5;opacity:.34}
.edge.dim{opacity:.035!important}
.edge.match{opacity:.95!important;stroke-width:2.2}
.edge.hot{opacity:1!important;stroke-width:2.5}
.node{cursor:pointer;outline:none}
.node .box{fill:#fff;stroke:#c9d4e3;stroke-width:1.15;
  filter:drop-shadow(0 1px 1px rgba(15,23,42,.06));transition:stroke .12s,stroke-width .12s}
.node .stripe{border-radius:2px}
.node.repo .box{stroke:#0f172a}
.node.package .box{stroke:#c4b5fd;stroke-width:1.35}
.node.file .box{fill:#f8fafc}
.node.module .box{fill:#fffbeb}
.node.class .box{fill:#f0fdf4}
.node.function .box{fill:#eff6ff}
.node .nm{font-size:11.5px;fill:#0f172a;font-weight:500}
.node.repo .nm{fill:#fff;font-weight:600}
.node .kind{font-size:8.5px;fill:#94a3b8;text-transform:uppercase;letter-spacing:.05em}
.node .toggle-ring{fill:#fff;stroke:#cbd5e1;stroke-width:1.1}
.node .toggle-mark{font-size:12px;fill:#475569;font-weight:700;text-anchor:middle}
.node.expanded .toggle-ring{fill:#0f172a;stroke:#0f172a}
.node.expanded .toggle-mark{fill:#fff}
.node:hover .box{stroke:#0f172a;stroke-width:2}
.node.match .box{stroke:#f59e0b;stroke-width:2.5;
  filter:drop-shadow(0 0 6px rgba(245,158,11,.55))}
.node.selected .box{stroke:#2563eb;stroke-width:2.5}
.node.dim{opacity:.13}
#hint{position:absolute;left:14px;bottom:12px;background:rgba(255,255,255,.92);
  border:1px solid var(--line);border-radius:8px;padding:5px 9px;color:var(--muted);
  font-size:11px;pointer-events:none;box-shadow:0 2px 8px rgba(15,23,42,.06)}
#status{color:var(--muted);font-size:11px;white-space:nowrap}
#tooltip{position:fixed;z-index:30;display:none;max-width:410px;background:#0f172a;
  color:#f8fafc;border-radius:9px;padding:9px 11px;font-size:12px;line-height:1.45;
  box-shadow:0 12px 30px rgba(15,23,42,.32);pointer-events:none}
#tooltip .t-name{font-size:13px;font-weight:700;margin-bottom:2px;word-break:break-word}
#tooltip .t-kind{color:#94a3b8;font-size:10.5px;margin-bottom:4px;word-break:break-word}
#tooltip .t-sig{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;
  color:#bfdbfe;font-size:10.5px;margin-bottom:4px;white-space:pre-wrap;word-break:break-word}
#tooltip .t-doc{color:#cbd5e1;margin-bottom:4px;word-break:break-word}
#tooltip .t-rel{color:#93c5fd;font-size:10.5px;margin-top:2px;word-break:break-word}
#tooltip .t-rel span{color:#e2e8f0}
#empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
  flex-direction:column;gap:6px;color:var(--muted);text-align:center;padding:24px}
#empty b{color:var(--ink);font-size:15px}
@media(max-width:760px){
  header{padding:10px 12px}
  .stats{gap:10px}
  .legend{display:none}
  .search{max-width:none}
  #hint{display:none}
}
""".strip()


def _js() -> str:
    return """
(() => {
'use strict';
const model = JSON.parse(document.getElementById('graph-data').textContent);
const svg = document.getElementById('graph');
const viewport = document.getElementById('viewport');
const stage = document.getElementById('stage');
const tooltip = document.getElementById('tooltip');
const empty = document.getElementById('empty');
const hint = document.getElementById('hint');
const status = document.getElementById('status');
const search = document.getElementById('search');
const rootId = model.root;
const nodesById = new Map(model.nodes.map(node => [node.id, node]));
const state = { tx: 0, ty: 0, scale: 1 };
const edgeOn = { calls: false, imports: false, inherits: true, package: true };
let expanded = new Set();
let layout = null;
let matches = new Set();
let hovered = null;
let hotEdges = [];
let drag = null;
let searchTimer = null;

function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g,
    char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}

function truncate(value, limit) {
  const text = String(value == null ? '' : value);
  return text.length <= limit ? text : text.slice(0, limit - 3) + '...';
}

function svgEl(name, attrs) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', name);
  if (attrs) {
    Object.keys(attrs).forEach(key => {
      if (attrs[key] !== undefined && attrs[key] !== null) {
        element.setAttribute(key, String(attrs[key]));
      }
    });
  }
  return element;
}

function hasChildren(node) {
  return !!(node && node.children && node.children.some(id => nodesById.has(id)));
}

function visibleChildren(id) {
  const node = nodesById.get(id);
  if (!node || !expanded.has(id)) return [];
  return (node.children || []).filter(child => nodesById.has(child));
}

function initialExpanded() {
  const next = new Set();
  if (rootId && nodesById.has(rootId)) next.add(rootId);
  if (model.nodes.length <= 80) {
    model.nodes.forEach(node => {
      if (hasChildren(node)) next.add(node.id);
    });
  }
  return next;
}

function computeLayout() {
  const positions = new Map();
  const active = new Set();
  let cursor = 0;
  let maxDepth = 0;

  function walk(id, depth) {
    if (active.has(id)) return null;
    const node = nodesById.get(id);
    if (!node) return null;
    active.add(id);
    const kids = visibleChildren(id);
    if (node.kind === 'package' && kids.length) cursor += 0.55;
    let y;
    if (!kids.length) {
      y = cursor * 54;
      cursor += 1;
    } else {
      const ys = [];
      for (const kid of kids) {
        const childY = walk(kid, depth + 1);
        if (childY !== null) ys.push(childY);
      }
      if (!ys.length) {
        y = cursor * 54;
        cursor += 1;
      } else {
        y = (ys[0] + ys[ys.length - 1]) / 2;
      }
    }
    positions.set(id, { x: depth * 292, y });
    maxDepth = Math.max(maxDepth, depth);
    if (node.kind === 'package' && kids.length) cursor += 0.55;
    active.delete(id);
    return y;
  }

  if (rootId && nodesById.has(rootId)) walk(rootId, 0);
  let maxY = 0;
  positions.forEach(position => {
    maxY = Math.max(maxY, position.y + 40);
  });
  return {
    positions,
    width: maxDepth * 292 + 236,
    height: Math.max(maxY, 40)
  };
}

function applyView() {
  viewport.setAttribute('transform',
    'translate(' + state.tx.toFixed(2) + ' ' + state.ty.toFixed(2) + ') scale(' +
    state.scale.toFixed(4) + ')');
}

function fit() {
  if (!layout || !layout.positions.size) {
    applyView();
    return;
  }
  const width = Math.max(1, stage.clientWidth);
  const height = Math.max(1, stage.clientHeight);
  const pad = 54;
  const scale = Math.min(
    (width - pad * 2) / Math.max(1, layout.width),
    (height - pad * 2) / Math.max(1, layout.height),
    1.05
  );
  state.scale = clamp(scale || 1, 0.035, 2.5);
  state.tx = (width - layout.width * state.scale) / 2;
  state.ty = (height - layout.height * state.scale) / 2;
  applyView();
}

function centerOn(id) {
  if (!layout || !layout.positions.has(id)) return;
  const point = layout.positions.get(id);
  const width = Math.max(1, stage.clientWidth);
  const height = Math.max(1, stage.clientHeight);
  state.tx = width / 2 - (point.x + 236 / 2) * state.scale;
  state.ty = height / 2 - (point.y + 40 / 2) * state.scale;
  applyView();
}

function edgePoint(cx, cy, tx, ty) {
  const dx = tx - cx;
  const dy = ty - cy;
  if (!dx && !dy) return { x: cx, y: cy };
  const sx = dx ? (236 / 2 + 3) / Math.abs(dx) : Infinity;
  const sy = dy ? (40 / 2 + 3) / Math.abs(dy) : Infinity;
  const scale = Math.min(sx, sy);
  return { x: cx + dx * scale, y: cy + dy * scale };
}

function containsPath(parent, child) {
  const sx = parent.x + 236;
  const sy = parent.y + 20;
  const tx = child.x;
  const ty = child.y + 20;
  const mid = (sx + tx) / 2;
  return 'M' + sx + ',' + sy + ' C' + mid + ',' + sy + ' ' + mid + ',' + ty + ' ' +
    tx + ',' + ty;
}

function relationPath(source, target, bow) {
  const ac = { x: source.x + 118, y: source.y + 20 };
  const bc = { x: target.x + 118, y: target.y + 20 };
  const start = edgePoint(ac.x, ac.y, bc.x, bc.y);
  const end = edgePoint(bc.x, bc.y, ac.x, ac.y);
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const length = Math.hypot(dx, dy) || 1;
  const nx = -dy / length;
  const ny = dx / length;
  const c1x = start.x + dx * 0.25 + nx * bow;
  const c1y = start.y + dy * 0.25 + ny * bow;
  const c2x = start.x + dx * 0.75 + nx * bow;
  const c2y = start.y + dy * 0.75 + ny * bow;
  return 'M' + start.x.toFixed(1) + ',' + start.y.toFixed(1) +
    ' C' + c1x.toFixed(1) + ',' + c1y.toFixed(1) + ' ' +
    c2x.toFixed(1) + ',' + c2y.toFixed(1) + ' ' +
    end.x.toFixed(1) + ',' + end.y.toFixed(1);
}

function addEdge(layer, kind, source, target, path, marker) {
  const edge = svgEl('path', {
    class: 'edge ' + kind,
    d: path,
    'data-source': source,
    'data-target': target,
    'data-kind': kind
  });
  if (marker) edge.setAttribute('marker-end', 'url(#' + marker + ')');
  layer.appendChild(edge);
  return edge;
}

function addPackageEdge(layer, edge, source, target, bow) {
  const path = svgEl('path', {
    class: 'edge package-link',
    d: relationPath(source, target, bow),
    'data-source': edge.source,
    'data-target': edge.target,
    'data-kind': 'package'
  });
  path.setAttribute('marker-end', 'url(#arrow-package)');
  const title = svgEl('title', {});
  const bits = [];
  if (edge.calls) bits.push(edge.calls + ' calls');
  if (edge.imports) bits.push(edge.imports + ' imports');
  if (edge.inherits) bits.push(edge.inherits + ' inherits');
  title.textContent = edge.source + ' → ' + edge.target + '\\n' + bits.join(' · ');
  path.appendChild(title);
  layer.appendChild(path);
}

function nodeTitle(node) {
  const bits = [node.qualname || node.label || node.name];
  if (node.file) bits.push(node.file + (node.lines ? ':' + node.lines : ''));
  if (node.signature) bits.push(node.signature);
  return bits.join('\\n');
}

function addNode(layer, id, point) {
  const node = nodesById.get(id);
  const branch = hasChildren(node);
  const isOpen = expanded.has(id);
  const group = svgEl('g', {
    class: 'node ' + node.kind + (isOpen ? ' expanded' : ''),
    'data-id': id,
    transform: 'translate(' + point.x.toFixed(1) + ',' + point.y.toFixed(1) + ')',
    tabindex: '0',
    role: 'button',
    'aria-label': node.kind + ': ' + (node.qualname || node.label)
  });
  group.appendChild(svgEl('rect', {
    class: 'box',
    width: 236,
    height: 40,
    rx: 9
  }));
  group.appendChild(svgEl('rect', {
    class: 'stripe',
    x: 1,
    y: 5,
    width: 4,
    height: 30,
    rx: 2,
    fill: node.color
  }));
  const label = svgEl('text', { class: 'nm', x: 13, y: 24 });
  label.textContent = truncate(node.label || node.name, node.kind === 'package' ? 27 : 29);
  group.appendChild(label);
  if (node.kind === 'package') {
    const count = node.meta && node.meta.files != null ? node.meta.files : (node.children || []).length;
    const badge = svgEl('text', {
      class: 'kind',
      x: branch ? 206 : 222,
      y: 24,
      'text-anchor': 'end'
    });
    badge.textContent = count + 'f';
    group.appendChild(badge);
  }
  if (branch) {
    group.appendChild(svgEl('circle', {
      class: 'toggle-ring',
      cx: 222,
      cy: 20,
      r: 8
    }));
    const mark = svgEl('text', { class: 'toggle-mark', x: 222, y: 24 });
    mark.textContent = isOpen ? '\\u2212' : '+';
    group.appendChild(mark);
  }
  group.appendChild(svgEl('title', {})).textContent = nodeTitle(node);
  layer.appendChild(group);
}

function render(options) {
  const opts = options || {};
  layout = computeLayout();
  viewport.textContent = '';
  const defs = svgEl('defs');
  [['calls', '#2563eb'], ['imports', '#d97706'], ['inherits', '#16a34a'],
    ['package', '#7c3aed']].forEach(item => {
    const marker = svgEl('marker', {
      id: 'arrow-' + item[0],
      viewBox: '0 0 10 10',
      refX: '9',
      refY: '5',
      markerWidth: '7',
      markerHeight: '7',
      orient: 'auto-start-reverse'
    });
    marker.appendChild(svgEl('path', {
      d: 'M0,0 L10,5 L0,10 z',
      fill: item[1]
    }));
    defs.appendChild(marker);
  });
  viewport.appendChild(defs);

  const frames = svgEl('g', { class: 'frames' });
  const edges = svgEl('g', { class: 'edges' });
  const nodes = svgEl('g', { class: 'nodes' });
  viewport.appendChild(frames);
  viewport.appendChild(edges);
  viewport.appendChild(nodes);

  const boxes = new Map();
  layout.positions.forEach((point, id) => {
    const node = nodesById.get(id);
    if (!node || !node.package) return;
    let box = boxes.get(node.package);
    if (!box) {
      box = { minX: point.x, minY: point.y, maxX: point.x + 236, maxY: point.y + 40 };
      boxes.set(node.package, box);
    } else {
      box.minX = Math.min(box.minX, point.x);
      box.minY = Math.min(box.minY, point.y);
      box.maxX = Math.max(box.maxX, point.x + 236);
      box.maxY = Math.max(box.maxY, point.y + 40);
    }
  });
  boxes.forEach((box, packageId) => {
    const packageNode = nodesById.get(packageId);
    if (!packageNode) return;
    const frame = svgEl('rect', {
      class: 'package-frame',
      x: box.minX - 17,
      y: box.minY - 17,
      width: box.maxX - box.minX + 34,
      height: box.maxY - box.minY + 34,
      rx: 13
    });
    frame.setAttribute('style', 'fill:' + packageNode.color +
      ';fill-opacity:.045;stroke:' + packageNode.color + ';stroke-opacity:.25');
    frames.appendChild(frame);
  });

  if (edgeOn.package) (model.package_edges || []).forEach((edge, index) => {
    const source = layout.positions.get(edge.source);
    const target = layout.positions.get(edge.target);
    if (!source || !target) return;
    if (expanded.has(edge.source) || expanded.has(edge.target)) return;
    const bow = (28 + Math.min(56, edge.total * 4)) * (index % 2 ? -1 : 1);
    addPackageEdge(edges, edge, source, target, bow);
  });

  layout.positions.forEach((point, id) => {
    for (const child of visibleChildren(id)) {
      const childPoint = layout.positions.get(child);
      if (childPoint) {
        addEdge(edges, 'contains', id, child, containsPath(point, childPoint), null);
      }
    }
  });

  let bow = 18;
  ['calls', 'imports', 'inherits'].forEach(kind => {
    if (edgeOn[kind]) {
      model.edges.forEach(edge => {
        if (edge.kind.toLowerCase() !== kind) return;
        const source = layout.positions.get(edge.source);
        const target = layout.positions.get(edge.target);
        if (!source || !target) return;
        addEdge(edges, kind, edge.source, edge.target,
          relationPath(source, target, bow), 'arrow-' + kind);
        bow = bow > 0 ? -bow - 4 : Math.abs(bow) + 4;
      });
    }
  });

  layout.positions.forEach((point, id) => addNode(nodes, id, point));

  if (empty) empty.hidden = model.nodes.length > 0;
  if (hint) hint.hidden = model.nodes.length === 0;
  applyMatches();
  updateStatus();
  applyView();
  if (opts.fitView) requestAnimationFrame(fit);
  if (opts.center) centerOn(opts.center);
}

function tooltipHTML(node) {
  let html = '<div class="t-name">' + esc(node.qualname || node.label || node.name) + '</div>' +
    '<div class="t-kind">' + esc(node.kind) +
    (node.file ? ' · ' + esc(node.file) + (node.lines ? ':' + esc(node.lines) : '') : '') +
    '</div>';
  if (node.meta) {
    const meta = [];
    if (node.meta.files != null) meta.push(node.meta.files + ' files');
    if (node.meta.symbols != null) meta.push(node.meta.symbols + ' symbols');
    if (node.meta.packages != null) meta.push(node.meta.packages + ' packages');
    if (meta.length) html += '<div class="t-kind">' + esc(meta.join(' · ')) + '</div>';
  }
  if (node.signature) html += '<div class="t-sig">' + esc(node.signature) + '</div>';
  if (node.doc) html += '<div class="t-doc">' + esc(node.doc) + '</div>';
  const rel = (label, values, total) => {
    if (!values || !values.length) return '';
    const more = total && total > values.length ? ' +' + (total - values.length) : '';
    return '<div class="t-rel">' + label + ' <span>' + esc(values.join(', ')) + more + '</span></div>';
  };
  html += rel('calls', node.calls, node.calls_total);
  html += rel('called by', node.called_by, node.called_by_total);
  html += rel('imports', node.imports, node.imports_total);
  html += rel('inherits', node.inherits, node.inherits_total);
  return html;
}

function clearHot() {
  hotEdges.forEach(edge => edge.classList.remove('hot'));
  hotEdges = [];
}

function hideTooltip() {
  tooltip.style.display = 'none';
  clearHot();
  hovered = null;
}

function showTooltip(node, event) {
  tooltip.innerHTML = tooltipHTML(node);
  tooltip.style.display = 'block';
  const pad = 16;
  let x = event.clientX + pad;
  let y = event.clientY + pad;
  if (x + tooltip.offsetWidth > window.innerWidth - 8) x = event.clientX - tooltip.offsetWidth - pad;
  if (y + tooltip.offsetHeight > window.innerHeight - 8) y = event.clientY - tooltip.offsetHeight - pad;
  tooltip.style.left = Math.max(6, x) + 'px';
  tooltip.style.top = Math.max(6, y) + 'px';
}

function applyMatches() {
  const query = search ? search.value.trim() : '';
  const active = !!query && matches.size > 0;
  viewport.querySelectorAll('.node').forEach(element => {
    const hit = matches.has(element.dataset.id);
    element.classList.toggle('match', active && hit);
    element.classList.toggle('dim', active && !hit);
  });
  viewport.querySelectorAll('.edge').forEach(element => {
    const hit = matches.has(element.dataset.source) || matches.has(element.dataset.target);
    element.classList.toggle('match', active && hit);
    element.classList.toggle('dim', active && !hit);
  });
}

function updateStatus() {
  if (!status) return;
  const visible = layout ? layout.positions.size : 0;
  let text = visible + ' / ' + model.nodes.length + ' nodes visible';
  if (search && search.value.trim()) {
    text += matches.size ? ' · ' + matches.size + ' matches' : ' · no matches';
  }
  status.textContent = text;
}

svg.addEventListener('click', event => {
  const element = event.target.closest ? event.target.closest('.node') : null;
  if (!element) return;
  const node = nodesById.get(element.dataset.id);
  if (!node) return;
  if (hasChildren(node)) {
    if (expanded.has(node.id)) expanded.delete(node.id);
    else expanded.add(node.id);
    render();
  } else {
    centerOn(node.id);
  }
});

svg.addEventListener('keydown', event => {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  const element = event.target.closest ? event.target.closest('.node') : null;
  if (!element) return;
  event.preventDefault();
  const node = nodesById.get(element.dataset.id);
  if (!node) return;
  if (hasChildren(node)) {
    if (expanded.has(node.id)) expanded.delete(node.id);
    else expanded.add(node.id);
    render();
  } else {
    centerOn(node.id);
  }
});

svg.addEventListener('mousemove', event => {
  const element = event.target.closest ? event.target.closest('.node') : null;
  if (!element) {
    hideTooltip();
    return;
  }
  const id = element.dataset.id;
  const node = nodesById.get(id);
  if (!node) return;
  if (id !== hovered) {
    clearHot();
    hovered = id;
    viewport.querySelectorAll('.edge').forEach(edge => {
      if (edge.dataset.source === id || edge.dataset.target === id) {
        edge.classList.add('hot');
        hotEdges.push(edge);
      }
    });
  }
  showTooltip(node, event);
});

svg.addEventListener('mouseleave', hideTooltip);

svg.addEventListener('pointerdown', event => {
  if (event.button !== 0) return;
  if (event.target.closest && event.target.closest('.node')) return;
  drag = { x: event.clientX, y: event.clientY, tx: state.tx, ty: state.ty };
  svg.classList.add('dragging');
  hideTooltip();
});

window.addEventListener('pointermove', event => {
  if (!drag) return;
  state.tx = drag.tx + event.clientX - drag.x;
  state.ty = drag.ty + event.clientY - drag.y;
  applyView();
});

window.addEventListener('pointerup', () => {
  if (!drag) return;
  drag = null;
  svg.classList.remove('dragging');
});

svg.addEventListener('wheel', event => {
  event.preventDefault();
  const rect = svg.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;
  const worldX = (px - state.tx) / state.scale;
  const worldY = (py - state.ty) / state.scale;
  const factor = Math.exp(-event.deltaY * 0.0014);
  const next = clamp(state.scale * factor, 0.035, 3);
  state.tx = px - worldX * next;
  state.ty = py - worldY * next;
  state.scale = next;
  applyView();
}, { passive: false });

svg.addEventListener('dblclick', event => {
  if (event.target.closest && event.target.closest('.node')) return;
  fit();
});

function zoomBy(factor) {
  const width = Math.max(1, stage.clientWidth);
  const height = Math.max(1, stage.clientHeight);
  const cx = width / 2;
  const cy = height / 2;
  const worldX = (cx - state.tx) / state.scale;
  const worldY = (cy - state.ty) / state.scale;
  const next = clamp(state.scale * factor, 0.035, 3);
  state.tx = cx - worldX * next;
  state.ty = cy - worldY * next;
  state.scale = next;
  applyView();
}

function runSearch() {
  if (!search) return;
  const query = search.value.trim().toLowerCase();
  matches = new Set();
  if (!query) {
    render();
    return;
  }
  model.nodes.forEach(node => {
    if ((node.search || '').includes(query)) matches.add(node.id);
  });
  matches.forEach(id => {
    let parent = nodesById.get(id) ? nodesById.get(id).parent : null;
    while (parent) {
      expanded.add(parent);
      const parentNode = nodesById.get(parent);
      parent = parentNode ? parentNode.parent : null;
    }
  });
  render();
  if (matches.size) {
    const first = matches.values().next().value;
    if (layout.positions.has(first)) {
      if (state.scale < 0.55) state.scale = 0.65;
      centerOn(first);
    }
  }
}

if (search) {
  search.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearch, 130);
  });
  search.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      search.value = '';
      matches = new Set();
      render();
    }
  });
}

document.querySelectorAll('input[data-edge]').forEach(input => {
  const kind = input.dataset.edge;
  edgeOn[kind] = !!input.checked;
  input.addEventListener('change', () => {
    edgeOn[kind] = !!input.checked;
    render();
  });
});

const expandAll = document.getElementById('expand-all');
if (expandAll) expandAll.onclick = () => {
  expanded = new Set(model.nodes.filter(hasChildren).map(node => node.id));
  render({ fitView: true });
};

const collapseAll = document.getElementById('collapse-all');
if (collapseAll) collapseAll.onclick = () => {
  expanded = new Set(rootId ? [rootId] : []);
  render({ fitView: true });
};

const reset = document.getElementById('reset');
if (reset) reset.onclick = () => {
  expanded = initialExpanded();
  matches = new Set();
  if (search) search.value = '';
  render({ fitView: true });
};

const fitButton = document.getElementById('fit');
if (fitButton) fitButton.onclick = fit;

const zoomIn = document.getElementById('zoom-in');
if (zoomIn) zoomIn.onclick = () => zoomBy(1.2);

const zoomOut = document.getElementById('zoom-out');
if (zoomOut) zoomOut.onclick = () => zoomBy(1 / 1.2);

expanded = initialExpanded();
render({ fitView: true });
window.addEventListener('resize', () => fit());
})();
""".strip()


def render_graph(store: Any, out_html: Path) -> Path:
    """Write one self-contained interactive graph page and return its path."""

    out_html = Path(out_html)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    graph = getattr(store, "graph", None)
    if graph is None:
        graph = __import__("networkx").DiGraph()
    repo = str(
        getattr(store, "repo_name", "")
        or graph.graph.get("repo")
        or Path(getattr(store, "repo_path", ".")).name
        or "repository"
    )
    model = _build_model(graph, repo)
    stats = model["stats"]

    stats_html = (
        "<div class='stats'>"
        f"<span><b>{stats['packages']}</b> packages</span>"
        f"<span><b>{stats['files']}</b> files</span>"
        f"<span><b>{stats['modules']}</b> modules</span>"
        f"<span><b>{stats['classes']}</b> classes</span>"
        f"<span><b>{stats['functions']}</b> functions</span>"
        f"<span><b>{stats['calls']}</b> calls</span>"
        f"<span><b>{stats['imports']}</b> imports</span>"
        "</div>"
    )

    payload = json.dumps(model, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Code graph · {_esc(_short(repo, 80))}</title>
<style>{_css()}</style></head><body>
<header>
<div class="top">
<div>
<h1>Code graph · {_esc(_short(repo, 80))}</h1>
<p class="lead">One connected graph: packages contain files, files contain modules,
and modules contain classes and functions. Click any branch node to expand or
collapse it, drag to pan, scroll to zoom, or search to open every match and its
ancestors. Hover a node for its location, signature, calls, imports and
inheritance; Expand all reveals the complete graph.</p>
</div>
{stats_html}
</div>
<div class="toolbar">
<div class="search"><input id="search" type="search" autocomplete="off"
placeholder="Search symbols, files, signatures..." aria-label="Search the graph"></div>
<div class="buttons">
<button id="expand-all" class="primary" type="button">Expand all</button>
<button id="collapse-all" type="button">Collapse all</button>
<button id="reset" type="button">Reset view</button>
<button id="fit" type="button">Fit</button>
<button id="zoom-out" type="button" aria-label="Zoom out">−</button>
<button id="zoom-in" type="button" aria-label="Zoom in">+</button>
<span id="status"></span>
</div>
<div class="toggles">
<label class="toggle"><input type="checkbox" data-edge="calls"> calls <b>{stats['calls']}</b></label>
<label class="toggle"><input type="checkbox" data-edge="imports"> imports <b>{stats['imports']}</b></label>
<label class="toggle"><input type="checkbox" data-edge="inherits" checked> inherits <b>{stats['inherits']}</b></label>
<label class="toggle"><input type="checkbox" data-edge="package" checked> package links</label>
</div>
<div class="legend">
<span><i style="background:#0f172a"></i>repository</span>
<span><i style="background:#7c3aed"></i>package</span>
<span><i style="background:#64748b"></i>file</span>
<span><i style="background:#d97706"></i>module</span>
<span><i style="background:#16a34a"></i>class</span>
<span><i style="background:#2563eb"></i>function</span>
</div>
</div>
</header>
<main id="stage">
<svg id="graph" role="img" aria-label="Interactive code graph for {_esc(_short(repo, 80))}">
<g id="viewport"></g>
</svg>
<div id="hint">Drag to pan · Wheel to zoom · Click a node to expand or collapse · Double-click to fit</div>
<div id="empty" hidden><b>No code nodes were found.</b><span>The graph will appear here after a successful scan.</span></div>
<div id="tooltip"></div>
</main>
<script id="graph-data" type="application/json">{payload}</script>
<script>{_js()}</script>
</body></html>
"""
    out_html.write_text(document, encoding="utf-8")
    return out_html
