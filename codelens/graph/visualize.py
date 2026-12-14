"""Render a repository graph as a self-contained interactive HTML page.

This keeps the original Pyvis/vis-network renderer, but replaces the drifting
force layout with a deterministic, in-place expandable tree:

* every package card stays visible at the top;
* expanding a package grows its file cards underneath it, in place;
* expanding a file grows its classes, module and functions underneath it;
* expanding a class or module reveals its members in wrapped columns.

Children are grouped directly under their parent with generous spacing, so the
graph grows outward in a tidy, readable way instead of replacing the view or
turning into a hairball.  Calls, imports and inheritance are opt-in and can be
filtered per kind.  Everything is placed on explicit coordinates, so nothing
drifts.  The page runs entirely offline: vis-network is inlined by Pyvis, and
no CDN asset is loaded.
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
    "file": "#8b93a5",
}
NODE_SHAPES: dict[str, str] = {
    "function": "dot",
    "class": "hexagon",
    "module": "box",
    "file": "box",
}
NODE_SIZES: dict[str, int] = {
    "function": 10,
    "class": 13,
    "module": 15,
    "file": 17,
}
NODE_FONTS: dict[str, str] = {
    "function": "#dbe8ff",
    "class": "#ffffff",
    "module": "#ffffff",
    "file": "#ffffff",
}
EDGE_COLORS: dict[str, str] = {
    "CONTAINS": "#4b5568",
    "IMPORTS": "#f0b45c",
    "CALLS": "#6ea8ff",
    "INHERITS": "#5fd18a",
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


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _basename(value: Any) -> str:
    text = str(value or "").replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1] if text else ""


def _unique_file_labels(paths: list[str]) -> dict[str, str]:
    """Shortest path suffix that identifies each file inside its package."""

    parts = {path: path.split("/") for path in paths}
    labels: dict[str, str] = {}
    for path in paths:
        segments = parts[path]
        for depth in range(1, len(segments) + 1):
            candidate = "/".join(segments[-depth:])
            matches = sum(
                1
                for other in paths
                if "/".join(parts[other][-depth:]) == candidate
            )
            if matches == 1:
                labels[path] = candidate
                break
        else:
            labels[path] = path
    return labels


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
    """A short, human label: names on their own, calls with parentheses."""

    kind = _kind_of(attrs)
    if kind == "file":
        return _short(_basename(attrs.get("file") or attrs.get("name") or node_id), 30)
    if kind == "module":
        name = str(attrs.get("name") or _display_name(node_id, attrs))
        return _short(name.rsplit(".", 1)[-1] or name, 30)
    if kind == "class":
        return _short(attrs.get("name") or attrs.get("qualname") or node_id, 30)
    if kind == "function":
        name = str(attrs.get("name") or attrs.get("qualname") or node_id)
        return _short(name if name.endswith(")") else name + "()", 30)
    return _short(_display_name(node_id, attrs), 32)


def _meta_package_id(package: str) -> str:
    return f"meta:pkg:{package}"


def _meta_file_id(path: str) -> str:
    return f"meta:file:{path}"


def _meta_tree_edge(parent: str, child: str) -> str:
    return f"meta:tree:{parent}->{child}"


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


def _build_tree(
    raw: dict[str, dict[str, Any]],
    graph: Any,
    packages: dict[str, dict[str, Any]],
    repo: str,
) -> dict[str, Any]:
    """Turn the flat graph into an explicit package -> file -> symbol tree.

    The page never guesses the hierarchy in JavaScript: every level, label and
    child is precomputed here so expansion is deterministic and each branch can
    be laid out on a tidy grid next to its parent.
    """

    children: dict[str, list[str]] = defaultdict(list)
    for source, target, attrs in graph.edges(data=True):
        if _edge_kind(attrs or {}) != "CONTAINS":
            continue
        source, target = str(source), str(target)
        if source in raw and target in raw:
            children[source].append(target)

    def start_line(node_id: str) -> int:
        return int(raw[node_id].get("start_line", 0) or 0)

    def symbol(node_id: str, kind: str, with_methods: bool = False) -> dict[str, Any]:
        attrs = raw[node_id]
        name = str(attrs.get("name") or _display_name(node_id, attrs)).strip()
        label = name if kind != "function" or name.endswith(")") else name + "()"
        payload: dict[str, Any] = {
            "id": node_id,
            "kind": kind,
            "label": _short(label, 34),
            "name": name,
            "line": start_line(node_id),
        }
        if with_methods:
            methods = [
                symbol(child, "function")
                for child in sorted(children.get(node_id, []), key=start_line)
                if _kind_of(raw.get(child, {})) == "function"
            ]
            payload["methods"] = methods
        return payload

    def file_path(attrs: dict[str, Any]) -> str:
        return str(attrs.get("file") or "").replace("\\", "/")

    packages_payload: list[dict[str, Any]] = []
    for name, entry in sorted(packages.items(), key=lambda item: (item[0] == "(root)", item[0])):
        paths = sorted(str(path).replace("\\", "/") for path in entry["files"] if path)
        file_labels = _unique_file_labels(paths)
        files_payload: list[dict[str, Any]] = []
        for path in paths:
            file_node_id = next(
                (node_id for node_id, attrs in raw.items()
                 if file_path(attrs) == path and _kind_of(attrs) == "file"),
                None,
            )
            module_ids = sorted(
                (node_id for node_id, attrs in raw.items()
                 if file_path(attrs) == path and _kind_of(attrs) == "module"),
                key=start_line,
            )
            module_id = module_ids[0] if module_ids else None
            classes = sorted(
                (
                    symbol(node_id, "class", with_methods=True)
                    for node_id, attrs in raw.items()
                    if file_path(attrs) == path and _kind_of(attrs) == "class"
                ),
                key=lambda item: (item["line"], item["label"]),
            )
            module_functions = []
            if module_id:
                module_functions = [
                    symbol(child, "function")
                    for child in sorted(children.get(module_id, []), key=start_line)
                    if _kind_of(raw.get(child, {})) == "function"
                ]
            covered = {method["id"] for item in classes for method in item.get("methods", [])}
            covered.update(function["id"] for function in module_functions)
            for node_id, attrs in raw.items():
                if file_path(attrs) == path and _kind_of(attrs) == "function":
                    if node_id not in covered:
                        module_functions.append(symbol(node_id, "function"))
            module_functions.sort(key=lambda item: (item["line"], item["label"]))
            method_total = sum(len(item.get("methods", [])) for item in classes)
            symbol_total = len(classes) + method_total + len(module_functions)
            label = file_labels.get(path, _basename(path))
            module_payload = None
            if module_id:
                module_name = str(raw[module_id].get("name") or "module")
                module_payload = {
                    "id": module_id,
                    "label": _short(module_name.rsplit(".", 1)[-1] or "module", 30),
                    "line": start_line(module_id),
                }
            files_payload.append(
                {
                    "id": _meta_file_id(path),
                    "path": path,
                    "label": _short(label, 36),
                    "package": name,
                    "folder": path.rsplit("/", 1)[0] if "/" in path else "",
                    "node_id": file_node_id,
                    "module": module_payload,
                    "classes": classes,
                    "functions": module_functions,
                    "count": symbol_total,
                    "class_count": len(classes),
                    "method_count": method_total,
                    "function_count": len(module_functions),
                }
            )
        packages_payload.append(
            {
                "id": _meta_package_id(name),
                "name": name,
                "label": "root" if name == "(root)" else name,
                "color": entry["color"],
                "files": files_payload,
                "file_count": len(files_payload),
                "node_count": entry["nodes"],
                "symbol_count": sum(item["count"] for item in files_payload),
                "class_count": sum(item["class_count"] for item in files_payload),
                "function_count": sum(item["function_count"] + item["method_count"] for item in files_payload),
            }
        )
    return {"repo": repo, "packages": packages_payload}


def _aggregate_relations(
    raw: dict[str, dict[str, Any]], graph: Any
) -> dict[str, list[dict[str, Any]]]:
    """Aggregate real relations between packages and between files.

    The page keeps these edges hidden until the reader asks for them, so the
    default view is pure hierarchy rather than a hairball.  When both ends of a
    relation are expanded the page switches to the finer file/symbol edge, so
    the same relation is never drawn twice.
    """

    package_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    file_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for source, target, attrs in graph.edges(data=True):
        kind = _edge_kind(attrs or {})
        if kind not in {"CALLS", "IMPORTS", "INHERITS"}:
            continue
        source, target = str(source), str(target)
        if source not in raw or target not in raw:
            continue
        source_file = str(raw[source].get("file") or "").replace("\\", "/")
        target_file = str(raw[target].get("file") or "").replace("\\", "/")
        source_pkg = _group_key(source_file or raw[source].get("name"))
        target_pkg = _group_key(target_file or raw[target].get("name"))
        if source_pkg != target_pkg:
            package_counts[(_meta_package_id(source_pkg), _meta_package_id(target_pkg))][kind] += 1
        if source_file and target_file and source_file != target_file:
            file_counts[(_meta_file_id(source_file), _meta_file_id(target_file))][kind] += 1

    def payload(counts: dict[tuple[str, str], Counter[str]], level: str) -> list[dict[str, Any]]:
        rows = []
        for (source, target), kinds in counts.items():
            total = sum(kinds.values())
            rows.append(
                {
                    "id": f"meta:rel:{level}:{source}->{target}",
                    "source": source,
                    "target": target,
                    "kind": "REL",
                    "rel_kind": kinds.most_common(1)[0][0],
                    "count": total,
                    "kinds": dict(kinds),
                }
            )
        rows.sort(key=lambda row: (-row["count"], row["id"]))
        return rows[:80]

    return {"packages": payload(package_counts, "package"), "files": payload(file_counts, "file")}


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
        "tree": _build_tree(raw, graph, packages, repo_name),
        "relations": _aggregate_relations(raw, graph),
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
            # Every position is computed by the page.  Physics is disabled for
            # good: a fixed tree layout cannot drift or turn into spaghetti.
            "layout": {"improvedLayout": False, "randomSeed": 13},
            "physics": {"enabled": False},
            "interaction": {
                "hover": True,
                "hoverConnectedEdges": True,
                "tooltipDelay": 140,
                "navigationButtons": False,
                "keyboard": {"enabled": True, "bindToWindow": False},
                "multiselect": False,
                "zoomView": True,
                "dragView": True,
            },
            "nodes": {
                "borderWidth": 1.5,
                "borderWidthSelected": 3,
                "shapeProperties": {"borderRadius": 10, "interpolation": True},
                "font": {
                    "size": 12,
                    "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                    "color": "#e6e8ee",
                    "strokeWidth": 0,
                },
                "shadow": {"enabled": True, "size": 4, "x": 0, "y": 2, "color": "rgba(0,0,0,.24)"},
            },
            "edges": {
                "arrows": {"to": {"enabled": True, "scaleFactor": 0.5}},
                "smooth": {"enabled": True, "type": "continuous", "roundness": 0.12},
                "selectionWidth": 1.8,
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
        f"<span style='color:#a0a8b8'>{_esc(kind)}"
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
    if kind in ("class", "module"):
        parts.append("<i>Click to show or hide its members</i>")
    return "<br>".join(parts)


def _build_network(model: dict[str, Any]) -> Network:
    net = Network(
        height="100%",
        width="100%",
        directed=True,
        notebook=False,
        cdn_resources="in_line",
        bgcolor="#0f1117",
        font_color="#e6e8ee",
    )
    net.set_options(_options())

    package_colors = {item["id"]: item["color"] for item in model["packages"]}
    package_index = {item["id"]: item for item in model["packages"]}
    # Real symbols stay in the data set from the first frame (so search and
    # tooltips always work) but are hidden until a file is opened.
    for node in model["nodes"]:
        kind = node["kind"]
        border = package_colors.get(node["package"], NODE_BORDERS.get(kind, "#6b7280"))
        base = node["color"]
        if kind == "function":
            background, font_color, border_color, shape = "#1a2740", "#dbe8ff", "#6ea8ff", "box"
        elif kind == "class":
            background, font_color, border_color, shape = "#163026", "#d7f5e5", "#5fd18a", "hexagon"
        elif kind == "module":
            background, font_color, border_color, shape = "#2f2615", "#f7e7c2", "#f0b45c", "box"
        else:
            background, font_color, border_color, shape = "#23293a", "#f0f2f7", border, "box"
        extra: dict[str, Any] = {}
        if kind == "function":
            extra["widthConstraint"] = {"maximum": 165}
        net.add_node(
            node["id"],
            label=node["label"],
            title=_node_title(node),
            shape=shape,
            margin={"file": 9, "module": 8, "class": 9}.get(kind, 7),
            shapeProperties={"borderRadius": 18 if kind == "function" else 8},
            **extra,
            font={
                "color": font_color,
                "size": 12,
                "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                "strokeWidth": 0,
            },
            color={
                "background": background,
                "border": border_color,
                "highlight": {"background": "#2a3558", "border": "#c7d2fe"},
                "hover": {"background": "#27304a", "border": "#c7d2fe"},
            },
            hidden=True,
            meta=False,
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

    # Group nodes give every level a meaningful card instead of a bare dot.
    for package in model["tree"]["packages"]:
        color = package["color"]
        package_meta = package_index.get(package["name"], {})
        net.add_node(
            package["id"],
            label=(
                f"{package['label']}\n"
                f"{_plural(package['file_count'], 'file')} · "
                f"{_plural(package['symbol_count'], 'symbol')}"
            ),
            title=(
                f"<b>{_esc(package['label'])}</b><br>"
                f"{_plural(package['file_count'], 'file')} · "
                f"{_plural(package['symbol_count'], 'symbol')}<br>"
                f"{_plural(package['class_count'], 'class', 'classes')} · "
                f"{_plural(package['function_count'], 'function')}"
                "<br><i>Click to expand this package in place</i>"
            ),
            shape="box",
            shapeProperties={"borderRadius": 12},
            font={
                "color": "#f0f2f7",
                "size": 14,
                "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                "strokeWidth": 0,
            },
            color={
                "background": "#1b2030",
                "border": color,
                "highlight": {"background": "#27304a", "border": "#c7d2fe"},
                "hover": {"background": "#232a3d", "border": "#c7d2fe"},
            },
            borderWidth=3,
            borderWidthSelected=4,
            margin=16,
            widthConstraint={"minimum": 178, "maximum": 232},
            shadow={"enabled": True, "size": 10, "x": 0, "y": 4, "color": "rgba(0,0,0,.28)"},
            hidden=True,
            meta=True,
            kind="package",
            package=package["name"],
            nodes=package_meta.get("nodes", package["node_count"]),
        )
        for file in package["files"]:
            net.add_node(
                file["id"],
                label=f"{file['label']}\n{_plural(file['count'], 'symbol')}",
                title=(
                    f"<b>{_esc(file['label'])}</b><br>"
                    f"<span style='color:#a0a8b8'>{_esc(file['path'])}</span><br>"
                    f"{_plural(file['class_count'], 'class', 'classes')} · "
                    f"{_plural(file['method_count'], 'method')} · "
                    f"{_plural(file['function_count'], 'function')}"
                    "<br><i>Click to expand this file in place</i>"
                ),
                shape="box",
                shapeProperties={"borderRadius": 10},
                font={
                    "color": "#e6e8ee",
                    "size": 12.5,
                    "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                    "strokeWidth": 0,
                },
                color={
                    "background": "#23293a",
                    "border": color,
                    "highlight": {"background": "#2a3558", "border": "#c7d2fe"},
                    "hover": {"background": "#27304a", "border": "#c7d2fe"},
                },
                borderWidth=1.6,
                borderWidthSelected=3,
                margin=10,
                widthConstraint={"minimum": 158, "maximum": 216},
                shadow={"enabled": True, "size": 6, "x": 0, "y": 2, "color": "rgba(0,0,0,.24)"},
                hidden=True,
                meta=True,
                kind="file",
                package=package["name"],
                file=file["path"],
            )
            # Tree edges grow the hierarchy in place: package -> file,
            # file -> class/module, class/module -> member.
            net.add_edge(
                package["id"],
                file["id"],
                id=_meta_tree_edge(package["id"], file["id"]),
                kind="TREE",
                hidden=True,
                width=1.6,
                color={"color": "#4b5568", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                arrows={"to": {"enabled": False}},
                smooth={"enabled": True, "type": "continuous", "roundness": 0.08},
            )
            for item in file["classes"]:
                net.add_edge(
                    file["id"],
                    item["id"],
                    id=_meta_tree_edge(file["id"], item["id"]),
                    kind="TREE",
                    hidden=True,
                    width=1.4,
                    color={"color": "#4b5568", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                    arrows={"to": {"enabled": False}},
                    smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                )
                for method in item.get("methods", []):
                    net.add_edge(
                        item["id"],
                        method["id"],
                        id=_meta_tree_edge(item["id"], method["id"]),
                        kind="TREE",
                        hidden=True,
                        width=1.2,
                        color={"color": "#3f4758", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                        arrows={"to": {"enabled": False}},
                        smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                    )
            if file["module"] and file["functions"]:
                module_id = file["module"]["id"]
                net.add_edge(
                    file["id"],
                    module_id,
                    id=_meta_tree_edge(file["id"], module_id),
                    kind="TREE",
                    hidden=True,
                    width=1.4,
                    color={"color": "#4b5568", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                    arrows={"to": {"enabled": False}},
                    smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                )
                for function in file["functions"]:
                    net.add_edge(
                        module_id,
                        function["id"],
                        id=_meta_tree_edge(module_id, function["id"]),
                        kind="TREE",
                        hidden=True,
                        width=1.2,
                        color={"color": "#3f4758", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                        arrows={"to": {"enabled": False}},
                        smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                    )
            elif file["functions"]:
                # No module node: functions hang directly off the file card.
                for function in file["functions"]:
                    net.add_edge(
                        file["id"],
                        function["id"],
                        id=_meta_tree_edge(file["id"], function["id"]),
                        kind="TREE",
                        hidden=True,
                        width=1.2,
                        color={"color": "#3f4758", "highlight": "#9aa8ff", "hover": "#7c8cff"},
                        arrows={"to": {"enabled": False}},
                        smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                    )

    # Aggregated architecture edges, hidden until relations are enabled.
    for level in ("packages", "files"):
        for relation in model["relations"][level]:
            kind = relation["rel_kind"]
            color = EDGE_COLORS.get(kind, _DEFAULT_EDGE_COLOR)
            net.add_edge(
                relation["source"],
                relation["target"],
                id=relation["id"],
                kind="REL",
                rel_kind=kind,
                hidden=True,
                width=min(4.0, 1.1 + (float(relation["count"]) ** 0.5) * 0.55),
                label=str(relation["count"]) if relation["count"] > 1 else "",
                font={"size": 10, "color": "#d7dbea", "strokeWidth": 2, "strokeColor": "#0f1117"},
                color={"color": color, "highlight": "#c7d2fe", "hover": color},
                title=_esc(f"{kind.lower()} · {relation['count']} edge(s)"),
                arrows={"to": {"enabled": True, "scaleFactor": 0.55}},
                smooth={"enabled": True, "type": "continuous", "roundness": 0.22},
            )

    for edge in model["edges"]:
        kind = edge["kind"]
        color = EDGE_COLORS.get(kind, _DEFAULT_EDGE_COLOR)
        options: dict[str, Any] = {
            "id": edge["id"],
            "kind": kind,
            "hidden": True,
            "color": {"color": color, "highlight": "#c7d2fe", "hover": color},
            "title": _esc(kind),
            "smooth": {"enabled": True, "type": "continuous", "roundness": 0.18},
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
            options.update(
                {
                    "width": 1.5,
                    "color": {"color": color, "highlight": "#c7d2fe", "hover": color},
                    "arrows": {"to": {"enabled": True, "scaleFactor": 0.62}},
                }
            )
        elif kind == "IMPORTS":
            options.update(
                {
                    "width": 1.4,
                    "dashes": [7, 4],
                    "arrows": {"to": {"enabled": True, "scaleFactor": 0.58}},
                }
            )
        elif kind == "INHERITS":
            options.update(
                {
                    "width": 2.1,
                    "arrows": {"to": {"enabled": True, "scaleFactor": 0.7}},
                }
            )
        else:
            options.update({"width": 1.0})
        options["font"] = {
            "size": 10,
            "color": "#c5ccda",
            "strokeWidth": 3,
            "strokeColor": "#ffffff",
        }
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
        "</div>"
    )


def _header_html(repo: str, model: dict[str, Any]) -> str:
    return (
        "<header class='cl-head'>"
        "<div class='cl-title'>"
        "<span class='cl-badge'>Architecture map</span>"
        f"<h1>{_esc(_short(repo, 70))}</h1>"
        "<p>Start with packages, then open files and symbols to understand structure and dependencies.</p>"
        "</div>"
        f"{_stats_html(model)}"
        "</header>"
    )


def _toolbar_html(model: dict[str, Any]) -> str:
    return (
        "<div class='cl-bar'>"
        "<button id='cl-tour' class='cl-btn primary' type='button' "
        "title='Guided walkthrough of the architecture'>Guided tour</button>"
        "<button id='cl-overview' class='cl-btn' type='button' "
        "title='Show package and file structure'>Overview</button>"
        "<button id='cl-collapse' class='cl-btn cl-collapse' type='button' "
        "title='Collapse every expanded branch' disabled>Collapse all</button>"
        "<div id='cl-scope' class='cl-scope' title='What is currently visible'>"
        "<b>0</b> expanded</div>"
        "<div class='cl-search'>"
        "<span class='cl-search-icon' aria-hidden='true'>&#9906;</span>"
        "<input id='cl-search' type='search' autocomplete='off' "
        "placeholder='Find a file, class or function...' aria-label='Search the graph'>"
        "<div id='cl-results' class='cl-results' role='listbox' hidden></div>"
        "</div>"
        "<div class='cl-actions'>"
        "<div class='cl-relwrap'>"
        "<button id='cl-relations' class='cl-btn cl-relbtn' type='button' "
        "aria-expanded='false' aria-controls='cl-relpanel' "
        "title='Show and filter calls, imports and inheritance'>"
        "Relations <span id='cl-rel-badge' class='cl-rel-badge'>off</span></button>"
        "<div id='cl-relpanel' class='cl-relpanel' hidden>"
        "<div class='cl-relpanel-title'>Show links</div>"
        "<label class='cl-relopt'><input type='checkbox' data-rel='CALLS'>"
        "<i class='cl-line calls'></i><span>Calls</span></label>"
        "<label class='cl-relopt'><input type='checkbox' data-rel='IMPORTS'>"
        "<i class='cl-line imports'></i><span>Imports</span></label>"
        "<label class='cl-relopt'><input type='checkbox' data-rel='INHERITS'>"
        "<i class='cl-line inherits'></i><span>Inherits</span></label>"
        "<label class='cl-relopt'><input type='checkbox' id='cl-rel-labels' checked>"
        "<span>Edge labels</span></label>"
        "<button id='cl-rel-clear' class='cl-relclear' type='button'>Hide all links</button>"
        "</div>"
        "</div>"
        "<label class='cl-toggle' title='Show or hide node names'>"
        "<input type='checkbox' id='cl-labels' checked> Labels</label>"
        "<button id='cl-fit' class='cl-btn cl-icon' type='button' "
        "aria-label='Fit the graph in the window' title='Fit (F)'>&#10530;</button>"
        "<div class='cl-zoomgroup' role='group' aria-label='Zoom'>"
        "<button id='cl-zoom-out' class='cl-btn cl-icon' type='button' "
        "aria-label='Zoom out' title='Zoom out'>&minus;</button>"
        "<button id='cl-zoom-in' class='cl-btn cl-icon' type='button' "
        "aria-label='Zoom in' title='Zoom in'>+</button>"
        "</div>"
        "</div>"
        "<span id='cl-status' class='cl-status'></span>"
        "</div>"
        "<div id='cl-legend' class='cl-legend-card' aria-hidden='true'>"
        "<span><i class='cl-sw pkg'></i>package</span>"
        "<span><i class='cl-sw square'></i>file</span>"
        "<span><i class='cl-sw hex'></i>class</span>"
        "<span><i class='cl-sw pill'></i>function</span>"
        "<span class='cl-legend-sep'></span>"
        "<span class='cl-relkey' data-rel-key='CALLS'><i class='cl-line calls'></i>calls</span>"
        "<span class='cl-relkey' data-rel-key='IMPORTS'><i class='cl-line imports'></i>imports</span>"
        "<span class='cl-relkey' data-rel-key='INHERITS'><i class='cl-line inherits'></i>inherits</span>"
        "<span id='cl-legend-note' class='cl-legend-note'>Links off by default</span>"
        "</div>"
        "<aside id='cl-detail' aria-live='polite' aria-label='Symbol details'>"
        "<button id='cl-detail-close' class='cl-close' type='button' "
        "aria-label='Close details'>&times;</button>"
        "<div id='cl-detail-body'></div>"
        "</aside>"
        "<aside id='cl-tour-panel' class='cl-tour' aria-live='polite' aria-label='Guided tour' hidden>"
        "<div class='cl-tour-head'>"
        "<div><div class='cl-tour-kicker'>Guided tour</div>"
        "<div id='cl-tour-title' class='cl-tour-title'></div></div>"
        "<button id='cl-tour-close' class='cl-close cl-tour-close' type='button' aria-label='Close tour'>&times;</button>"
        "</div>"
        "<div id='cl-tour-step' class='cl-tour-step'></div>"
        "<div id='cl-tour-body' class='cl-tour-body'></div>"
        "<div class='cl-tour-actions'>"
        "<button id='cl-tour-prev' class='cl-btn' type='button'>Back</button>"
        "<button id='cl-tour-next' class='cl-btn primary' type='button'>Next</button>"
        "</div>"
        "</aside>"
        "<div id='cl-hint'><b>Architecture view:</b> packages and files are shown by default. "
        "Click a file to inspect its symbols, use <b>Overview</b>/<b>Collapse all</b> to reset, "
        "and turn on <b>Relations</b> for calls/imports.</div>"
    )


def _css() -> str:
    return """:root{
  --ink:#e6e8ee;--muted:#a0a8b8;--line:#2a2f3a;--bg:#0f1117;--card:#171a23;
  --card2:#1b2030;--accent:#7c8cff;--accent-soft:rgba(124,140,255,.14);
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;overflow:hidden;background:var(--bg);
  color:var(--ink);font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.cl-head{flex:0 0 auto;display:flex;gap:16px;justify-content:space-between;
  align-items:flex-start;flex-wrap:wrap;padding:14px 18px;
  background:#12151d;border-bottom:1px solid var(--line);z-index:6}
.cl-title{min-width:0}
.cl-badge{display:inline-block;font-size:9px;letter-spacing:.12em;text-transform:uppercase;
  color:#c7d2fe;border:1px solid #3b4266;
  background:rgba(124,140,255,.14);border-radius:999px;padding:2px 8px;margin-bottom:5px}
.cl-title h1{margin:0;font-size:18px;letter-spacing:-.01em;font-weight:650;color:#f3f4f8}
.cl-title p{margin:4px 0 0;color:var(--muted);font-size:11.5px;max-width:720px}
.cl-stats{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.cl-stats span{display:inline-flex;align-items:center;gap:4px;
  background:#1a1f2b;border:1px solid #343b4d;
  color:#c5ccda;font-size:10.5px;border-radius:999px;padding:4px 10px}
.cl-stats b{color:#f3f4f8;font-size:12px;margin-right:2px}
.cl-bar{flex:0 0 auto;display:flex;align-items:center;gap:8px;padding:10px 16px;
  background:var(--card);border-bottom:1px solid var(--line);z-index:7;flex-wrap:nowrap}
.cl-btn{height:32px;padding:0 11px;border:1px solid #3a4152;border-radius:8px;
  background:#1a1f2b;color:#d7dbea;font:inherit;font-size:12px;cursor:pointer;
  white-space:nowrap;transition:background .15s,border-color .15s,transform .1s}
.cl-btn:hover{border-color:#5b6785;background:#232938;color:#fff}
.cl-btn:active{transform:translateY(1px)}
.cl-btn:disabled{opacity:.42;cursor:default;background:#181c26;color:#8a93a5}
.cl-btn.primary{background:var(--accent);border-color:var(--accent);color:#0f1117;font-weight:600}
.cl-btn.primary:hover{background:#98a4ff;border-color:#98a4ff;color:#0f1117}
.cl-icon{width:32px;padding:0;font-size:15px;line-height:1;color:#d7dbea}
.cl-zoomgroup{display:inline-flex;border:1px solid #3a4152;border-radius:8px;overflow:hidden;background:#1a1f2b}
.cl-zoomgroup .cl-btn{border:0;border-radius:0}
.cl-zoomgroup .cl-btn + .cl-btn{border-left:1px solid #3a4152}
.cl-search{position:relative;flex:1 1 220px;max-width:340px;min-width:150px}
.cl-search-icon{position:absolute;left:10px;top:50%;transform:translateY(-50%);
  color:#8b93a5;font-size:13px;pointer-events:none}
.cl-search input{width:100%;padding:7px 11px 7px 28px;border:1px solid #3a4152;
  border-radius:8px;font:inherit;background:#12151d;color:var(--ink);outline:none;
  transition:border-color .15s,box-shadow .15s}
.cl-search input::placeholder{color:#7f889a}
.cl-search input:focus{border-color:#6f7de6;box-shadow:0 0 0 3px rgba(124,140,255,.16)}
.cl-results{position:absolute;top:calc(100% + 6px);left:0;right:0;background:#171a23;
  border:1px solid #3a4152;border-radius:10px;box-shadow:0 18px 40px rgba(0,0,0,.35);
  max-height:300px;overflow:auto;padding:4px;z-index:30}
.cl-results[hidden]{display:none}
.cl-result{display:block;width:100%;text-align:left;border:0;background:transparent;
  border-radius:7px;padding:7px 8px;cursor:pointer;font:inherit}
.cl-result:hover{background:#232938}
.cl-result b{display:block;font-size:12px;color:#f0f2f7}
.cl-result span{font-size:10.5px;color:#9aa3b5}
.cl-result .cl-result-kind{display:inline-block;font-size:9px;text-transform:uppercase;
  letter-spacing:.06em;color:#9aa8ff;margin-right:4px}
.cl-result-empty{padding:8px;color:#9aa3b5;font-size:11.5px}
.cl-actions{display:flex;align-items:center;gap:6px;margin-left:auto;flex-wrap:nowrap}
.cl-toggle{display:inline-flex;gap:5px;align-items:center;background:#1a1f2b;
  border:1px solid #3a4152;border-radius:999px;padding:4px 10px;cursor:pointer;
  user-select:none;font-size:11px;color:#d7dbea}
.cl-toggle:hover{border-color:#5b6785;background:#232938}
.cl-toggle input{accent-color:var(--accent);margin:0}
.cl-status{color:var(--muted);font-size:10.5px;white-space:nowrap;padding-left:2px}
.cl-legend-card{position:fixed;left:16px;bottom:14px;display:flex;gap:10px;
  align-items:center;flex-wrap:wrap;background:rgba(23,26,35,.96);
  border:1px solid #343b4d;border-radius:10px;padding:7px 10px;
  font-size:10.5px;color:#c5ccda;z-index:8;
  box-shadow:0 10px 28px rgba(0,0,0,.28);max-width:calc(100vw - 32px)}
.cl-legend-card span{display:inline-flex;align-items:center;white-space:nowrap}
.cl-legend-sep{width:1px;height:14px;background:#3a4152}
.cl-legend-note{color:#9aa3b5}
.cl-sw{display:inline-block;width:11px;height:11px;margin-right:5px;
  border:1px solid rgba(255,255,255,.18);vertical-align:-1px}
.cl-sw.pkg{width:13px;height:10px;border-radius:3px;background:#23293a;border:2px solid #7c8cff}
.cl-sw.square{border-radius:2px;background:#23293a;border-color:#8b93a5}
.cl-sw.hex{background:#34a06a;border:0;clip-path:polygon(25% 4%,75% 4%,100% 50%,75% 96%,25% 96%,0 50%)}
.cl-sw.pill{width:14px;height:8px;border-radius:999px;background:#1f2a44;border:1px solid #6ea8ff}
.cl-collapse{font-weight:600;color:#d7dbea}
.cl-scope{display:inline-flex;align-items:center;gap:4px;white-space:nowrap;
  font-size:11px;color:#aeb7c8;background:#1a1f2b;border:1px solid #3a4152;
  border-radius:999px;padding:5px 10px}
.cl-scope b{color:#f0f2f7;font-size:12px}
.cl-relwrap{position:relative;display:inline-flex}
.cl-relbtn{display:inline-flex;align-items:center;gap:6px}
.cl-relbtn.is-on{border-color:#6f7de6;background:rgba(124,140,255,.16);color:#dbe1ff}
.cl-rel-badge{display:inline-block;font-size:9.5px;font-weight:600;
  letter-spacing:.03em;text-transform:uppercase;color:#b8c1d3;
  background:#232836;border-radius:999px;padding:2px 6px}
.cl-relbtn.is-on .cl-rel-badge{color:#0f1117;background:#9aa8ff}
.cl-relpanel{position:absolute;right:0;top:calc(100% + 8px);width:220px;
  background:#171a23;border:1px solid #3a4152;border-radius:12px;
  box-shadow:0 20px 44px rgba(0,0,0,.35);padding:10px;z-index:40}
.cl-relpanel[hidden]{display:none}
.cl-relpanel-title{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:#9aa3b5;margin:1px 2px 8px}
.cl-relopt{display:flex;align-items:center;gap:8px;padding:6px 6px;border-radius:8px;
  font-size:12px;color:#d7dbea;cursor:pointer;user-select:none}
.cl-relopt:hover{background:#232938}
.cl-relopt input{margin:0;accent-color:var(--accent)}
.cl-relopt span{flex:1 1 auto}
.cl-line{display:inline-block;width:24px;height:0;border-top-width:3px;border-top-style:solid;vertical-align:2px;flex:0 0 auto}
.cl-line.calls{border-top-color:#6ea8ff}
.cl-line.imports{border-top-color:#f0b45c;border-top-style:dashed}
.cl-line.inherits{border-top-color:#5fd18a;border-top-width:4px}
.cl-relkey{display:inline-flex;align-items:center;gap:5px;white-space:nowrap}
.cl-relkey.is-off{opacity:.35}
.cl-dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:1px}
.cl-dot.calls{background:#6ea8ff}
.cl-dot.imports{background:#f0b45c}
.cl-dot.inherits{background:#5fd18a}
.cl-relclear{margin-top:8px;width:100%;border:1px solid #3a4152;border-radius:8px;
  background:#1a1f2b;color:#d7dbea;font:inherit;font-size:11.5px;padding:6px;cursor:pointer}
.cl-relclear:hover{background:#232938}
body>.card{flex:1 1 auto;min-height:0;width:100%!important;border:0!important;
  background:transparent!important;display:flex;float:none!important}
body>.card>.card-body#mynetwork{flex:1 1 auto;width:100%!important;height:100%!important;
  float:none!important;border:0!important;position:relative!important;
  background-color:#0f1117!important;
  background-image:radial-gradient(#2a2f3a 1px,transparent 1px);
  background-size:26px 26px}
#mynetwork canvas{outline:none}
#loadingBar{display:none!important}
.vis-tooltip{max-width:390px!important;white-space:normal!important;
  background:#1b2030!important;color:#e6e8ee!important;border:1px solid #3a4152!important;
  border-radius:9px!important;padding:8px 10px!important;
  font:12px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif!important;
  box-shadow:0 12px 30px rgba(0,0,0,.35)!important}
.vis-tooltip b{color:#fff}
#cl-detail{position:fixed;right:16px;top:190px;bottom:16px;width:360px;
  max-width:calc(100vw - 32px);overflow:auto;background:#171a23;border:1px solid #3a4152;
  border-radius:14px;box-shadow:0 20px 50px rgba(0,0,0,.35);padding:16px;
  z-index:12;display:block;opacity:0;transform:translateY(10px) scale(.985);
  pointer-events:none;transition:opacity .18s ease,transform .18s ease}
#cl-detail.open{opacity:1;transform:none;pointer-events:auto}
#cl-hint{position:fixed;left:50%;bottom:56px;transform:translateX(-50%) translateY(8px);
  background:rgba(23,26,35,.96);color:#d7dbea;border:1px solid #3a4152;border-radius:999px;padding:8px 16px;
  font-size:11.5px;box-shadow:0 10px 30px rgba(0,0,0,.28);z-index:9;opacity:0;
  pointer-events:none;transition:opacity .3s,transform .3s;white-space:nowrap;
  max-width:calc(100vw - 24px);overflow:hidden;text-overflow:ellipsis}
#cl-hint.show{opacity:1;transform:translateX(-50%)}
#cl-hint b{color:#fff}
#cl-detail h2{margin:2px 30px 4px 0;font-size:16px;word-break:break-word;color:#f3f4f8}
#cl-detail .cl-d-kind{display:flex;align-items:center;gap:6px;color:#a0a8b8;
  font-size:10.5px;text-transform:uppercase;letter-spacing:.05em}
#cl-detail .cl-d-kind i{width:8px;height:8px;border-radius:2px;flex:0 0 auto}
#cl-detail .cl-d-file{color:#aeb7c8;font-size:11.5px;word-break:break-word;margin-bottom:8px}
#cl-detail pre{white-space:pre-wrap;word-break:break-word;background:#12151d;
  border:1px solid #343b4d;border-radius:8px;padding:8px 10px;font-size:11px;
  color:#dbe2f1;margin:8px 0}
#cl-detail p{margin:8px 0;color:#c5ccda;font-size:12px;line-height:1.55}
#cl-detail .cl-rel{font-size:11.5px;color:#c5ccda;margin:5px 0;word-break:break-word;
  background:#1b2030;border:1px solid #343b4d;border-radius:7px;padding:6px 8px}
#cl-detail .cl-rel span{color:#9aa3b5;text-transform:uppercase;font-size:9.5px;letter-spacing:.05em;margin-right:4px}
#cl-detail .cl-d-action{display:flex;gap:6px;flex-wrap:wrap;margin-top:12px}
.cl-close{position:absolute;right:10px;top:8px;width:26px;height:26px;
  border:1px solid #3a4152;border-radius:7px;background:#1a1f2b;color:#d7dbea;
  font-size:16px;line-height:1;cursor:pointer;padding:0}
.cl-close:hover{background:#232938;color:#fff}
#cl-empty{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;
  flex-direction:column;gap:6px;color:var(--muted);text-align:center;padding:24px;background:var(--bg);z-index:20}
#cl-empty b{color:var(--ink);font-size:16px}
.cl-tour{position:fixed;left:16px;bottom:72px;width:min(420px,calc(100vw - 32px));max-height:42vh;overflow:auto;
  background:#171a23;border:1px solid #3a4152;border-radius:14px;box-shadow:0 20px 50px rgba(0,0,0,.35);
  padding:14px 14px 12px;z-index:13}
.cl-tour[hidden]{display:none}
.cl-tour-head{display:flex;justify-content:space-between;gap:10px;align-items:flex-start;margin-bottom:8px}
.cl-tour-kicker{font-size:9px;letter-spacing:.12em;text-transform:uppercase;color:#9aa8ff;margin-bottom:4px}
.cl-tour-title{font-size:15px;font-weight:650;color:#f3f4f8;line-height:1.3;padding-right:24px}
.cl-tour-step{font-size:10.5px;color:#a0a8b8;margin-bottom:8px}
.cl-tour-body{font-size:12px;line-height:1.6;color:#d7dbea}
.cl-tour-body p{margin:0 0 8px 0}
.cl-tour-body ul{margin:0 0 8px 18px;padding:0}
.cl-tour-body li{margin:3px 0}
.cl-tour-body code{background:#12151d;border:1px solid #343b4d;border-radius:5px;padding:0 4px;color:#dbe2f1}
.cl-tour-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:10px}
.cl-tour-close{position:absolute;right:10px;top:8px}
.cl-d-list{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.cl-d-link{display:block;width:100%;text-align:left;background:#1b2030;border:1px solid #343b4d;border-radius:8px;
  padding:7px 9px;color:#d7dbea;font:inherit;font-size:11.5px;cursor:pointer}
.cl-d-link:hover{background:#232938;border-color:#5b6785;color:#fff}
.cl-d-link small{display:block;color:#9aa3b5;font-size:10px;margin-top:2px}
@media(max-width:1000px){.cl-title p{display:none}.cl-status{display:none}}
@media(max-width:780px){
  .cl-head{padding:10px 12px}.cl-bar{padding:8px 12px;flex-wrap:wrap}
  .cl-search{order:4;flex-basis:100%;max-width:none}.cl-scope{display:none}
  .cl-actions{gap:4px}.cl-legend-card{display:none}
  #cl-detail{top:150px;right:8px;bottom:8px;width:min(360px,calc(100vw - 16px))}
  #cl-hint{font-size:10.5px;bottom:12px}
}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.001s!important;transition-duration:.001s!important}}""".strip()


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
const tree = model.tree || { packages: [] };
const packageByMeta = new Map();
const packageByName = new Map();
const fileByMeta = new Map();
const fileByPath = new Map();
const classById = new Map();
const moduleById = new Map();
const ownerClass = new Map();
const ownerFile = new Map();

tree.packages.forEach(pkg => {
  packageByMeta.set(pkg.id, pkg);
  packageByName.set(pkg.name, pkg);
  pkg.files.forEach(file => {
    fileByMeta.set(file.id, file);
    fileByPath.set(file.path, file);
    if (file.node_id) ownerFile.set(file.node_id, file);
    file.classes.forEach(cls => {
      classById.set(cls.id, cls);
      ownerFile.set(cls.id, file);
      (cls.methods || []).forEach(method => {
        ownerClass.set(method.id, cls.id);
        ownerFile.set(method.id, file);
      });
    });
    if (file.module) {
      moduleById.set(file.module.id, file.module);
      ownerFile.set(file.module.id, file);
    }
    file.functions.forEach(fn => ownerFile.set(fn.id, file));
  });
});

const REL_KINDS = ['CALLS', 'IMPORTS', 'INHERITS'];
const REL_COLORS = { CALLS: '#6ea8ff', IMPORTS: '#f0b45c', INHERITS: '#5fd18a', MIXED: '#b59cff' };
const REL_LABELS = { CALLS: 'calls', IMPORTS: 'imports', INHERITS: 'inherits' };
const KIND_COLORS = { package: '#7c8cff', file: '#a0a8b8', module: '#f0b45c', class: '#5fd18a', function: '#6ea8ff' };
const LABEL_SIZE = { package: 14, file: 12.5, module: 12.5, class: 12.5, function: 12 };

// Layout constants. Children sit close to their parent; sibling groups are
// separated by generous gaps so an expanded tree still reads as tidy clusters.
const SZ = {
  package: { w: 244, h: 74 },
  file: { w: 216, h: 60 },
  symbol: { w: 172, h: 44 },
  member: { w: 172, h: 34 },
};
const CELL = { memberX: 184, memberY: 50 };
const GAP = {
  symbolX: 60, symbolY: 72,
  fileX: 44, fileY: 52,
  packageX: 96, packageY: 96,
  level: 86,
  groupRow: 54,
};
const MAX_FILE_COLS = 4;
const GROUP_COLS = 3;
const MAX_ROW_WIDTH = 4400;

const state = {
  expandedPackages: new Set(),
  expandedFiles: new Set(),
  expanded: new Set(),
  relations: new Set(),
  edgeLabels: true,
  labels: true,
  selected: null,
};
const reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const statusEl = document.getElementById('cl-status');
const scopeEl = document.getElementById('cl-scope');
const searchEl = document.getElementById('cl-search');
const resultsEl = document.getElementById('cl-results');
const detail = document.getElementById('cl-detail');
const detailBody = document.getElementById('cl-detail-body');
const detailClose = document.getElementById('cl-detail-close');
const relationsBtn = document.getElementById('cl-relations');
const relationsPanel = document.getElementById('cl-relpanel');
const relationInputs = Array.from(document.querySelectorAll('#cl-relpanel input[data-rel]'));
const relationLabelsInput = document.getElementById('cl-rel-labels');
const relationClear = document.getElementById('cl-rel-clear');
const collapseBtn = document.getElementById('cl-collapse');
const hintEl = document.getElementById('cl-hint');
const legendNote = document.getElementById('cl-legend-note');
let searchTimer = null;
let hintTimer = null;
let activeView = null;

const fileAggByPair = new Map();
const fileAggById = new Map();
const pkgAggByPair = new Map();
const filePackage = new Map();
tree.packages.forEach(pkg => {
  (pkg.files || []).forEach(file => filePackage.set(file.path, pkg.name));
});
(model.relations.files || []).forEach(rel => {
  fileAggByPair.set(rel.source + '|' + rel.target, rel);
  fileAggById.set(rel.id, rel);
});
(model.relations.packages || []).forEach(rel => pkgAggByPair.set(rel.source + '|' + rel.target, rel));

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function treeEdgeId(parent, child) {
  return 'meta:tree:' + parent + '->' + child;
}

function setStatus(text) {
  if (statusEl) statusEl.textContent = text;
}

function countLabel(count, one, many) {
  return count + ' ' + (count === 1 ? one : (many || one + 's'));
}

function packageLabel(pkg) {
  return pkg === '(root)' ? 'root' : pkg;
}

function showHint() {
  if (!hintEl) return;
  hintEl.classList.add('show');
  window.clearTimeout(hintTimer);
  hintTimer = window.setTimeout(hideHint, 11000);
}

function hideHint() {
  if (!hintEl) return;
  hintEl.classList.remove('show');
  window.clearTimeout(hintTimer);
}

function hideResults() {
  if (resultsEl) {
    resultsEl.hidden = true;
    resultsEl.innerHTML = '';
  }
}

function isVisible(id) {
  const node = nodes.get(id);
  return !!node && !node.hidden;
}

function memberColumns(count) {
  if (count <= 6) return 1;
  if (count <= 12) return 2;
  if (count <= 20) return 3;
  return 4;
}

function memberGrid(members) {
  const cols = memberColumns(members.length);
  const rows = Math.ceil(members.length / cols);
  return { cols, rows, width: cols * CELL.memberX, height: rows * CELL.memberY };
}

function placeMemberGrid(members, centerX, top, out) {
  if (!members.length) return;
  const grid = memberGrid(members);
  members.forEach((member, index) => {
    const row = Math.floor(index / grid.cols);
    const col = index % grid.cols;
    const inRow = Math.min(grid.cols, members.length - row * grid.cols);
    out[member.id] = {
      x: centerX + (col - (inRow - 1) / 2) * CELL.memberX,
      y: top + CELL.memberY / 2 + row * CELL.memberY,
    };
  });
}

function measureSymbol(node, members) {
  const open = state.expanded.has(node.id);
  const grid = open ? memberGrid(members) : null;
  return {
    node, members, open,
    width: Math.max(SZ.symbol.w, grid ? grid.width : 0),
    height: SZ.symbol.h + (open ? GAP.symbolY + grid.height : 0),
    render(centerX, top, out) {
      if (node) out[node.id] = { x: centerX, y: top + SZ.symbol.h / 2 };
      if (open) placeMemberGrid(members, centerX, top + SZ.symbol.h + GAP.symbolY, out);
    },
  };
}

function measurePlainFunctions(functions) {
  const grid = memberGrid(functions);
  return {
    node: null, members: functions, open: true,
    width: Math.max(SZ.symbol.w, grid.width),
    height: grid.height,
    render(centerX, top, out) {
      placeMemberGrid(functions, centerX, top, out);
    },
  };
}

function chunk(items, size) {
  const rows = [];
  for (let i = 0; i < items.length; i += size) rows.push(items.slice(i, i + size));
  return rows;
}

function measureFile(file) {
  const open = state.expandedFiles.has(file.path);
  if (!open) {
    return {
      file, open,
      width: SZ.file.w, height: SZ.file.h,
      render(centerX, top, out) {
        out[file.id] = { x: centerX, y: top + SZ.file.h / 2 };
      },
    };
  }
  const groups = (file.classes || []).map(cls => measureSymbol(cls, cls.methods || []));
  if (file.module) {
    groups.push(measureSymbol(file.module, file.functions));
  } else if ((file.functions || []).length) {
    groups.push(measurePlainFunctions(file.functions));
  }
  const rows = chunk(groups, GROUP_COLS);
  const rowWidths = rows.map(row =>
    row.reduce((sum, group) => sum + group.width, 0) + GAP.symbolX * Math.max(0, row.length - 1));
  const rowHeights = rows.map(row => Math.max(0, ...row.map(group => group.height)));
  const gridWidth = Math.max(0, ...rowWidths);
  const gridHeight = rowHeights.reduce((sum, height) => sum + height, 0) +
    GAP.groupRow * Math.max(0, rows.length - 1);
  return {
    file, open, groups, rows,
    width: Math.max(SZ.file.w, gridWidth),
    height: SZ.file.h + GAP.level + gridHeight,
    render(centerX, top, out) {
      out[file.id] = { x: centerX, y: top + SZ.file.h / 2 };
      let y = top + SZ.file.h + GAP.level;
      rows.forEach((row, rowIndex) => {
        let x = centerX - rowWidths[rowIndex] / 2;
        row.forEach(group => {
          group.render(x + group.width / 2, y, out);
          x += group.width + GAP.symbolX;
        });
        y += rowHeights[rowIndex] + GAP.groupRow;
      });
    },
  };
}

function fileGridColumns(count) {
  return Math.max(1, Math.min(MAX_FILE_COLS, Math.round(Math.sqrt(count * 1.8))));
}

function measurePackage(pkg) {
  const open = state.expandedPackages.has(pkg.name);
  const files = pkg.files || [];
  if (!open || !files.length) {
    return {
      pkg, open, boxes: [],
      width: SZ.package.w, height: SZ.package.h,
      render(centerX, top, out) {
        out[pkg.id] = { x: centerX, y: top + SZ.package.h / 2 };
      },
    };
  }
  const boxes = files.map(measureFile);
  const cols = fileGridColumns(files.length);
  const rows = Math.ceil(files.length / cols);
  const colWidths = new Array(cols).fill(0);
  boxes.forEach((box, index) => {
    const col = index % cols;
    colWidths[col] = Math.max(colWidths[col], box.width);
  });
  const rowHeights = new Array(rows).fill(0);
  boxes.forEach((box, index) => {
    const row = Math.floor(index / cols);
    rowHeights[row] = Math.max(rowHeights[row], box.height);
  });
  const gridWidth = colWidths.reduce((sum, width) => sum + width, 0) +
    GAP.fileX * Math.max(0, cols - 1);
  const gridHeight = rowHeights.reduce((sum, height) => sum + height, 0) +
    GAP.fileY * Math.max(0, rows - 1);
  return {
    pkg, open, boxes,
    width: Math.max(SZ.package.w, gridWidth),
    height: SZ.package.h + GAP.level + gridHeight,
    render(centerX, top, out) {
      out[pkg.id] = { x: centerX, y: top + SZ.package.h / 2 };
      const left = centerX - gridWidth / 2;
      const colCenters = [];
      let x = left;
      colWidths.forEach(width => {
        colCenters.push(x + width / 2);
        x += width + GAP.fileX;
      });
      const rowTops = [];
      let y = top + SZ.package.h + GAP.level;
      rowHeights.forEach(height => {
        rowTops.push(y);
        y += height + GAP.fileY;
      });
      boxes.forEach((box, index) => {
        const row = Math.floor(index / cols);
        const col = index % cols;
        box.render(colCenters[col], rowTops[row], out);
      });
    },
  };
}

function flowRows(items, gapX, gapY, maxWidth) {
  const rows = [];
  let row = [];
  let width = 0;
  items.forEach(item => {
    const extra = row.length ? gapX + item.width : item.width;
    if (row.length && width + extra > maxWidth) {
      rows.push({ items: row, width });
      row = [];
      width = 0;
    }
    if (row.length) width += gapX;
    row.push(item);
    width += item.width;
  });
  if (row.length) rows.push({ items: row, width });
  const placed = [];
  let top = 0;
  rows.forEach(entry => {
    const height = Math.max(0, ...entry.items.map(item => item.height));
    let x = -entry.width / 2;
    const centers = entry.items.map(item => {
      const center = x + item.width / 2;
      x += item.width + gapX;
      return center;
    });
    placed.push({ items: entry.items, centers, top, height });
    top += height + gapY;
  });
  return placed;
}

function buildLayout() {
  const positions = {};
  const boxes = tree.packages.map(measurePackage);
  // Stack packages vertically so the map reads like an architecture outline.
  let top = 0;
  boxes.forEach(box => {
    box.render(0, top, positions);
    top += box.height + GAP.packageY;
  });
  return positions;
}

function visibleNodeIds() {
  const visible = new Set();
  tree.packages.forEach(pkg => {
    visible.add(pkg.id);
    if (!state.expandedPackages.has(pkg.name)) return;
    pkg.files.forEach(file => {
      visible.add(file.id);
      if (!state.expandedFiles.has(file.path)) return;
      file.classes.forEach(cls => {
        visible.add(cls.id);
        if (state.expanded.has(cls.id)) {
          (cls.methods || []).forEach(method => visible.add(method.id));
        }
      });
      // The module card is part of the hierarchy even when a file has no
      // module-level functions: imports target it, so hiding it would make
      // those relations impossible to reveal.
      if (file.module) {
        visible.add(file.module.id);
        if (state.expanded.has(file.module.id)) {
          file.functions.forEach(fn => visible.add(fn.id));
        }
      } else {
        file.functions.forEach(fn => visible.add(fn.id));
      }
    });
  });
  return visible;
}

function visibleTreeEdges(visible) {
  const ids = new Set();
  tree.packages.forEach(pkg => {
    if (!state.expandedPackages.has(pkg.name)) return;
    pkg.files.forEach(file => {
      if (visible.has(pkg.id) && visible.has(file.id)) ids.add(treeEdgeId(pkg.id, file.id));
      if (!state.expandedFiles.has(file.path)) return;
      file.classes.forEach(cls => {
        if (visible.has(file.id) && visible.has(cls.id)) ids.add(treeEdgeId(file.id, cls.id));
        if (state.expanded.has(cls.id)) {
          (cls.methods || []).forEach(method => {
            if (visible.has(cls.id) && visible.has(method.id)) {
              ids.add(treeEdgeId(cls.id, method.id));
            }
          });
        }
      });
      if (file.module) {
        if (visible.has(file.id) && visible.has(file.module.id)) {
          ids.add(treeEdgeId(file.id, file.module.id));
        }
        if (state.expanded.has(file.module.id)) {
          file.functions.forEach(fn => {
            if (visible.has(file.module.id) && visible.has(fn.id)) {
              ids.add(treeEdgeId(file.module.id, fn.id));
            }
          });
        }
      } else {
        file.functions.forEach(fn => {
          if (visible.has(file.id) && visible.has(fn.id)) {
            ids.add(treeEdgeId(file.id, fn.id));
          }
        });
      }
    });
  });
  return ids;
}

function enabledParts(kinds) {
  return REL_KINDS
    .filter(kind => state.relations.has(kind) && (kinds[kind] || 0) > 0)
    .map(kind => ({ kind, count: kinds[kind] || 0 }));
}

function relationTotal(parts) {
  return parts.reduce((sum, part) => sum + part.count, 0);
}

function relationColor(parts) {
  if (parts.length === 1) return REL_COLORS[parts[0].kind] || REL_COLORS.MIXED;
  return REL_COLORS.MIXED;
}

function relationTitle(parts) {
  return '<b>' + esc(parts.map(part => part.count + ' ' + REL_LABELS[part.kind]).join(' · ')) + '</b>';
}

function relationLabel(parts) {
  const total = relationTotal(parts);
  // A lone link needs no number: the line and its colour already say it.
  if (!state.edgeLabels || total <= 1) return '';
  const single = parts.length === 1 ? parts[0].kind : null;
  return single ? total + ' ' + REL_LABELS[single] : String(total);
}

function addKindCount(map, key, kind) {
  let counts = map.get(key);
  if (!counts) {
    counts = {};
    map.set(key, counts);
  }
  counts[kind] = (counts[kind] || 0) + 1;
}

function residualParts(rel, used) {
  const parts = [];
  let total = 0;
  enabledParts(rel.kinds || {}).forEach(part => {
    const remaining = Math.max(0, part.count - ((used && used[part.kind]) || 0));
    if (remaining > 0) {
      parts.push({ kind: part.kind, count: remaining });
      total += remaining;
    }
  });
  return { parts, total };
}

function relationEdgeUpdate(rel, parts) {
  const color = relationColor(parts);
  return {
    id: rel.id,
    label: relationLabel(parts),
    title: relationTitle(parts),
    color: { color, highlight: '#c7d2fe', hover: color },
    width: Math.min(4.6, 1.1 + Math.sqrt(relationTotal(parts)) * 0.55),
  };
}

function computeRelations(visible) {
  const show = new Set();
  const updates = [];

  // 1. Raw symbol edges are drawn only when both endpoints are on screen.
  //    Remember how many of them belong to each file/package pair so the
  //    aggregate edges can show only the connections still hidden.
  const rawFileCounts = new Map();
  const rawPackageCounts = new Map();
  model.edges.forEach(edge => {
    if (!state.relations.has(edge.kind)) return;
    if (!visible.has(edge.source) || !visible.has(edge.target)) return;
    show.add(edge.id);
    const source = byId.get(edge.source);
    const target = byId.get(edge.target);
    if (!source || !target) return;
    const sourceFile = String(source.file || '');
    const targetFile = String(target.file || '');
    if (sourceFile && targetFile && sourceFile !== targetFile) {
      addKindCount(rawFileCounts, sourceFile + '\u0000' + targetFile, edge.kind);
    }
    if (source.package && target.package && source.package !== target.package) {
      addKindCount(rawPackageCounts, source.package + '\u0000' + target.package, edge.kind);
    }
  });

  // 2. Between two visible file cards, draw the file aggregate minus the raw
  //    symbol edges already on screen. This keeps a relation visible even when
  //    a class or module is collapsed, without ever drawing it twice.
  const fileResiduals = new Map();
  const fileCards = new Set(Array.from(visible).filter(id => id.indexOf('meta:file:') === 0));
  fileAggByPair.forEach(rel => {
    if (!fileCards.has(rel.source) || !fileCards.has(rel.target)) return;
    const sourcePath = rel.source.slice('meta:file:'.length);
    const targetPath = rel.target.slice('meta:file:'.length);
    const residual = residualParts(
      rel, rawFileCounts.get(sourcePath + '\u0000' + targetPath)
    );
    if (!residual.total) return;
    show.add(rel.id);
    updates.push(relationEdgeUpdate(rel, residual.parts));
    const counts = {};
    residual.parts.forEach(part => { counts[part.kind] = part.count; });
    fileResiduals.set(rel.id, counts);
  });

  // 3. Between two package cards, draw the package aggregate minus every
  //    finer edge already drawn: visible raw symbols plus the file residuals.
  const packageCards = new Set(Array.from(visible).filter(id => id.indexOf('meta:pkg:') === 0));
  pkgAggByPair.forEach(rel => {
    if (!packageCards.has(rel.source) || !packageCards.has(rel.target)) return;
    const sourceName = rel.source.slice('meta:pkg:'.length);
    const targetName = rel.target.slice('meta:pkg:'.length);
    const used = Object.assign(
      {}, rawPackageCounts.get(sourceName + '\u0000' + targetName) || {}
    );
    fileResiduals.forEach((counts, relId) => {
      const fileRel = fileAggById.get(relId);
      if (!fileRel) return;
      const sourcePath = fileRel.source.slice('meta:file:'.length);
      const targetPath = fileRel.target.slice('meta:file:'.length);
      if (filePackage.get(sourcePath) === sourceName &&
          filePackage.get(targetPath) === targetName) {
        Object.keys(counts).forEach(kind => {
          used[kind] = (used[kind] || 0) + counts[kind];
        });
      }
    });
    const residual = residualParts(rel, used);
    if (!residual.total) return;
    show.add(rel.id);
    updates.push(relationEdgeUpdate(rel, residual.parts));
  });

  return { show, updates };
}

function applyLabels() {
  // Batch the font updates: updating the DataSet once per node forces
  // vis-network to reprocess the whole graph hundreds of times and turns an
  // instant expansion into a visible freeze on large repositories.
  const updates = [];
  nodes.get().forEach(node => {
    const size = state.labels ? (LABEL_SIZE[node.kind] || 12) : 0;
    updates.push({ id: node.id, font: Object.assign({}, node.font || {}, { size }) });
  });
  if (updates.length) nodes.update(updates);
}

function updateChrome(visible) {
  let openMembers = 0;
  state.expanded.forEach(id => { if (visible.has(id)) openMembers += 1; });
  const expandedCount = state.expandedPackages.size + state.expandedFiles.size + openMembers;
  if (scopeEl) {
    scopeEl.innerHTML = '<b>' + expandedCount + '</b> expanded';
    scopeEl.title = state.expandedPackages.size + ' packages, ' +
      state.expandedFiles.size + ' files, ' + openMembers + ' symbol groups open';
  }
  if (collapseBtn) collapseBtn.disabled = expandedCount === 0;
  const fileCount = Array.from(visible).filter(id => id.indexOf('meta:file:') === 0).length;
  const symbolCount = Array.from(visible).filter(id => byId.has(id)).length;
  setStatus([
    countLabel(tree.packages.length, 'package'),
    countLabel(fileCount, 'file'),
    countLabel(symbolCount, 'symbol'),
  ].join(' · '));
  const activeKinds = REL_KINDS.filter(kind => state.relations.has(kind));
  if (relationsBtn) {
    relationsBtn.classList.toggle('is-on', activeKinds.length > 0);
    relationsBtn.setAttribute('aria-expanded', String(relationsPanel ? !relationsPanel.hidden : false));
  }
  const badge = document.getElementById('cl-rel-badge');
  if (badge) badge.textContent = activeKinds.length ? String(activeKinds.length) : 'off';
  if (legendNote) legendNote.textContent = activeKinds.length ? '' : 'Links off by default';
  document.querySelectorAll('.cl-relkey').forEach(key => {
    key.classList.toggle('is-off', !state.relations.has(key.dataset.relKey));
  });
}

function applyView() {
  const visible = visibleNodeIds();
  const treeEdges = visibleTreeEdges(visible);
  const relations = computeRelations(visible);
  const positions = buildLayout();
  activeView = { visible, treeEdges, relations };

  const nodeUpdates = [];
  nodes.get().forEach(node => {
    const show = visible.has(node.id);
    const position = positions[node.id];
    const update = { id: node.id, hidden: !show };
    if (show && position) {
      update.x = position.x;
      update.y = position.y;
      update.fixed = { x: true, y: true };
    } else {
      update.fixed = false;
    }
    nodeUpdates.push(update);
  });
  nodes.update(nodeUpdates);

  const showEdges = new Set(treeEdges);
  relations.show.forEach(id => showEdges.add(id));
  const edgeUpdates = [];
  edges.get().forEach(edge => {
    edgeUpdates.push({ id: edge.id, hidden: !showEdges.has(edge.id) });
  });
  edges.update(edgeUpdates);
  if (relations.updates.length) edges.update(relations.updates);

  network.setOptions({ physics: { enabled: false } });
  // Labels only change when the user toggles them, so expansion does not
  // reapply fonts to every card; node partial updates keep them in place.
  updateChrome(visible);
  placeDetail();
  // Expansion is deliberately instant: no fade, no camera tween. The new
  // branch is already laid out, so a single synchronous redraw keeps the page
  // responsive even when a large file unfolds.
  network.redraw();
  const ids = Array.from(visible);
  if (ids.length) network.fit({ nodes: ids });
}

function refreshRelations() {
  if (!activeView) return;
  const visible = visibleNodeIds();
  const treeEdges = visibleTreeEdges(visible);
  const relations = computeRelations(visible);
  const showEdges = new Set(treeEdges);
  relations.show.forEach(id => showEdges.add(id));
  const edgeUpdates = [];
  edges.get().forEach(edge => {
    edgeUpdates.push({ id: edge.id, hidden: !showEdges.has(edge.id) });
  });
  edges.update(edgeUpdates);
  if (relations.updates.length) edges.update(relations.updates);
  activeView = { visible, treeEdges, relations };
  updateChrome(visible);
  network.redraw();
}

function collapseAll() {
  state.expandedPackages.clear();
  state.expandedFiles.clear();
  state.expanded.clear();
  state.selected = null;
  hideDetail();
  hideResults();
  applyView();
}

function showOverview() {
  // Architecture-first view: show packages and their files, but keep symbols collapsed.
  state.expandedPackages.clear();
  state.expandedFiles.clear();
  state.expanded.clear();
  tree.packages.forEach(pkg => {
    if ((pkg.files || []).length) state.expandedPackages.add(pkg.name);
  });
  hideResults();
  applyView();
  const ids = visibleNodeIds();
  if (ids.length) network.fit({ nodes: Array.from(ids), animation: !reduced && { duration: 220, easingFunction: 'easeInOutQuad' } });
}

function forgetFile(file) {
  state.expandedFiles.delete(file.path);
  (file.classes || []).forEach(cls => {
    state.expanded.delete(cls.id);
  });
  if (file.module) state.expanded.delete(file.module.id);
}

function togglePackage(name) {
  const pkg = packageByName.get(name);
  if (!pkg) return;
  if (state.expandedPackages.has(name)) {
    state.expandedPackages.delete(name);
    pkg.files.forEach(forgetFile);
  } else {
    state.expandedPackages.add(name);
  }
  hideDetail();
  hideResults();
  applyView();
}

function toggleFile(path) {
  const file = fileByPath.get(path);
  if (!file) return;
  if (state.expandedFiles.has(path)) {
    forgetFile(file);
  } else {
    state.expandedFiles.add(path);
    state.expandedPackages.add(file.package);
    if (file.module) state.expanded.add(file.module.id);
  }
  hideDetail();
  hideResults();
  applyView();
}

function toggleExpanded(id) {
  if (state.expanded.has(id)) state.expanded.delete(id);
  else state.expanded.add(id);
  applyView();
  if (state.selected === id) showDetail(id);
}

function relationRows(node) {
  const rows = [];
  const add = (kind, label, values, total) => {
    if (!values || !values.length) return;
    const more = total && total > values.length ? ' +' + (total - values.length) : '';
    rows.push(
      '<div class="cl-rel"><span><i class="cl-dot ' + kind.toLowerCase() + '"></i>' +
      esc(label) + '</span>' + esc(values.join(', ')) + more + '</div>'
    );
  };
  add('CALLS', 'calls', node.calls, node.calls_total);
  add('CALLS', 'called by', node.called_by, node.called_by_total);
  add('IMPORTS', 'imports', node.imports, node.imports_total);
  add('INHERITS', 'inherits', node.inherits, node.inherits_total);
  return rows.join('');
}

function actionButton(id, label, primary) {
  return '<button id="' + id + '" class="cl-btn' + (primary ? ' primary' : '') +
    '" type="button">' + esc(label) + '</button>';
}

function focusNode(id) {
  if (!isVisible(id)) return;
  network.selectNodes([id]);
  network.focus(id, {
    scale: Math.max(0.75, Math.min(1.5, network.getScale() * 1.05)),
  });
  showDetail(id);
}

function revealNode(id) {
  const pkg = packageByMeta.get(id);
  if (pkg) {
    state.expandedPackages.add(pkg.name);
    hideDetail();
    hideResults();
    applyView();
    focusNode(pkg.id);
    showPackageCard(pkg);
    return;
  }
  const fileCard = fileByMeta.get(id);
  if (fileCard) {
    state.expandedPackages.add(fileCard.package);
    state.expandedFiles.add(fileCard.path);
    if (fileCard.module) state.expanded.add(fileCard.module.id);
    hideDetail();
    hideResults();
    applyView();
    focusNode(fileCard.id);
    showFileCard(fileCard);
    return;
  }
  const node = byId.get(id);
  if (!node) return;
  const file = ownerFile.get(id);
  if (file) {
    state.expandedPackages.add(file.package);
    state.expandedFiles.add(file.path);
    if (file.module) state.expanded.add(file.module.id);
  }
  const cls = ownerClass.get(id);
  if (cls) state.expanded.add(cls);
  if (node.kind === 'module') state.expanded.add(id);
  hideDetail();
  hideResults();
  applyView();
  focusNode(node.kind === 'file' ? 'meta:file:' + node.file : id);
}

// Cross-tab entry point. The Streamlit client injects one call to this after
// the page loads, so "Show in graph" from Ask, Documentation or Files can open
// the exact package, file or symbol without asking the reader to search again.
function focusTarget(target) {
  if (!target) return false;
  if (target.kind === 'package') {
    const name = String(target.name || '');
    const pkg = packageByName.get(name) ||
      tree.packages.find(item => item.name === name || item.label === name);
    if (!pkg) return false;
    state.expandedPackages.add(pkg.name);
    hideDetail();
    hideResults();
    applyView();
    focusNode(pkg.id);
    showPackageCard(pkg);
    return true;
  }
  if (target.kind === 'file') {
    const file = fileByPath.get(String(target.path || ''));
    if (!file) return false;
    state.expandedPackages.add(file.package);
    state.expandedFiles.add(file.path);
    if (file.module) state.expanded.add(file.module.id);
    hideDetail();
    hideResults();
    applyView();
    focusNode(file.id);
    showFileCard(file);
    return true;
  }
  const wanted = String(target.id || target.qualname || target.query || '').trim();
  if (!wanted) return false;
  if (byId.has(wanted) || packageByMeta.has(wanted) || fileByMeta.has(wanted)) {
    revealNode(wanted);
    return true;
  }
  const needle = wanted.toLowerCase();
  const candidates = model.nodes.filter(node =>
    node.id === wanted || node.qualname === wanted || node.name === wanted ||
    node.search.indexOf(needle) !== -1
  );
  candidates.sort((a, b) => searchScore(a, needle) - searchScore(b, needle));
  if (!candidates.length) return false;
  revealNode(candidates[0].id);
  return true;
}
window.__clFocus = focusTarget;

function showPackageCard(pkg) {
  if (!detail) return;
  placeDetail();
  const open = state.expandedPackages.has(pkg.name);
  const files = (pkg.files || []).slice().sort((a,b) => (b.symbol_count-a.symbol_count) || a.path.localeCompare(b.path));
  const topFiles = files.slice(0, 8);
  detailBody.innerHTML =
    '<div class="cl-d-kind"><i style="background:#7c8cff"></i>package</div>' +
    '<h2>' + esc(packageLabel(pkg.name)) + '</h2>' +
    '<div class="cl-d-file">' + countLabel(pkg.file_count, 'file') + ' · ' +
    countLabel(pkg.symbol_count, 'symbol') + '</div>' +
    '<div class="cl-rel"><span>contains</span>' +
    countLabel(pkg.class_count, 'class', 'classes') + ' · ' +
    countLabel(pkg.function_count, 'function') + '</div>' +
    '<p>' + (open ? 'This package is expanded. Use the file list to inspect key files.' :
      'Expand this package to see its files and understand its responsibility.') + '</p>' +
    (topFiles.length ? '<div class="cl-rel"><span>key files</span>click a file to focus it</div><div class="cl-d-list">' +
      topFiles.map(file => '<button class="cl-d-link" type="button" data-file="' + esc(file.path) + '">' +
        esc(file.label) + '<small>' + countLabel(file.symbol_count, 'symbol') + ' · ' + esc(file.path) + '</small></button>').join('') +
      (files.length > topFiles.length ? '<div class="cl-rel"><span>more</span>+' + (files.length - topFiles.length) + ' more files</div>' : '') +
      '</div>' : '') +
    '<div class="cl-d-action">' +
    actionButton('cl-d-pkg-card', open ? 'Collapse files' : 'Expand files', true) + '</div>';
  detail.classList.add('open');
  const button = document.getElementById('cl-d-pkg-card');
  if (button) button.onclick = () => {
    togglePackage(pkg.name);
    showPackageCard(pkg);
  };
  detailBody.querySelectorAll('[data-file]').forEach(btn => {
    btn.onclick = () => focusTarget({ kind: 'file', path: btn.getAttribute('data-file') || '' });
  });
}

function showFileCard(file) {
  if (!detail) return;
  placeDetail();
  const open = state.expandedFiles.has(file.path);
  const symbols = [];
  (file.classes || []).forEach(cls => symbols.push({ id: cls.id, label: cls.label || cls.id, kind: 'class', meta: countLabel((cls.methods||[]).length,'method') }));
  if (file.module) symbols.push({ id: file.module.id, label: file.module.label || file.module.name || 'module', kind: 'module', meta: countLabel((file.functions||[]).length,'function') });
  (file.functions || []).forEach(fn => symbols.push({ id: fn.id, label: fn.label || fn.name || fn.id, kind: 'function', meta: fn.signature || '' }));
  const top = symbols.slice(0, 10);
  detailBody.innerHTML =
    '<div class="cl-d-kind"><i style="background:#a0a8b8"></i>file · ' +
    esc(packageLabel(file.package)) + '</div>' +
    '<h2>' + esc(file.label) + '</h2>' +
    '<div class="cl-d-file">' + esc(file.path) + '</div>' +
    '<div class="cl-rel"><span>contains</span>' +
    countLabel(file.class_count, 'class', 'classes') + ' · ' +
    countLabel(file.method_count, 'method') + ' · ' +
    countLabel(file.function_count, 'function') + '</div>' +
    '<p>' + (open ? 'Symbols are visible under this file. Select one to see details and relations.' :
      'Expand this file to see its symbols and how it is structured.') + '</p>' +
    (top.length ? '<div class="cl-rel"><span>symbols</span>click to reveal</div><div class="cl-d-list">' +
      top.map(s => '<button class="cl-d-link" type="button" data-sym="' + esc(s.id) + '">' +
        esc(s.label) + '<small>' + esc(s.kind) + (s.meta ? ' · ' + esc(String(s.meta)).slice(0,70) : '') + '</small></button>').join('') +
      (symbols.length > top.length ? '<div class="cl-rel"><span>more</span>+' + (symbols.length - top.length) + ' more symbols</div>' : '') +
      '</div>' : '') +
    '<div class="cl-d-action">' +
    actionButton('cl-d-file-card', open ? 'Collapse symbols' : 'Expand symbols', true) + '</div>';
  detail.classList.add('open');
  const button = document.getElementById('cl-d-file-card');
  if (button) button.onclick = () => {
    toggleFile(file.path);
    showFileCard(file);
  };
  detailBody.querySelectorAll('[data-sym]').forEach(btn => {
    btn.onclick = () => revealNode(btn.getAttribute('data-sym') || '');
  });
}

function showDetail(nodeId) {
  if (!detail) return;
  state.selected = nodeId;
  const node = byId.get(nodeId);
  if (!node) return;
  placeDetail();
  const where = node.file ? node.file + (node.lines ? ':' + node.lines : '') : '';
  let html = '<div class="cl-d-kind"><i style="background:' +
    (KIND_COLORS[node.kind] || '#6b7280') + '"></i>' + esc(node.kind) +
    (node.package ? ' · ' + esc(packageLabel(node.package)) : '') + '</div>' +
    '<h2>' + esc(node.qualname || node.label) + '</h2>' +
    (where ? '<div class="cl-d-file">' + esc(where) + '</div>' : '') +
    (node.signature ? '<pre>' + esc(node.signature) + '</pre>' : '') +
    (node.doc ? '<p>' + esc(node.doc) + '</p>' : '') +
    relationRows(node);
  const cls = classById.get(node.id);
  if (cls) {
    const open = state.expanded.has(node.id);
    html += '<div class="cl-rel"><span>class</span>' + cls.methods.length +
      ' methods · ' + (open ? 'shown' : 'hidden') + '</div>';
  }
  const mod = moduleById.get(node.id);
  if (mod) {
    const file = ownerFile.get(node.id);
    const open = state.expanded.has(node.id);
    html += '<div class="cl-rel"><span>module</span>' +
      (file ? file.functions.length + ' functions · ' + (open ? 'shown' : 'hidden') : '') + '</div>';
  }
  html += '<div class="cl-d-action">' + actionButton('cl-d-reveal', 'Reveal in graph', true);
  if (cls || mod) {
    const open = state.expanded.has(node.id);
    html += actionButton('cl-d-toggle', open ? 'Hide members' : 'Show members', false);
  }
  if (node.kind === 'file') {
    const open = state.expandedFiles.has(node.file);
    html += actionButton('cl-d-file', open ? 'Collapse symbols' : 'Expand symbols', false);
  }
  html += '</div>';
  detailBody.innerHTML = html;
  detail.classList.add('open');
  const reveal = document.getElementById('cl-d-reveal');
  if (reveal) {
    reveal.onclick = () => focusNode(node.id);
  }
  const toggle = document.getElementById('cl-d-toggle');
  if (toggle) toggle.onclick = () => toggleExpanded(node.id);
  const fileToggle = document.getElementById('cl-d-file');
  if (fileToggle) fileToggle.onclick = () => toggleFile(node.file);
}

function hideDetail() {
  if (detail) detail.classList.remove('open');
  state.selected = null;
}

function renderResults(matches) {
  if (!resultsEl) return;
  if (!matches.length) {
    resultsEl.innerHTML = '<div class="cl-result-empty">No matching symbol</div>';
    resultsEl.hidden = false;
    return;
  }
  resultsEl.innerHTML = matches.slice(0, 8).map(node => (
    '<button class="cl-result" type="button" data-id="' + esc(node.id) + '">' +
    '<span class="cl-result-kind">' + esc(node.kind) + '</span>' +
    '<b>' + esc(node.qualname || node.label) + '</b>' +
    '<span>' + esc(node.file || '') + (node.lines ? ':' + esc(node.lines) : '') + '</span>' +
    '</button>'
  )).join('');
  resultsEl.hidden = false;
  resultsEl.querySelectorAll('button[data-id]').forEach(button => {
    button.onclick = () => revealNode(button.dataset.id);
  });
}

function searchScore(node, query) {
  const name = String(node.name || '').toLowerCase();
  const qualname = String(node.qualname || '').toLowerCase();
  const file = String(node.file || '').toLowerCase();
  if (name === query) return 0;
  if (name.startsWith(query)) return 1;
  if (name.indexOf(query) !== -1) return 2;
  if (qualname.endsWith('.' + query)) return 3;
  if (qualname.indexOf(query) !== -1) return 4;
  if (file.indexOf(query) !== -1) return 5;
  return 6;
}

function runSearch() {
  if (!searchEl) return;
  const query = searchEl.value.trim().toLowerCase();
  if (!query) {
    hideResults();
    network.unselectAll();
    // Restore the normal package/file/symbol summary instead of leaving the
    // last match count in the status bar.
    updateChrome(visibleNodeIds());
    return;
  }
  const matches = model.nodes.filter(node => node.search.indexOf(query) !== -1);
  // Packages are meta cards rather than real graph nodes, so add them to the
  // result list explicitly; otherwise searching "src/controllers" finds files
  // but never the package card that contains them.
  tree.packages.forEach(pkg => {
    const haystack = (pkg.name + ' ' + pkg.label).toLowerCase();
    if (haystack.indexOf(query) === -1) return;
    matches.push({
      id: pkg.id,
      kind: 'package',
      name: pkg.name,
      qualname: pkg.label,
      file: '',
      lines: '',
      search: haystack,
    });
  });
  matches.sort((a, b) => {
    const byScore = searchScore(a, query) - searchScore(b, query);
    if (byScore) return byScore;
    const byName = String(a.name || '').length - String(b.name || '').length;
    if (byName) return byName;
    return String(a.qualname || '').localeCompare(String(b.qualname || ''));
  });
  renderResults(matches);
  setStatus(countLabel(matches.length, 'match', 'matches'));
}

network.on('click', params => {
  hideHint();
  hideResults();
  if (!params.nodes || !params.nodes.length) {
    hideDetail();
    return;
  }
  const id = params.nodes[0];
  const pkg = packageByMeta.get(id);
  if (pkg) {
    togglePackage(pkg.name);
    showPackageCard(pkg);
    return;
  }
  const file = fileByMeta.get(id);
  if (file) {
    toggleFile(file.path);
    showFileCard(file);
    return;
  }
  if (classById.has(id) || moduleById.has(id)) {
    toggleExpanded(id);
    showDetail(id);
    return;
  }
  if (byId.has(id)) showDetail(id);
});

network.on('selectNode', params => {
  if (params.nodes && params.nodes.length) {
    const id = params.nodes[0];
    if (byId.has(id)) showDetail(id);
  }
});

const tourPanel = document.getElementById('cl-tour-panel');
const tourTitle = document.getElementById('cl-tour-title');
const tourStepEl = document.getElementById('cl-tour-step');
const tourBody = document.getElementById('cl-tour-body');
const tourPrev = document.getElementById('cl-tour-prev');
const tourNext = document.getElementById('cl-tour-next');
const tourClose = document.getElementById('cl-tour-close');
const tourBtn = document.getElementById('cl-tour');
const tour = { steps: [], index: 0, active: false };

function buildTourSteps() {
  const pkgs = (tree.packages || []).slice().sort((a,b) => (b.symbol_count-a.symbol_count) || (b.file_count-a.file_count) || a.name.localeCompare(b.name));
  const topPkgs = pkgs.slice(0, 4);
  const steps = [];
  steps.push({
    title: 'Start with the big picture',
    body: '<p>This map shows the codebase as an architecture, not as raw code.</p><ul>' +
      '<li><b>Packages</b> are the top-level areas.</li>' +
      '<li><b>Files</b> show where responsibilities live.</li>' +
      '<li><b>Symbols</b> (classes/functions) appear when you open a file.</li>' +
      '</ul><p>Use <b>Overview</b> anytime to come back to this view.</p>',
    run: () => { showOverview(); hideDetail(); }
  });
  topPkgs.forEach((pkg, i) => {
    const files = (pkg.files || []).slice().sort((a,b) => (b.symbol_count-a.symbol_count) || a.path.localeCompare(b.path));
    const keyFiles = files.slice(0, 3).map(f => '<li><code>' + esc(f.label) + '</code> · ' + countLabel(f.symbol_count,'symbol') + '</li>').join('');
    steps.push({
      title: 'Area ' + (i+1) + ': ' + packageLabel(pkg.name),
      body: '<p><b>' + esc(packageLabel(pkg.name)) + '</b> contains ' + countLabel(pkg.file_count,'file') + ' and ' + countLabel(pkg.symbol_count,'symbol') + '.</p>' +
        (keyFiles ? '<p>Key files:</p><ul>' + keyFiles + '</ul>' : '<p>Open this package to inspect its files.</p>') +
        '<p>Click a file in the graph or details panel to drill down.</p>',
      run: () => { focusTarget({ kind: 'package', name: pkg.name }); showPackageCard(pkg); }
    });
  });
  const relationKinds = [];
  ['CALLS','IMPORTS','INHERITS'].forEach(k => { if ((model.relations && ((model.relations.files||[]).some(r=>r.rel_kind===k) || (model.relations.packages||[]).some(r=>r.rel_kind===k)))) relationKinds.push(k); });
  if (relationKinds.length) {
    steps.push({
      title: 'See how parts connect',
      body: '<p>Relations show real dependencies between parts of the codebase.</p><ul>' +
        (relationKinds.indexOf('CALLS')>-1 ? '<li><b>Calls</b> shows runtime usage.</li>' : '') +
        (relationKinds.indexOf('IMPORTS')>-1 ? '<li><b>Imports</b> shows module dependencies.</li>' : '') +
        (relationKinds.indexOf('INHERITS')>-1 ? '<li><b>Inherits</b> shows class relationships.</li>' : '') +
        '</ul><p>Turn them on only when you need them to avoid clutter.</p>',
      run: () => {
        state.relations.clear();
        relationKinds.forEach(k => state.relations.add(k));
        syncRelationInputs();
        refreshRelations();
        const p = topPkgs[0];
        if (p) { focusTarget({ kind: 'package', name: p.name }); showPackageCard(p); }
      }
    });
  }
  steps.push({
    title: 'Explore on your own',
    body: '<p>You now have the full map.</p><ul>' +
      '<li>Use <b>search</b> to jump to a file/class/function.</li>' +
      '<li>Click nodes for details, signature, docs, and relations.</li>' +
      '<li>Use <b>Relations</b> to answer “what depends on what?”.</li>' +
      '<li>Use <b>Overview</b>/<b>Collapse all</b> to reset.</li>' +
      '</ul><p>This graph is the fastest way to understand the project structure.</p>',
    run: () => { showOverview(); hideDetail(); }
  });
  return steps;
}

function renderTour() {
  if (!tourPanel) return;
  const steps = tour.steps;
  if (!steps.length) return;
  const step = steps[tour.index];
  tourTitle.textContent = step.title;
  tourStepEl.textContent = 'Step ' + (tour.index + 1) + ' of ' + steps.length;
  tourBody.innerHTML = step.body;
  tourPrev.disabled = tour.index === 0;
  tourNext.textContent = tour.index === steps.length - 1 ? 'Finish' : 'Next';
  tourPanel.hidden = false;
}

function goTour(delta) {
  const next = tour.index + delta;
  if (next < 0 || next >= tour.steps.length) { endTour(); return; }
  tour.index = next;
  const step = tour.steps[tour.index];
  try { if (step && step.run) step.run(); } catch (e) { console.error(e); }
  renderTour();
}

function startTour(startIndex) {
  tour.steps = buildTourSteps();
  tour.index = Math.max(0, Math.min(startIndex || 0, tour.steps.length - 1));
  tour.active = true;
  const step = tour.steps[tour.index];
  try { if (step && step.run) step.run(); } catch (e) { console.error(e); }
  renderTour();
}

function endTour() {
  tour.active = false;
  if (tourPanel) tourPanel.hidden = true;
}

if (tourBtn) tourBtn.onclick = () => { if (tour.active && tourPanel && !tourPanel.hidden) { endTour(); } else { startTour(0); } };
if (tourClose) tourClose.onclick = endTour;
if (tourPrev) tourPrev.onclick = () => goTour(-1);
if (tourNext) tourNext.onclick = () => goTour(1);

if (detailClose) detailClose.onclick = () => {
  hideDetail();
  network.unselectAll();
};

function syncRelationInputs() {
  relationInputs.forEach(input => {
    input.checked = state.relations.has(input.dataset.rel);
  });
}

if (relationsBtn) {
  relationsBtn.onclick = event => {
    event.stopPropagation();
    if (!relationsPanel) return;
    relationsPanel.hidden = !relationsPanel.hidden;
    relationsBtn.setAttribute('aria-expanded', String(!relationsPanel.hidden));
  };
}
relationInputs.forEach(input => {
  input.addEventListener('change', () => {
    if (input.checked) state.relations.add(input.dataset.rel);
    else state.relations.delete(input.dataset.rel);
    refreshRelations();
  });
});
if (relationLabelsInput) {
  relationLabelsInput.addEventListener('change', () => {
    state.edgeLabels = !!relationLabelsInput.checked;
    refreshRelations();
  });
}
if (relationClear) {
  relationClear.onclick = () => {
    state.relations.clear();
    syncRelationInputs();
    refreshRelations();
  };
}

const labelsEl = document.getElementById('cl-labels');
if (labelsEl) {
  labelsEl.addEventListener('change', () => {
    state.labels = !!labelsEl.checked;
    applyLabels();
    network.redraw();
  });
}

const overviewBtn = document.getElementById('cl-overview');
if (overviewBtn) overviewBtn.onclick = showOverview;
if (collapseBtn) collapseBtn.onclick = collapseAll;

const fit = document.getElementById('cl-fit');
if (fit) {
  fit.onclick = () => {
    const visible = visibleNodeIds();
    network.fit({
      nodes: Array.from(visible),
      animation: { duration: reduced ? 0 : 360, easingFunction: 'easeInOutQuad' },
    });
  };
}

const zoomIn = document.getElementById('cl-zoom-in');
if (zoomIn) {
  zoomIn.onclick = () => network.moveTo({
    scale: network.getScale() * 1.22,
    animation: { duration: 180 },
  });
}

const zoomOut = document.getElementById('cl-zoom-out');
if (zoomOut) {
  zoomOut.onclick = () => network.moveTo({
    scale: network.getScale() / 1.22,
    animation: { duration: 180 },
  });
}

if (searchEl) {
  searchEl.addEventListener('focus', hideHint);
  searchEl.addEventListener('input', () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(runSearch, 170);
  });
  searchEl.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      const first = resultsEl && resultsEl.querySelector('button[data-id]');
      if (first) revealNode(first.dataset.id);
    }
    if (event.key === 'Escape') {
      searchEl.value = '';
      hideResults();
      network.unselectAll();
      hideDetail();
      updateChrome(visibleNodeIds());
    }
  });
}

document.addEventListener('click', event => {
  if (relationsPanel && !relationsPanel.hidden) {
    const wrap = relationsPanel.closest('.cl-relwrap');
    if (!wrap || !wrap.contains(event.target)) relationsPanel.hidden = true;
  }
  if (!resultsEl || resultsEl.hidden) return;
  if (searchEl && searchEl.parentElement && searchEl.parentElement.contains(event.target)) return;
  hideResults();
});

document.addEventListener('keydown', event => {
  if (event.target && /INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) return;
  if (event.key === 'f' || event.key === 'F') {
    event.preventDefault();
    network.fit({
      nodes: Array.from(visibleNodeIds()),
      animation: { duration: reduced ? 0 : 320 },
    });
  }
  if (event.key === 'Escape') {
    if (detail && detail.classList.contains('open')) hideDetail();
    else collapseAll();
  }
});

function placeDetail() {
  if (!detail) return;
  const bar = document.querySelector('.cl-bar');
  const top = bar ? Math.round(bar.getBoundingClientRect().bottom + 12) : 220;
  detail.style.top = Math.max(90, top) + 'px';
}
placeDetail();
window.addEventListener('resize', () => {
  placeDetail();
  network.fit({ nodes: Array.from(visibleNodeIds()) });
});

network.setOptions({ physics: { enabled: false } });
// Start with an architecture overview: packages + files visible, symbols on demand.
if (tree.packages.length) {
  tree.packages.forEach(pkg => {
    if ((pkg.files || []).length) state.expandedPackages.add(pkg.name);
  });
}
applyView();
applyLabels();
showHint();
const initialIds = visibleNodeIds();
if (initialIds.length) network.fit({ nodes: Array.from(initialIds), animation: false });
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
