"""Render a repository graph as a self-contained interactive HTML page.

This keeps the original Pyvis/vis-network renderer, but replaces the drifting
force layout with a deterministic package -> file -> symbol drill-down:

* the first view shows one card per package;
* clicking a package reveals one card per file;
* clicking a file reveals its classes, module and functions;
* calls, imports and inheritance are opt-in and only shown inside a view.

Every visible node is placed on an explicit grid, so the page cannot turn into
a hairball as it grows.  It runs entirely offline: vis-network is inlined by
Pyvis, and no CDN asset is loaded.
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
    "function": "#0f172a",
    "class": "#ffffff",
    "module": "#ffffff",
    "file": "#ffffff",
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
    child is precomputed here so navigation is deterministic and each view can
    be laid out on a tidy grid.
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

    The graph tab keeps these edges hidden until the reader asks for them, so
    the default view is pure hierarchy rather than a hairball.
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
                    "color": "#0f172a",
                    "strokeWidth": 0,
                },
                "shadow": {"enabled": True, "size": 4, "x": 0, "y": 2, "color": "rgba(15,23,42,.10)"},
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
    package_index = {item["id"]: item for item in model["packages"]}
    # Real symbols stay in the data set from the first frame (so search and
    # tooltips always work) but are hidden until a file is opened.
    for node in model["nodes"]:
        kind = node["kind"]
        border = package_colors.get(node["package"], NODE_BORDERS.get(kind, "#475569"))
        base = node["color"]
        if kind == "function":
            background, font_color, border_color, shape = "#eef2ff", "#1e3a8a", "#2563eb", "box"
        elif kind == "class":
            background, font_color, border_color, shape = "#dcfce7", "#14532d", "#16a34a", "hexagon"
        elif kind == "module":
            background, font_color, border_color, shape = "#fef3c7", "#78350f", "#d97706", "box"
        else:
            background, font_color, border_color, shape = base, "#ffffff", border, "box"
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
                "highlight": {"background": "#fde68a", "border": "#0f172a"},
                "hover": {"background": "#f8fafc", "border": "#0f172a"},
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
                "<br><i>Click to open this package</i>"
            ),
            shape="box",
            shapeProperties={"borderRadius": 12},
            font={
                "color": "#0f172a",
                "size": 14,
                "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                "strokeWidth": 0,
            },
            color={
                "background": "#ffffff",
                "border": color,
                "highlight": {"background": "#eef2ff", "border": "#0f172a"},
                "hover": {"background": "#f8fafc", "border": "#0f172a"},
            },
            borderWidth=3,
            borderWidthSelected=4,
            margin=16,
            widthConstraint={"minimum": 178, "maximum": 232},
            shadow={"enabled": True, "size": 10, "x": 0, "y": 4, "color": "rgba(15,23,42,.14)"},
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
                    f"<span style='color:#94a3b8'>{_esc(file['path'])}</span><br>"
                    f"{_plural(file['class_count'], 'class', 'classes')} · "
                    f"{_plural(file['method_count'], 'method')} · "
                    f"{_plural(file['function_count'], 'function')}"
                    "<br><i>Click to open this file</i>"
                ),
                shape="box",
                shapeProperties={"borderRadius": 10},
                font={
                    "color": "#0f172a",
                    "size": 12.5,
                    "face": "-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif",
                    "strokeWidth": 0,
                },
                color={
                    "background": "#ffffff",
                    "border": color,
                    "highlight": {"background": "#eff6ff", "border": "#0f172a"},
                    "hover": {"background": "#f8fafc", "border": "#0f172a"},
                },
                borderWidth=1.6,
                borderWidthSelected=3,
                margin=10,
                widthConstraint={"minimum": 158, "maximum": 216},
                shadow={"enabled": True, "size": 5, "x": 0, "y": 2, "color": "rgba(15,23,42,.10)"},
                hidden=True,
                meta=True,
                kind="file",
                package=package["name"],
                file=file["path"],
            )
            # Tree edges are only used inside a file view.
            for item in file["classes"]:
                net.add_edge(
                    file["id"],
                    item["id"],
                    id=_meta_tree_edge(file["id"], item["id"]),
                    kind="TREE",
                    hidden=True,
                    width=1.4,
                    color={"color": "#cbd5e1", "highlight": "#64748b", "hover": "#94a3b8"},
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
                        color={"color": "#dbe3ef", "highlight": "#64748b", "hover": "#94a3b8"},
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
                    color={"color": "#cbd5e1", "highlight": "#64748b", "hover": "#94a3b8"},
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
                        color={"color": "#dbe3ef", "highlight": "#64748b", "hover": "#94a3b8"},
                        arrows={"to": {"enabled": False}},
                        smooth={"enabled": True, "type": "continuous", "roundness": 0.1},
                    )

    # Aggregated architecture edges, hidden until the Relations switch is on.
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
                font={"size": 10, "color": "#475569", "strokeWidth": 3, "strokeColor": "#ffffff"},
                color={"color": color, "highlight": "#0f172a", "hover": color},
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
            "color": {"color": color, "highlight": "#0f172a", "hover": color},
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
            options.update({"width": 1.2, "dashes": [6, 3]})
        elif kind == "IMPORTS":
            options.update({"width": 1.1, "dashes": [2, 4]})
        elif kind == "INHERITS":
            options.update({"width": 1.7})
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
        "</div>"
    )


def _header_html(repo: str, model: dict[str, Any]) -> str:
    return (
        "<header class='cl-head'>"
        "<div class='cl-title'>"
        "<span class='cl-badge'>Interactive map</span>"
        f"<h1>{_esc(_short(repo, 70))}</h1>"
        "<p>Move from packages to files to symbols. Relations stay hidden until "
        "you ask for them, so every view stays readable.</p>"
        "</div>"
        f"{_stats_html(model)}"
        "</header>"
    )


def _toolbar_html(model: dict[str, Any]) -> str:
    return (
        "<div class='cl-bar'>"
        "<button id='cl-back' class='cl-btn cl-back' type='button' "
        "title='Go up one level' disabled>&#8592; Back</button>"
        "<nav id='cl-breadcrumb' class='cl-breadcrumb' aria-label='Graph location'>"
        "<button class='cl-crumb cl-crumb-root is-current' type='button' "
        "data-level='overview'>Packages</button></nav>"
        "<div class='cl-search'>"
        "<span class='cl-search-icon' aria-hidden='true'>&#9906;</span>"
        "<input id='cl-search' type='search' autocomplete='off' "
        "placeholder='Find a file, class or function...' aria-label='Search the graph'>"
        "<div id='cl-results' class='cl-results' role='listbox' hidden></div>"
        "</div>"
        "<div class='cl-actions'>"
        "<label class='cl-toggle' title='Show calls, imports and inheritance for this view'>"
        "<input type='checkbox' id='cl-relations'> Relations</label>"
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
        "<span class='cl-legend-note'>Relations off by default</span>"
        "</div>"
        "<aside id='cl-detail' aria-live='polite' aria-label='Symbol details'>"
        "<button id='cl-detail-close' class='cl-close' type='button' "
        "aria-label='Close details'>&times;</button>"
        "<div id='cl-detail-body'></div>"
        "</aside>"
        "<div id='cl-ripple' aria-hidden='true'></div>"
        "<div id='cl-hint'><b>Click a card</b> to drill down &middot; Back "
        "returns one level &middot; search jumps to a symbol.</div>"
    )


def _css() -> str:
    return """
:root{
  --ink:#0f172a;--muted:#64748b;--line:#dbe3ef;--bg:#f6f8fb;--card:#fff;
  --accent:#4f46e5;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;overflow:hidden;background:var(--bg);
  color:var(--ink);font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.cl-head{flex:0 0 auto;display:flex;gap:18px;justify-content:space-between;
  align-items:center;flex-wrap:wrap;padding:13px 20px;
  background:linear-gradient(135deg,#0f172a 0%,#1e293b 58%,#312e81 100%);
  color:#f8fafc;z-index:6}
.cl-title{min-width:0}
.cl-badge{display:inline-block;font-size:9px;letter-spacing:.13em;text-transform:uppercase;
  color:#c7d2fe;border:1px solid rgba(199,210,254,.32);
  background:rgba(99,102,241,.18);border-radius:999px;padding:2px 8px;margin-bottom:4px}
.cl-title h1{margin:0;font-size:19px;letter-spacing:-.02em;font-weight:650}
.cl-title p{margin:2px 0 0;color:#cbd5e1;font-size:11.5px;max-width:720px}
.cl-stats{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.cl-stats span{display:inline-flex;align-items:center;gap:4px;
  background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.14);
  color:#dbe4f0;font-size:10.5px;border-radius:999px;padding:4px 10px}
.cl-stats b{color:#fff;font-size:13px;margin-right:2px}
.cl-bar{flex:0 0 auto;display:flex;align-items:center;gap:8px;padding:8px 16px;
  background:var(--card);border-bottom:1px solid var(--line);z-index:7;
  box-shadow:0 2px 10px rgba(15,23,42,.04);flex-wrap:nowrap}
.cl-back{padding:0 11px 0 9px}
.cl-btn{height:32px;padding:0 11px;border:1px solid var(--line);border-radius:8px;
  background:#fff;color:#334155;font:inherit;font-size:12px;cursor:pointer;
  white-space:nowrap;transition:background .15s,border-color .15s,transform .1s,box-shadow .15s}
.cl-btn:hover{border-color:#94a3b8;background:#f8fafc}
.cl-btn:active{transform:translateY(1px)}
.cl-btn:disabled{opacity:.42;cursor:default;background:#f8fafc}
.cl-icon{width:32px;padding:0;font-size:15px;line-height:1;color:#475569}
.cl-zoomgroup{display:inline-flex;border:1px solid var(--line);border-radius:8px;
  overflow:hidden;background:#fff}
.cl-zoomgroup .cl-btn{border:0;border-radius:0}
.cl-zoomgroup .cl-btn + .cl-btn{border-left:1px solid var(--line)}
.cl-breadcrumb{display:flex;align-items:center;gap:1px;flex:0 1 auto;min-width:0;
  max-width:34%;overflow:hidden;background:#f8fafc;border:1px solid var(--line);
  border-radius:9px;padding:3px 5px}
.cl-crumb{border:0;background:transparent;font:inherit;font-size:12px;color:#475569;
  padding:3px 7px;border-radius:6px;cursor:pointer;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;max-width:170px}
.cl-crumb:hover{background:#eef2ff;color:#1d4ed8}
.cl-crumb.is-current{color:#0f172a;font-weight:600;cursor:default}
.cl-crumb-sep{color:#cbd5e1;font-size:11px;flex:0 0 auto}
.cl-search{position:relative;flex:1 1 220px;max-width:340px;min-width:150px}
.cl-search-icon{position:absolute;left:10px;top:50%;transform:translateY(-50%);
  color:#94a3b8;font-size:13px;pointer-events:none}
.cl-search input{width:100%;padding:7px 11px 7px 28px;border:1px solid var(--line);
  border-radius:8px;font:inherit;background:#fff;color:var(--ink);outline:none;
  transition:border-color .15s,box-shadow .15s}
.cl-search input:focus{border-color:#a5b4fc;box-shadow:0 0 0 3px rgba(79,70,229,.13)}
.cl-results{position:absolute;top:calc(100% + 6px);left:0;right:0;background:#fff;
  border:1px solid var(--line);border-radius:10px;box-shadow:0 18px 40px rgba(15,23,42,.18);
  max-height:300px;overflow:auto;padding:4px;z-index:30}
.cl-results[hidden]{display:none}
.cl-result{display:block;width:100%;text-align:left;border:0;background:transparent;
  border-radius:7px;padding:6px 8px;cursor:pointer;font:inherit}
.cl-result:hover{background:#f1f5f9}
.cl-result b{display:block;font-size:12px;color:#0f172a}
.cl-result span{font-size:10.5px;color:#94a3b8}
.cl-result .cl-result-kind{display:inline-block;font-size:9px;text-transform:uppercase;
  letter-spacing:.06em;color:#6366f1;margin-right:4px}
.cl-result-empty{padding:8px;color:#94a3b8;font-size:11.5px}
.cl-actions{display:flex;align-items:center;gap:6px;margin-left:auto;flex-wrap:nowrap}
.cl-toggle{display:inline-flex;gap:4px;align-items:center;background:#fff;
  border:1px solid var(--line);border-radius:999px;padding:4px 10px;cursor:pointer;
  user-select:none;font-size:11px;color:#475569;transition:background .15s,border-color .15s}
.cl-toggle:hover{border-color:#cbd5e1;background:#f8fafc}
.cl-toggle input{accent-color:var(--accent);margin:0}
.cl-status{color:var(--muted);font-size:10.5px;white-space:nowrap;padding-left:2px}
.cl-legend-card{position:fixed;left:16px;bottom:14px;display:flex;gap:10px;
  align-items:center;flex-wrap:wrap;background:rgba(255,255,255,.95);
  border:1px solid var(--line);border-radius:10px;padding:6px 10px;
  font-size:10.5px;color:#475569;z-index:8;
  box-shadow:0 8px 24px rgba(15,23,42,.08);max-width:calc(100vw - 32px)}
.cl-legend-card span{display:inline-flex;align-items:center;white-space:nowrap}
.cl-legend-sep{width:1px;height:14px;background:var(--line)}
.cl-legend-note{color:#94a3b8}
.cl-sw{display:inline-block;width:11px;height:11px;margin-right:5px;
  border:1px solid rgba(15,23,42,.16);vertical-align:-1px}
.cl-sw.pkg{width:13px;height:10px;border-radius:3px;background:#fff;
  border:2px solid #6366f1}
.cl-sw.square{border-radius:2px;background:#fff;border-color:#94a3b8}
.cl-sw.hex{background:#16a34a;border:0;
  clip-path:polygon(25% 4%,75% 4%,100% 50%,75% 96%,25% 96%,0 50%)}
.cl-sw.pill{width:14px;height:8px;border-radius:999px;background:#eef2ff;
  border:1px solid #2563eb}
body>.card{flex:1 1 auto;min-height:0;width:100%!important;border:0!important;
  background:transparent!important;display:flex;float:none!important}
body>.card>.card-body#mynetwork{flex:1 1 auto;width:100%!important;height:100%!important;
  float:none!important;border:0!important;position:relative!important;
  background-color:#fbfcfe!important;
  background-image:radial-gradient(#dbe3ef 1px,transparent 1px);
  background-size:24px 24px;transition:opacity .12s ease}
#mynetwork.cl-fading{opacity:0}
#mynetwork canvas{outline:none}
#loadingBar{display:none!important}
.vis-tooltip{max-width:390px!important;white-space:normal!important;
  background:#0f172a!important;color:#f8fafc!important;border:0!important;
  border-radius:9px!important;padding:8px 10px!important;
  font:12px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif!important;
  box-shadow:0 12px 30px rgba(15,23,42,.32)!important}
.vis-tooltip b{color:#fff}
#cl-detail{position:fixed;right:16px;top:220px;bottom:16px;width:352px;
  max-width:calc(100vw - 32px);overflow:auto;background:#fff;border:1px solid var(--line);
  border-radius:14px;box-shadow:0 20px 50px rgba(15,23,42,.22);padding:16px;
  z-index:12;display:block;opacity:0;transform:translateY(10px) scale(.985);
  pointer-events:none;transition:opacity .18s ease,transform .18s ease}
#cl-detail.open{opacity:1;transform:none;pointer-events:auto}
#cl-ripple{position:fixed;inset:0;pointer-events:none;z-index:9;overflow:hidden}
.cl-ripple-dot{position:absolute;width:28px;height:28px;margin:-14px 0 0 -14px;
  border-radius:50%;border:2px solid #4f46e5;background:rgba(79,70,229,.12);
  animation:cl-ripple .7s ease-out forwards}
@keyframes cl-ripple{
  0%{transform:scale(.35);opacity:.85}
  100%{transform:scale(3.4);opacity:0}
}
#cl-hint{position:fixed;left:50%;bottom:56px;transform:translateX(-50%) translateY(8px);
  background:rgba(15,23,42,.93);color:#e2e8f0;border-radius:999px;padding:8px 16px;
  font-size:11.5px;box-shadow:0 10px 30px rgba(15,23,42,.25);z-index:9;opacity:0;
  pointer-events:none;transition:opacity .3s,transform .3s;white-space:nowrap;
  max-width:calc(100vw - 24px);overflow:hidden;text-overflow:ellipsis}
#cl-hint.show{opacity:1;transform:translateX(-50%)}
#cl-hint b{color:#fff}
#cl-detail h2{margin:2px 30px 4px 0;font-size:16px;word-break:break-word}
#cl-detail .cl-d-kind{display:flex;align-items:center;gap:6px;color:#94a3b8;
  font-size:10.5px;text-transform:uppercase;letter-spacing:.05em}
#cl-detail .cl-d-kind i{width:8px;height:8px;border-radius:2px;flex:0 0 auto}
#cl-detail .cl-d-file{color:var(--muted);font-size:11.5px;word-break:break-word;
  margin-bottom:8px}
#cl-detail pre{white-space:pre-wrap;word-break:break-word;background:#f8fafc;
  border:1px solid var(--line);border-radius:7px;padding:7px 9px;font-size:11px;
  color:#1e3a8a;margin:8px 0}
#cl-detail p{margin:8px 0;color:#475569;font-size:12px}
#cl-detail .cl-rel{font-size:11.5px;color:#475569;margin:5px 0;word-break:break-word;
  background:#f8fafc;border:1px solid #eef2f7;border-radius:7px;padding:5px 8px}
#cl-detail .cl-rel span{color:#94a3b8;text-transform:uppercase;font-size:9.5px;
  letter-spacing:.05em;margin-right:4px}
#cl-detail .cl-d-action{display:flex;gap:6px;flex-wrap:wrap;margin-top:12px}
.cl-close{position:absolute;right:10px;top:8px;width:26px;height:26px;
  border:1px solid var(--line);border-radius:7px;background:#fff;color:#475569;
  font-size:16px;line-height:1;cursor:pointer;padding:0}
.cl-close:hover{background:#f8fafc}
#cl-empty{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;
  flex-direction:column;gap:6px;color:var(--muted);text-align:center;padding:24px;
  background:var(--bg);z-index:20}
#cl-empty b{color:var(--ink);font-size:16px}
@media(max-width:1000px){
  .cl-title p{display:none}
  .cl-breadcrumb{max-width:27%}
  .cl-status{display:none}
}
@media(max-width:780px){
  .cl-head{padding:10px 12px}
  .cl-bar{padding:7px 12px;flex-wrap:wrap}
  .cl-search{order:4;flex-basis:100%;max-width:none}
  .cl-breadcrumb{max-width:50%}
  .cl-actions{gap:4px}
  .cl-legend-card{display:none}
  #cl-detail{top:150px;right:8px;bottom:8px;width:min(352px,calc(100vw - 16px))}
  #cl-hint{font-size:10.5px;bottom:12px}
}
@media(prefers-reduced-motion:reduce){
  *,*::before,*::after{animation-duration:.001s!important;transition-duration:.001s!important}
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
      (cls.methods || []).forEach(method => ownerClass.set(method.id, cls.id));
      (cls.methods || []).forEach(method => ownerFile.set(method.id, file));
    });
    if (file.module) {
      moduleById.set(file.module.id, file.module);
      ownerFile.set(file.module.id, file);
    }
    file.functions.forEach(fn => ownerFile.set(fn.id, file));
  });
});

const REL_KINDS = new Set(['CALLS', 'IMPORTS', 'INHERITS']);
const LABEL_SIZE = { package: 14, file: 12.5, module: 12.5, class: 12.5, function: 12 };
const state = {
  level: 'overview',
  packageName: null,
  filePath: null,
  relations: false,
  labels: true,
  expanded: new Set(),
  selected: null,
};
const reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
const statusEl = document.getElementById('cl-status');
const searchEl = document.getElementById('cl-search');
const resultsEl = document.getElementById('cl-results');
const detail = document.getElementById('cl-detail');
const detailBody = document.getElementById('cl-detail-body');
const detailClose = document.getElementById('cl-detail-close');
const breadcrumb = document.getElementById('cl-breadcrumb');
const backBtn = document.getElementById('cl-back');
const relationsEl = document.getElementById('cl-relations');
const hintEl = document.getElementById('cl-hint');
const rippleLayer = document.getElementById('cl-ripple');
let searchTimer = null;
let hintTimer = null;
let viewToken = 0;
let activeView = null;

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, char => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  ));
}

function treeEdgeId(parent, child) {
  return 'meta:tree:' + parent + '->' + child;
}

function packageLabel(pkg) {
  return pkg === '(root)' ? 'root' : pkg;
}

function setStatus(text) {
  if (statusEl) statusEl.textContent = text;
}

function countLabel(count, one, many) {
  return count + ' ' + (count === 1 ? one : (many || one + 's'));
}

function showHint() {
  if (!hintEl) return;
  hintEl.classList.add('show');
  window.clearTimeout(hintTimer);
  hintTimer = window.setTimeout(hideHint, 9000);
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

function rippleAt(nodeId) {
  if (!rippleLayer || reduced) return;
  try {
    const position = network.getPosition(nodeId);
    if (!position) return;
    let point = null;
    if (typeof network.canvasToDOM === 'function') {
      point = network.canvasToDOM(position);
    }
    if (!point) {
      const frame = (network.canvas && network.canvas.frame && network.canvas.frame.canvas) ||
        document.getElementById('mynetwork');
      const rect = frame.getBoundingClientRect();
      point = { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
    }
    const dot = document.createElement('span');
    dot.className = 'cl-ripple-dot';
    dot.style.left = Math.round(point.x) + 'px';
    dot.style.top = Math.round(point.y) + 'px';
    rippleLayer.appendChild(dot);
    window.setTimeout(() => dot.remove(), 900);
  } catch (error) {
    /* decorative only */
  }
}

function isVisible(id) {
  const node = nodes.get(id);
  return !!node && !node.hidden;
}

function currentView() {
  if (state.level === 'overview') {
    return {
      level: 'overview',
      nodes: tree.packages.map(pkg => pkg.id),
      treeEdges: [],
      packageName: null,
      package: null,
      file: null,
    };
  }
  if (state.level === 'package') {
    const pkg = packageByName.get(state.packageName);
    if (!pkg) return currentViewOverview();
    return {
      level: 'package',
      nodes: pkg.files.map(file => file.id),
      treeEdges: [],
      packageName: pkg.name,
      package: pkg,
      file: null,
    };
  }
  const file = fileByPath.get(state.filePath);
  if (!file) return currentViewOverview();
  const ids = [file.id];
  const treeEdges = [];
  file.classes.forEach(cls => {
    ids.push(cls.id);
    treeEdges.push(treeEdgeId(file.id, cls.id));
    if (state.expanded.has(cls.id)) {
      cls.methods.forEach(method => {
        ids.push(method.id);
        treeEdges.push(treeEdgeId(cls.id, method.id));
      });
    }
  });
  if (file.functions.length) {
    if (file.module) {
      ids.push(file.module.id);
      treeEdges.push(treeEdgeId(file.id, file.module.id));
      if (state.expanded.has(file.module.id)) {
        file.functions.forEach(fn => {
          ids.push(fn.id);
          treeEdges.push(treeEdgeId(file.module.id, fn.id));
        });
      }
    } else {
      file.functions.forEach(fn => {
        ids.push(fn.id);
        treeEdges.push(treeEdgeId(file.id, fn.id));
      });
    }
  }
  return {
    level: 'file',
    nodes: ids,
    treeEdges,
    packageName: file.package,
    package: packageByName.get(file.package),
    file,
  };
}

function currentViewOverview() {
  return {
    level: 'overview',
    nodes: tree.packages.map(pkg => pkg.id),
    treeEdges: [],
    packageName: null,
    package: null,
    file: null,
  };
}

function gridPositions(items, gapX, gapY, maxCols) {
  const count = items.length;
  const cols = Math.max(1, Math.min(maxCols || 4, Math.ceil(Math.sqrt(count * 1.35))));
  const rows = Math.ceil(count / cols);
  const positions = {};
  items.forEach((item, index) => {
    const row = Math.floor(index / cols);
    const col = index % cols;
    const inRow = Math.min(cols, count - row * cols);
    positions[item.id] = {
      x: (col - (inRow - 1) / 2) * gapX,
      y: (row - (rows - 1) / 2) * gapY,
    };
  });
  return positions;
}

function memberColumns(count) {
  if (count <= 6) return 1;
  if (count <= 12) return 2;
  if (count <= 20) return 3;
  return 4;
}

function placeMembers(positions, members, centerX, startY) {
  if (!members.length) return;
  const cols = memberColumns(members.length);
  const gapX = 180;
  const gapY = 48;
  members.forEach((member, index) => {
    const row = Math.floor(index / cols);
    const col = index % cols;
    const inRow = Math.min(cols, members.length - row * cols);
    positions[member.id] = {
      x: centerX + (col - (inRow - 1) / 2) * gapX,
      y: startY + row * gapY,
    };
  });
}

function filePositions(file) {
  const positions = {};
  positions[file.id] = { x: 0, y: -190 };

  const groups = [];
  file.classes.forEach(cls => groups.push({
    kind: 'class',
    node: cls,
    members: cls.methods || [],
    expanded: state.expanded.has(cls.id),
  }));
  if (file.functions.length) {
    if (file.module) {
      groups.push({
        kind: 'module',
        node: { id: file.module.id, label: file.module.label },
        members: file.functions,
        expanded: state.expanded.has(file.module.id),
      });
    } else {
      groups.push({
        kind: 'functions',
        node: null,
        members: file.functions,
        expanded: true,
      });
    }
  }

  const groupGap = 70;
  const widths = groups.map(group => {
    const cols = group.expanded ? memberColumns(group.members.length) : 1;
    return Math.max(150, cols * 180);
  });
  const totalWidth = widths.reduce((sum, width) => sum + width, 0) +
    groupGap * Math.max(0, groups.length - 1);
  let cursor = -totalWidth / 2;

  groups.forEach((group, index) => {
    const width = widths[index];
    const centerX = cursor + width / 2;
    if (group.node) {
      positions[group.node.id] = { x: centerX, y: 0 };
    }
    if (group.expanded) {
      placeMembers(positions, group.members, centerX, group.node ? 78 : 30);
    }
    cursor += width + groupGap;
  });
  return positions;
}

function applyLabels() {
  nodes.get().forEach(node => {
    const size = state.labels ? (LABEL_SIZE[node.kind] || 12) : 0;
    const font = Object.assign({}, node.font || {}, { size });
    nodes.update({ id: node.id, font });
  });
}

function applyEdgeVisibility(view, visible) {
  const showTree = new Set(view.treeEdges);
  const showRelations = new Set();
  if (state.relations) {
    if (view.level === 'file') {
      model.edges.forEach(edge => {
        if (!REL_KINDS.has(edge.kind)) return;
        if (visible.has(edge.source) && visible.has(edge.target)) showRelations.add(edge.id);
      });
    } else {
      const rows = view.level === 'overview' ? model.relations.packages : model.relations.files;
      rows.forEach(relation => {
        if (visible.has(relation.source) && visible.has(relation.target)) {
          showRelations.add(relation.id);
        }
      });
    }
  }
  const updates = [];
  edges.get().forEach(edge => {
    const show = showTree.has(edge.id) || showRelations.has(edge.id);
    updates.push({ id: edge.id, hidden: !show });
  });
  edges.update(updates);
}

function updateChrome(view) {
  if (!breadcrumb) return;
  let html = '<button class="cl-crumb cl-crumb-root' +
    (view.level === 'overview' ? ' is-current' : '') +
    '" type="button" data-level="overview">Packages</button>';
  if (view.package) {
    html += '<span class="cl-crumb-sep">/</span>';
    if (view.level === 'package') {
      html += '<span class="cl-crumb is-current">' + esc(packageLabel(view.package.name)) + '</span>';
    } else {
      html += '<button class="cl-crumb" type="button" data-level="package">' +
        esc(packageLabel(view.package.name)) + '</button>';
    }
  }
  if (view.file) {
    html += '<span class="cl-crumb-sep">/</span>' +
      '<span class="cl-crumb is-current">' + esc(view.file.label) + '</span>';
  }
  breadcrumb.innerHTML = html;
  breadcrumb.querySelectorAll('button[data-level]').forEach(button => {
    button.onclick = () => {
      if (button.dataset.level === 'overview') openOverview();
      else if (button.dataset.level === 'package') openPackage(view.packageName);
    };
  });
  if (backBtn) backBtn.disabled = view.level === 'overview';
  if (view.level === 'overview') {
    setStatus(countLabel(tree.packages.length, 'package') + ' · ' +
      countLabel(model.stats.nodes, 'node'));
  } else if (view.level === 'package') {
    setStatus(countLabel(view.package.file_count, 'file') + ' · ' +
      countLabel(view.package.symbol_count, 'symbol'));
  } else {
    const bits = [countLabel(view.file.count, 'symbol')];
    if (view.file.class_count) bits.push(countLabel(view.file.class_count, 'class', 'classes'));
    if (view.file.method_count) bits.push(countLabel(view.file.method_count, 'method'));
    if (view.file.function_count) bits.push(countLabel(view.file.function_count, 'function'));
    setStatus(bits.join(' · '));
  }
  if (relationsEl) {
    const label = relationsEl.closest('label');
    if (label) {
      label.title = view.level === 'overview'
        ? 'Show package-to-package dependencies'
        : view.level === 'package'
        ? 'Show file-to-file dependencies in this package'
        : 'Show calls, imports and inheritance between visible symbols';
    }
  }
}

function applyView(animate) {
  const token = ++viewToken;
  const view = currentView();
  activeView = view;
  const visible = new Set(view.nodes);
  const positions = view.level === 'overview'
    ? gridPositions(view.nodes.map(id => ({ id })), 300, 180, 4)
    : view.level === 'package'
    ? gridPositions(view.nodes.map(id => ({ id })), 260, 140, 5)
    : filePositions(view.file);

  const run = () => {
    if (token !== viewToken) return;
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
    applyEdgeVisibility(view, visible);
    network.setOptions({ physics: { enabled: false } });
    applyLabels();
    network.redraw();
    updateChrome(view);
    placeDetail();
    const ids = Array.from(visible);
    if (!ids.length) return;
    network.fit({
      nodes: ids,
      animation: {
        duration: animate && !reduced ? 520 : 0,
        easingFunction: 'easeInOutCubic',
      },
    });
  };

  if (animate && !reduced) {
    const wrap = document.getElementById('mynetwork');
    if (wrap) wrap.classList.add('cl-fading');
    window.setTimeout(() => {
      if (token !== viewToken) return;
      run();
      window.requestAnimationFrame(() => {
        if (wrap) wrap.classList.remove('cl-fading');
      });
    }, 90);
  } else {
    run();
  }
}

function openOverview() {
  state.level = 'overview';
  state.packageName = null;
  state.filePath = null;
  hideDetail();
  hideResults();
  applyView(true);
}

function openPackage(name) {
  if (!name) return;
  state.level = 'package';
  state.packageName = name;
  state.filePath = null;
  hideDetail();
  hideResults();
  applyView(true);
}

function openFile(path) {
  const file = fileByPath.get(path);
  if (!file) return;
  state.level = 'file';
  state.packageName = file.package;
  state.filePath = file.path;
  if (file.module) state.expanded.add(file.module.id);
  hideDetail();
  hideResults();
  applyView(true);
}

function back() {
  if (state.level === 'file') openPackage(state.packageName);
  else if (state.level === 'package') openOverview();
}

function toggleExpanded(id) {
  if (state.expanded.has(id)) state.expanded.delete(id);
  else state.expanded.add(id);
  applyView(true);
  if (state.selected === id) showDetail(id);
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

function actionButton(id, label, primary) {
  return '<button id="' + id + '" class="cl-btn' + (primary ? ' primary' : '') +
    '" type="button">' + esc(label) + '</button>';
}

function showDetail(nodeId) {
  if (!detail) return;
  state.selected = nodeId;
  const node = byId.get(nodeId);
  if (!node) return;
  placeDetail();
  const where = node.file ? node.file + (node.lines ? ':' + node.lines : '') : '';
  const kindColors = { file: '#64748b', module: '#d97706', class: '#16a34a', function: '#2563eb' };
  let html = '<div class="cl-d-kind"><i style="background:' +
    (kindColors[node.kind] || '#6b7280') + '"></i>' + esc(node.kind) +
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
  if (node.file) html += actionButton('cl-d-open', 'Open file', false);
  html += '</div>';
  detailBody.innerHTML = html;
  detail.classList.add('open');
  const reveal = document.getElementById('cl-d-reveal');
  if (reveal) {
    reveal.onclick = () => {
      network.selectNodes([node.id]);
      network.focus(node.id, {
        scale: Math.max(0.9, Math.min(1.6, network.getScale() * 1.05)),
        animation: { duration: 450, easingFunction: 'easeInOutQuad' },
      });
    };
  }
  const toggle = document.getElementById('cl-d-toggle');
  if (toggle) {
    toggle.onclick = () => toggleExpanded(node.id);
  }
  const open = document.getElementById('cl-d-open');
  if (open) {
    open.onclick = () => openFile(node.file);
  }
}

function showFileSummary(file) {
  if (!detail) return;
  placeDetail();
  detailBody.innerHTML =
    '<div class="cl-d-kind"><i style="background:#64748b"></i>file</div>' +
    '<h2>' + esc(file.label) + '</h2>' +
    '<div class="cl-d-file">' + esc(file.path) + '</div>' +
    '<div class="cl-rel"><span>contents</span>' + file.class_count + ' classes · ' +
    file.method_count + ' methods · ' + file.function_count + ' functions</div>' +
    '<div class="cl-d-action">' + actionButton('cl-d-open-pkg', 'Back to package', true) + '</div>';
  detail.classList.add('open');
  const button = document.getElementById('cl-d-open-pkg');
  if (button) button.onclick = () => openPackage(file.package);
}

function hideDetail() {
  if (detail) detail.classList.remove('open');
  state.selected = null;
}

function navigateToRealNode(id) {
  const node = byId.get(id);
  if (!node) return;
  if (node.kind === 'file') {
    openPackage(node.package);
    window.setTimeout(() => {
      const meta = 'meta:file:' + node.file;
      if (isVisible(meta)) {
        network.selectNodes([meta]);
        network.focus(meta, {
          scale: Math.max(0.7, Math.min(1.25, network.getScale())),
          animation: { duration: 420, easingFunction: 'easeInOutQuad' },
        });
      }
    }, reduced ? 60 : 620);
    return;
  }
  const cls = ownerClass.get(id);
  if (cls) state.expanded.add(cls);
  if (node.kind === 'module') state.expanded.add(id);
  const file = ownerFile.get(id);
  if (file) {
    state.level = 'file';
    state.packageName = file.package;
    state.filePath = file.path;
    if (file.module) state.expanded.add(file.module.id);
    hideDetail();
    hideResults();
    applyView(true);
  }
  window.setTimeout(() => {
    if (!isVisible(id)) return;
    network.selectNodes([id]);
    network.focus(id, {
      scale: Math.max(0.85, Math.min(1.5, network.getScale())),
      animation: { duration: 460, easingFunction: 'easeInOutQuad' },
    });
    showDetail(id);
  }, reduced ? 80 : 640);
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
    button.onclick = () => navigateToRealNode(button.dataset.id);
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
    if (activeView) updateChrome(activeView);
    return;
  }
  const matches = model.nodes
    .filter(node => node.search.indexOf(query) !== -1)
    .sort((a, b) => {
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
    rippleAt(id);
    openPackage(pkg.name);
    return;
  }
  const file = fileByMeta.get(id);
  if (file) {
    rippleAt(id);
    if (state.level === 'file' && state.filePath === file.path) {
      showFileSummary(file);
    } else {
      openFile(file.path);
    }
    return;
  }
  if (classById.has(id) || moduleById.has(id)) {
    rippleAt(id);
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

if (detailClose) detailClose.onclick = () => {
  hideDetail();
  network.unselectAll();
};

if (relationsEl) {
  relationsEl.addEventListener('change', () => {
    state.relations = !!relationsEl.checked;
    if (activeView) applyEdgeVisibility(activeView, new Set(activeView.nodes));
    network.redraw();
  });
}

const labelsEl = document.getElementById('cl-labels');
if (labelsEl) {
  labelsEl.addEventListener('change', () => {
    state.labels = !!labelsEl.checked;
    applyLabels();
    network.redraw();
  });
}

if (backBtn) backBtn.onclick = back;

const fit = document.getElementById('cl-fit');
if (fit) {
  fit.onclick = () => {
    if (!activeView) return;
    network.fit({
      nodes: activeView.nodes,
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
      if (first) navigateToRealNode(first.dataset.id);
    }
    if (event.key === 'Escape') {
      searchEl.value = '';
      hideResults();
      network.unselectAll();
      hideDetail();
      if (activeView) updateChrome(activeView);
    }
  });
}

document.addEventListener('click', event => {
  if (!resultsEl || resultsEl.hidden) return;
  if (searchEl && searchEl.parentElement && searchEl.parentElement.contains(event.target)) return;
  hideResults();
});

document.addEventListener('keydown', event => {
  if (event.target && /INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) return;
  if (event.key === 'f' || event.key === 'F') {
    event.preventDefault();
    if (activeView) {
      network.fit({ nodes: activeView.nodes, animation: { duration: reduced ? 0 : 320 } });
    }
  }
  if (event.key === 'Escape') {
    if (detail && detail.classList.contains('open')) hideDetail();
    else back();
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
  if (activeView) {
    network.fit({ nodes: activeView.nodes, animation: { duration: 180 } });
  }
});

network.setOptions({ physics: { enabled: false } });
if (tree.packages.length === 1) {
  state.level = 'package';
  state.packageName = tree.packages[0].name;
}
applyView(false);
applyLabels();
showHint();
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
