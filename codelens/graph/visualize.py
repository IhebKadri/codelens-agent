"""Render the code graph as a structured but genuinely graphical node-link page.

Two coordinated views keep a real repository readable:

* an **architecture graph** where each package is a node and imports/calls/
  inheritance between packages are curved, weighted edges;
* **hierarchical graphs** per package where files are roots, modules sit below
  them, and classes/functions branch out as connected nodes.

Everything is deterministic: positions are computed from the ``CONTAINS`` tree,
so there is no physics engine and no floating hairball. The output is one
self-contained HTML file with inline SVG, CSS and JavaScript.
"""

from __future__ import annotations

import html
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

MAX_NODES = 900
MAX_LINKS = 6

NODE_W = 204
NODE_H = 36
X_STEP = 262
Y_STEP = 48
PACK_WIDTH = 3400
PACK_GAP_X = 96
PACK_GAP_Y = 82
PACK_PAD = 34

KIND_COLOR = {
    "file": "#64748b",
    "module": "#d97706",
    "class": "#16a34a",
    "function": "#2563eb",
}
KIND_FILL = {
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
    "#2563eb",
    "#16a34a",
    "#d97706",
    "#9333ea",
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
    kind = _kind_of(attrs)
    if kind == "file":
        return str(attrs.get("file") or attrs.get("name") or _short_id(node_id))
    return str(attrs.get("name") or attrs.get("qualname") or _short_id(node_id))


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


# ---------------------------------------------------------------------------
# graph organisation


def _organise(graph: Any) -> dict[str, Any]:
    nodes = {str(node_id): dict(attrs or {}) for node_id, attrs in graph.nodes(data=True)}
    children: dict[str, list[str]] = defaultdict(list)
    parents: dict[str, str] = {}
    outgoing: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    incoming: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    for source, target, attrs in graph.edges(data=True):
        source, target = str(source), str(target)
        kind = _edge_kind(attrs or {})
        if source not in nodes or target not in nodes:
            continue
        if kind == "CONTAINS":
            children[source].append(target)
            parents[target] = source
            continue
        outgoing[source][kind].append(target)
        incoming[target][kind].append(source)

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
        node_id
        for node_id, attrs in nodes.items()
        if _kind_of(attrs) == "file" and node_id not in parents
    ]
    roots.sort(key=sort_key)

    counts: Counter[str] = Counter(_kind_of(attrs) for attrs in nodes.values())
    return {
        "nodes": nodes,
        "children": children,
        "parents": parents,
        "outgoing": outgoing,
        "incoming": incoming,
        "roots": roots,
        "counts": dict(counts),
    }


# ---------------------------------------------------------------------------
# hierarchical node-link layout (one tree per file)


def _symbol_children(node_id: str, data: dict[str, Any]) -> list[str]:
    return [
        child
        for child in data["children"].get(node_id, [])
        if _kind_of(data["nodes"].get(child, {})) in ("module", "class", "function")
    ]


def _layout_tree(root: str, data: dict[str, Any]) -> dict[str, Any]:
    """Lay a file tree out left-to-right with tidy vertical leaf slots."""

    positions: dict[str, tuple[float, float]] = {}
    cursor = [0]
    active: set[str] = set()

    def place(node_id: str, depth: int) -> float:
        if node_id in active:  # defensive: never loop on a malformed tree
            return float(cursor[0]) * Y_STEP
        active.add(node_id)
        kids = _symbol_children(node_id, data)
        if not kids:
            y = cursor[0] * Y_STEP
            cursor[0] += 1
        else:
            ys = [place(child, depth + 1) for child in kids]
            y = (min(ys) + max(ys)) / 2
        positions[node_id] = (depth * X_STEP, y)
        active.discard(node_id)
        return y

    place(root, 0)
    width = max((x for x, _ in positions.values()), default=0) + NODE_W
    height = max((y for _, y in positions.values()), default=0) + NODE_H
    return {"root": root, "positions": positions, "width": width, "height": height}


def _pack_trees(trees: list[dict[str, Any]], max_width: int = PACK_WIDTH) -> dict[str, Any]:
    """Shelf-pack file trees, preserving graph space around every tree."""

    rows: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_width = 0
    for tree in trees:
        width = tree["width"]
        if current and current_width + PACK_GAP_X + width > max_width:
            rows.append(current)
            current = []
            current_width = 0
        if current:
            current_width += PACK_GAP_X
        current.append(tree)
        current_width += width
    if current:
        rows.append(current)

    placements: list[tuple[dict[str, Any], float, float]] = []
    y = PACK_PAD
    canvas_width = 0
    for row in rows:
        row_height = max(tree["height"] for tree in row)
        x = PACK_PAD
        for tree in row:
            placements.append((tree, x, y))
            x += tree["width"] + PACK_GAP_X
        canvas_width = max(canvas_width, x - PACK_GAP_X + PACK_PAD)
        y += row_height + PACK_GAP_Y
    return {
        "placements": placements,
        "width": max(canvas_width, PACK_PAD * 2),
        "height": max(y - PACK_GAP_Y + PACK_PAD, PACK_PAD * 2),
    }


# ---------------------------------------------------------------------------
# SVG primitives


def _markers(uid: str) -> str:
    parts = []
    for kind, color in (
        ("calls", EDGE_COLOR["CALLS"]),
        ("imports", EDGE_COLOR["IMPORTS"]),
        ("inherits", EDGE_COLOR["INHERITS"]),
    ):
        parts.append(
            f"<marker id='arrow-{kind}-{uid}' viewBox='0 0 10 10' refX='9' refY='5' "
            f"markerWidth='6' markerHeight='6' orient='auto-start-reverse'>"
            f"<path d='M0,0 L10,5 L0,10 z' fill='{color}'/></marker>"
        )
    return "<defs>" + "".join(parts) + "</defs>"


def _box_edge(
    cx: float,
    cy: float,
    tx: float,
    ty: float,
    half_w: float = NODE_W / 2 + 2,
    half_h: float = NODE_H / 2 + 2,
) -> tuple[float, float]:
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    scales = []
    if dx:
        scales.append(half_w / abs(dx))
    if dy:
        scales.append(half_h / abs(dy))
    scale = min(scales) if scales else 0.0
    return cx + dx * scale, cy + dy * scale


def _curve(x1: float, y1: float, x2: float, y2: float, bow: float) -> str:
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length, dx / length
    c1x, c1y = x1 + dx * 0.25 + nx * bow, y1 + dy * 0.25 + ny * bow
    c2x, c2y = x1 + dx * 0.75 + nx * bow, y1 + dy * 0.75 + ny * bow
    return (
        f"M{x1:.1f},{y1:.1f} C{c1x:.1f},{c1y:.1f} "
        f"{c2x:.1f},{c2y:.1f} {x2:.1f},{y2:.1f}"
    )


def _contains_path(parent: tuple[float, float], child: tuple[float, float]) -> str:
    px, py = parent
    cx, cy = child
    sx, sy = px + NODE_W, py + NODE_H / 2
    tx, ty = cx, cy + NODE_H / 2
    mid = (sx + tx) / 2
    return (
        f"M{sx:.1f},{sy:.1f} C{mid:.1f},{sy:.1f} "
        f"{mid:.1f},{ty:.1f} {tx:.1f},{ty:.1f}"
    )


def _relation_path(
    source: tuple[float, float], target: tuple[float, float], bow: float
) -> str:
    sx, sy = source[0] + NODE_W / 2, source[1] + NODE_H / 2
    tx, ty = target[0] + NODE_W / 2, target[1] + NODE_H / 2
    x1, y1 = _box_edge(sx, sy, tx, ty)
    x2, y2 = _box_edge(tx, ty, sx, sy)
    return _curve(x1, y1, x2, y2, bow)


def _node_html(
    node_id: str,
    data: dict[str, Any],
    position: tuple[float, float],
    group_id: str | None = None,
) -> str:
    attrs = data["nodes"].get(node_id, {})
    kind = _kind_of(attrs)
    name = _short(_display_name(node_id, attrs), 29)
    full_name = _display_name(node_id, attrs)
    qualname = str(attrs.get("qualname") or full_name)
    file_name = str(attrs.get("file") or "")
    lines = f"{attrs.get('start_line', '?')}-{attrs.get('end_line', '?')}"
    signature = str(attrs.get("signature") or "").strip()
    docstring = str(attrs.get("docstring") or "").strip().splitlines()
    doc = docstring[0] if docstring else ""

    out = data["outgoing"].get(node_id, {})
    inc = data["incoming"].get(node_id, {})

    def names(ids: list[str], limit: int = MAX_LINKS) -> str:
        values: list[str] = []
        seen: set[str] = set()
        for target in ids:
            label = _display_name(target, data["nodes"].get(target, {}))
            if label in seen:
                continue
            seen.add(label)
            values.append(label)
            if len(values) >= limit:
                break
        if len(ids) > len(values):
            values.append(f"+{len(ids) - len(values)}")
        return ", ".join(values)

    calls = names(out.get("CALLS", []))
    imports = names(out.get("IMPORTS", []))
    extends = names(out.get("INHERITS", []))
    called_by = names(inc.get("CALLS", []), 4)
    search = " ".join(
        [full_name, qualname, file_name, signature, doc, calls, imports, extends]
    ).lower()

    x, y = position
    title = f"{qualname} · {kind}\n{file_name}:{lines}"
    if signature:
        title += f"\n{signature}"
    if doc:
        title += f"\n{doc}"
    tooltip = (
        f"<title>{_esc(title)}</title>"
        if title
        else ""
    )
    return (
        f"<g class='node {_esc(kind)}' data-id='{_esc(node_id)}' "
        f"data-kind='{_esc(kind)}' data-name='{_esc(qualname)}' "
        f"data-loc='{_esc(file_name)}:{_esc(lines)}' "
        f"data-sig='{_esc(_short(signature, 180))}' "
        f"data-doc='{_esc(_short(doc, 220))}' "
        f"data-calls='{_esc(calls)}' data-imports='{_esc(imports)}' "
        f"data-extends='{_esc(extends)}' data-calledby='{_esc(called_by)}' "
        f"data-search='{_esc(search)}' transform='translate({x:.1f},{y:.1f})'>"
        f"{tooltip}<rect class='box' width='{NODE_W}' height='{NODE_H}' rx='7'/>"
        f"<rect class='stripe' width='4' height='{NODE_H}' rx='2' "
        f"fill='{KIND_COLOR.get(kind, '#64748b')}'/>"
        f"<text class='nm' x='12' y='23'>{_esc(name)}</text>"
        f"</g>"
    )


# ---------------------------------------------------------------------------
# detail graph for one package


def _detail_svg(
    group: str,
    file_roots: list[str],
    data: dict[str, Any],
    group_color: str,
    uid: str,
    budget: list[int],
) -> tuple[str, int, int]:
    trees = []
    for root in file_roots:
        if budget[0] > MAX_NODES:
            break
        tree = _layout_tree(root, data)
        budget[0] += len(tree["positions"])
        trees.append(tree)
    packed = _pack_trees(trees)

    edges: list[str] = []
    nodes: list[str] = []
    positions_by_id: dict[str, tuple[float, float]] = {}

    for tree, ox, oy in packed["placements"]:
        offsets = {
            node_id: (ox + x, oy + y)
            for node_id, (x, y) in tree["positions"].items()
        }
        positions_by_id.update(offsets)

        cluster_w = tree["width"] + 26
        cluster_h = tree["height"] + 26
        edges.append(
            f"<rect class='cluster' x='{ox - 13:.1f}' y='{oy - 13:.1f}' "
            f"width='{cluster_w:.1f}' height='{cluster_h:.1f}' rx='12' "
            f"stroke='{group_color}'/>"
        )

        for node_id, (x, y) in tree["positions"].items():
            for child in _symbol_children(node_id, data):
                if child not in tree["positions"]:
                    continue
                edges.append(
                    f"<path class='edge contains' data-source='{_esc(node_id)}' "
                    f"data-target='{_esc(child)}' "
                    f"d='{_contains_path((ox + x, oy + y), (ox + tree['positions'][child][0], oy + tree['positions'][child][1]))}'/>"
                )

    # Calls, imports and inheritance inside this package.
    bow = 22.0
    for source, kinds in data["outgoing"].items():
        if source not in positions_by_id:
            continue
        for kind in ("CALLS", "IMPORTS", "INHERITS"):
            for target in kinds.get(kind, []):
                if target not in positions_by_id or target == source:
                    continue
                cls = kind.lower()
                marker = f" marker-end='url(#arrow-{cls}-{uid})'"
                edges.append(
                    f"<path class='edge {cls}' data-source='{_esc(source)}' "
                    f"data-target='{_esc(target)}'{marker} "
                    f"d='{_relation_path(positions_by_id[source], positions_by_id[target], bow)}'/>"
                )
        bow = -bow if bow > 0 else abs(bow) + 4

    for node_id, position in positions_by_id.items():
        nodes.append(_node_html(node_id, data, position, group))

    svg = (
        f"<svg class='graph detail' id='svg-{uid}' width='{packed['width']:.0f}' "
        f"height='{packed['height']:.0f}' viewBox='0 0 {packed['width']:.0f} {packed['height']:.0f}' "
        f"xmlns='http://www.w3.org/2000/svg'>{_markers(uid)}"
        f"<g class='edges'>{''.join(edges)}</g>"
        f"<g class='nodes'>{''.join(nodes)}</g></svg>"
    )
    return svg, int(packed["width"]), int(packed["height"])


# ---------------------------------------------------------------------------
# architecture graph (package-level)


def _architecture_svg(data: dict[str, Any], group_colors: dict[str, str]) -> str:
    nodes = data["nodes"]
    roots = data["roots"]
    groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"files": set(), "symbols": 0, "kinds": Counter(), "internal": Counter()}
    )
    node_unit: dict[str, str] = {}
    for node_id, attrs in nodes.items():
        file_name = str(attrs.get("file") or "")
        unit = _group_key(file_name)
        node_unit[node_id] = unit
        info = groups[unit]
        info["files"].add(file_name)
        info["symbols"] += 1
        info["kinds"][_kind_of(attrs)] += 1

    # A flat repository would collapse to one node; fall back to files then.
    if len(groups) <= 1:
        groups.clear()
        node_unit.clear()
        for node_id, attrs in nodes.items():
            unit = str(attrs.get("file") or _short_id(node_id))
            node_unit[node_id] = unit
            info = groups[unit]
            info["files"].add(unit)
            info["symbols"] += 1
            info["kinds"][_kind_of(attrs)] += 1

    # Keep the overview readable on very large repositories.
    if len(groups) > 24:
        ranked = sorted(groups, key=lambda key: groups[key]["symbols"], reverse=True)
        keep = set(ranked[:23])
        folded = defaultdict(
            lambda: {"files": set(), "symbols": 0, "kinds": Counter(), "internal": Counter()}
        )
        for unit, info in groups.items():
            target = unit if unit in keep else "other packages"
            folded[target]["files"].update(info["files"])
            folded[target]["symbols"] += info["symbols"]
            folded[target]["kinds"].update(info["kinds"])
        groups = folded
        node_unit = {
            node_id: (unit if unit in keep else "other packages")
            for node_id, unit in node_unit.items()
        }

    aggregate: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for source, kinds in data["outgoing"].items():
        unit_a = node_unit.get(source)
        if unit_a is None:
            continue
        for kind in ("CALLS", "IMPORTS", "INHERITS"):
            for target in kinds.get(kind, []):
                unit_b = node_unit.get(target)
                if unit_b is None:
                    continue
                if unit_a == unit_b:
                    groups[unit_a]["internal"][kind] += 1
                    continue
                aggregate[(unit_a, unit_b)][kind] += 1

    units = sorted(groups, key=lambda key: (key == "other packages", key.lower()))
    count = len(units)
    symbol_counts = [max(1, groups[unit]["symbols"]) for unit in units]
    radius = max(150.0, 34.0 * count + 30.0)
    center_x = radius + 170.0
    center_y = radius + 130.0
    width = 2 * radius + 340
    height = 2 * radius + 260

    positions: dict[str, tuple[float, float]] = {}
    radii: dict[str, float] = {}
    for index, unit in enumerate(units):
        symbols = symbol_counts[index]
        radii[unit] = max(17.0, min(40.0, 15.0 + math.sqrt(symbols) * 2.4))
        if count == 1:
            positions[unit] = (center_x, center_y)
        else:
            angle = (2 * math.pi * index / count) - math.pi / 2
            positions[unit] = (
                center_x + radius * math.cos(angle),
                center_y + radius * math.sin(angle),
            )

    edges: list[str] = []
    for (unit_a, unit_b), kinds in sorted(aggregate.items()):
        if unit_a not in positions or unit_b not in positions:
            continue
        x1, y1 = positions[unit_a]
        x2, y2 = positions[unit_b]
        r1, r2 = radii[unit_a], radii[unit_b]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        sx, sy = x1 + dx / length * r1, y1 + dy / length * r1
        tx, ty = x2 - dx / length * r2, y2 - dy / length * r2
        weight = sum(kinds.values())
        bow = (24.0 + min(54.0, weight * 4.0)) * (1 if unit_a < unit_b else -1)
        if kinds.get("CALLS"):
            kind, color = "calls", EDGE_COLOR["CALLS"]
        elif kinds.get("IMPORTS"):
            kind, color = "imports", EDGE_COLOR["IMPORTS"]
        else:
            kind, color = "inherits", EDGE_COLOR["INHERITS"]
        detail = " · ".join(f"{name.lower()} {value}" for name, value in sorted(kinds.items()))
        width_px = 1.1 + min(4.0, math.log2(weight + 1) * 1.1)
        edges.append(
            f"<path class='arch-edge {kind}' d='{_curve(sx, sy, tx, ty, bow)}' "
            f"stroke='{color}' stroke-width='{width_px:.2f}' "
            f"marker-end='url(#arrow-{kind}-arch)'>"
            f"<title>{_esc(unit_a)} → {_esc(unit_b)}\n{_esc(detail)}</title></path>"
        )

    nodes_html: list[str] = []
    for unit in units:
        x, y = positions[unit]
        r = radii[unit]
        info = groups[unit]
        color = group_colors.get(unit, "#64748b")
        if unit == "other packages":
            color = "#64748b"
        anchor = "start" if x >= center_x else "end"
        label_x = x + r + 8 if anchor == "start" else x - r - 8
        internal = " · ".join(
            f"{name.lower()} {value}" for name, value in sorted(info["internal"].items())
        )
        title = (
            f"{unit}\n{len(info['files'])} files · {info['symbols']} symbols"
            + (f"\ninternal: {internal}" if internal else "")
        )
        section_id = f"group-{_slug(unit)}"
        nodes_html.append(
            f"<g class='arch-node' data-group='{_esc(section_id)}'>"
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{r:.1f}' fill='{color}' "
            f"fill-opacity='0.9' stroke='#fff' stroke-width='2'/>"
            f"<text class='arch-count' x='{x:.1f}' y='{y + 4:.1f}'>{info['symbols']}</text>"
            f"<text class='arch-label' x='{label_x:.1f}' y='{y + 4:.1f}' "
            f"text-anchor='{anchor}' style='fill:{color}'>{_esc(_short(unit, 28))}</text>"
            f"<title>{_esc(title)}</title></g>"
        )

    return (
        f"<svg class='graph arch' width='{width:.0f}' height='{height:.0f}' "
        f"viewBox='0 0 {width:.0f} {height:.0f}' xmlns='http://www.w3.org/2000/svg'>"
        f"{_markers('arch')}<g class='arch-edges'>{''.join(edges)}</g>"
        f"<g class='arch-nodes'>{''.join(nodes_html)}</g></svg>"
    )


# ---------------------------------------------------------------------------
# page shell


def _css() -> str:
    return """
:root{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--bg:#f8fafc;--card:#fff;
--function:#2563eb;--class:#16a34a;--module:#d97706;--file:#64748b;--calls:#2563eb;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{padding:18px 24px 14px;background:var(--card);border-bottom:1px solid var(--line);
position:sticky;top:0;z-index:5;box-shadow:0 1px 8px rgba(15,23,42,.05)}
h1{margin:0 0 5px;font-size:20px}
p.lead{margin:0 0 12px;color:var(--muted);max-width:1100px}
.stats{display:flex;gap:18px;flex-wrap:wrap;margin:0 0 12px;color:var(--muted)}
.stats b{color:var(--ink);font-size:17px}
.controls{display:flex;gap:14px;align-items:center;flex-wrap:wrap}
input#filter{padding:7px 10px;border:1px solid var(--line);border-radius:7px;
min-width:300px;font:inherit;background:#fff}
.toggle{display:inline-flex;gap:5px;align-items:center;color:var(--muted);font-size:12px;
background:#fff;border:1px solid var(--line);border-radius:999px;padding:4px 10px;cursor:pointer}
.toggle input{accent-color:#2563eb}
.toggle b{color:var(--ink);font-weight:600}
.legend{display:inline-flex;gap:12px;align-items:center;flex-wrap:wrap;
color:var(--muted);font-size:12px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px}
main{padding:20px 24px 60px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:14px 16px 8px;margin-bottom:22px;overflow:hidden}
.panel h2{font-size:15px;margin:0 0 2px}
.panel p.note{margin:0 0 8px;color:var(--muted);font-size:12px}
.graph-wrap{overflow:auto;max-height:78vh;border-top:1px solid #f1f5f9;padding-top:6px}
svg.graph{display:block;background:#fff}
svg text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
pointer-events:none;user-select:none}
.node .box{fill:#fff;stroke:#cbd5e1;stroke-width:1.1}
.node.file .box{fill:#f8fafc}
.node.module .box{fill:#fffbeb}
.node.class .box{fill:#f0fdf4}
.node.function .box{fill:#eff6ff}
.node .nm{font-size:11.5px;fill:#0f172a}
.node:hover .box{stroke:#0f172a;stroke-width:2}
.node.dim{opacity:.14}
.edge{fill:none;stroke-linecap:round}
.edge.contains{stroke:#cbd5e1;stroke-width:1.35}
.edge.calls{stroke:#2563eb;stroke-width:1.15;stroke-dasharray:5 3;opacity:.55}
.edge.imports{stroke:#d97706;stroke-width:1.15;stroke-dasharray:2 3;opacity:.5}
.edge.inherits{stroke:#16a34a;stroke-width:1.4;opacity:.6}
.edge.dim{opacity:.05!important}
.edge.hot{opacity:1!important;stroke-width:2.4}
body.hide-calls .detail .edge.calls{display:none}
body.hide-imports .detail .edge.imports{display:none}
body.hide-inherits .detail .edge.inherits{display:none}
.cluster{fill:#f8fafc;fill-opacity:.55;stroke-opacity:.16;stroke-width:1.2;stroke-dasharray:4 4}
.arch-edge{fill:none;stroke-linecap:round;opacity:.5}
.arch-edge:hover{opacity:1}
.arch-node{cursor:pointer}
.arch-node circle{transition:r .12s ease}
.arch-node:hover circle{stroke:#0f172a;stroke-width:3}
.arch-count{font-size:10.5px;fill:#fff;text-anchor:middle;font-weight:700}
.arch-label{font-size:12px;font-weight:600}
.group-head{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;
margin:26px 0 8px;padding:0 2px}
.group-head h2{font-size:16px;margin:0}
.group-head .muted{color:var(--muted);font-size:12px}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;
margin-right:6px;vertical-align:baseline}
#tooltip{position:fixed;z-index:20;display:none;max-width:400px;background:#0f172a;
color:#f8fafc;border-radius:9px;padding:9px 11px;font-size:12px;line-height:1.45;
box-shadow:0 10px 26px rgba(15,23,42,.28);pointer-events:none}
#tooltip .t-name{font-size:13px;font-weight:700;margin-bottom:2px}
#tooltip .t-kind{color:#94a3b8;font-size:11px;margin-bottom:4px}
#tooltip .t-sig{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;
color:#bfdbfe;font-size:11px;margin-bottom:4px;white-space:pre-wrap;word-break:break-word}
#tooltip .t-doc{color:#cbd5e1;margin-bottom:4px}
#tooltip .t-rel{color:#93c5fd;font-size:11px}
#tooltip .t-rel span{color:#e2e8f0}
@media(max-width:700px){input#filter{min-width:100%}.graph-wrap{max-height:70vh}}
""".strip()


def _js() -> str:
    return """
const tip=document.getElementById('tooltip');
function esc(value){return String(value||'').replace(/[&<>"']/g,
  c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function tooltipHTML(node){
  const d=node.dataset;
  let html='<div class="t-name">'+esc(d.name)+'</div>'+
    '<div class="t-kind">'+esc(d.kind)+' · '+esc(d.loc)+'</div>';
  if(d.sig) html+='<div class="t-sig">'+esc(d.sig)+'</div>';
  if(d.doc) html+='<div class="t-doc">'+esc(d.doc)+'</div>';
  if(d.calls) html+='<div class="t-rel">calls <span>'+esc(d.calls)+'</span></div>';
  if(d.calledby) html+='<div class="t-rel">called by <span>'+esc(d.calledby)+'</span></div>';
  if(d.imports) html+='<div class="t-rel">imports <span>'+esc(d.imports)+'</span></div>';
  if(d.extends) html+='<div class="t-rel">extends <span>'+esc(d.extends)+'</span></div>';
  return html;
}
let hovered=null, hotEdges=[];
function clearHot(){
  hotEdges.forEach(edge=>edge.classList.remove('hot'));
  hotEdges=[];
}
document.addEventListener('mousemove', event=>{
  const node=event.target.closest && event.target.closest('.node');
  if(node!==hovered){
    clearHot();
    hovered=node;
    if(node){
      const svg=node.closest('svg');
      if(svg){
        svg.querySelectorAll('.edge').forEach(edge=>{
          if(edge.dataset.source===node.dataset.id ||
             edge.dataset.target===node.dataset.id){
            edge.classList.add('hot');
            hotEdges.push(edge);
          }
        });
      }
    }
  }
  if(node){
    tip.innerHTML=tooltipHTML(node);
    tip.style.display='block';
    const pad=16;
    let x=event.clientX+pad, y=event.clientY+pad;
    if(x+tip.offsetWidth>window.innerWidth-8) x=event.clientX-tip.offsetWidth-pad;
    if(y+tip.offsetHeight>window.innerHeight-8) y=event.clientY-tip.offsetHeight-pad;
    tip.style.left=Math.max(6,x)+'px'; tip.style.top=Math.max(6,y)+'px';
  } else {
    tip.style.display='none';
  }
});
document.addEventListener('mouseleave', ()=>{tip.style.display='none';clearHot();hovered=null;});

document.querySelectorAll('input[data-edge]').forEach(box=>{
  box.addEventListener('change',()=>{
    document.body.classList.toggle('hide-'+box.dataset.edge, !box.checked);
  });
});

const filter=document.getElementById('filter');
if(filter){
  filter.addEventListener('input',()=>{
    const q=filter.value.trim().toLowerCase();
    document.querySelectorAll('svg.detail').forEach(svg=>{
      const matched=new Set();
      svg.querySelectorAll('.node').forEach(node=>{
        const hit=!q || (node.dataset.search||'').includes(q);
        node.classList.toggle('dim', !hit);
        if(hit) matched.add(node.dataset.id);
      });
      svg.querySelectorAll('.edge').forEach(edge=>{
        const hit=!q || matched.has(edge.dataset.source) || matched.has(edge.dataset.target);
        edge.classList.toggle('dim', !hit);
      });
    });
    document.querySelectorAll('.arch-node').forEach(node=>{
      node.style.opacity=!q || (node.textContent||'').toLowerCase().includes(q) ? '1' : '.2';
    });
    document.querySelectorAll('section.detail').forEach(section=>{
      const visible=[...section.querySelectorAll('.node')].some(n=>!n.classList.contains('dim'));
      section.style.display=visible?'':'none';
    });
  });
}

document.querySelectorAll('.arch-node').forEach(node=>{
  node.addEventListener('click',()=>{
    const target=document.getElementById(node.dataset.group);
    if(target) target.scrollIntoView({behavior:'smooth',block:'start'});
  });
});
""".strip()


def render_graph(store: Any, out_html: Path) -> Path:
    """Write a self-contained node-link graph page and return its path."""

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

    group_of_root: dict[str, str] = {}
    for root in data["roots"]:
        group_of_root[root] = _group_key(data["nodes"].get(root, {}).get("file"))

    ordered_groups = sorted(
        set(group_of_root.values()),
        key=lambda name: (name == "(root)", name.lower()),
    )
    group_colors = {
        group: PALETTE[index % len(PALETTE)]
        for index, group in enumerate(ordered_groups)
    }

    counts = data["counts"]
    edge_counts: Counter[str] = Counter()
    for _source, _target, attrs in graph.edges(data=True):
        edge_counts[_edge_kind(attrs or {})] += 1
    stats = (
        "<div class='stats'>"
        f"<span><b>{counts.get('file', 0)}</b> files</span>"
        f"<span><b>{counts.get('module', 0)}</b> modules</span>"
        f"<span><b>{counts.get('class', 0)}</b> classes</span>"
        f"<span><b>{counts.get('function', 0)}</b> functions</span>"
        f"<span><b>{edge_counts.get('CALLS', 0)}</b> calls</span>"
        f"<span><b>{edge_counts.get('IMPORTS', 0)}</b> imports</span>"
        "</div>"
    )

    sections: list[str] = []
    omitted: list[str] = []
    budget = [0]
    for index, group in enumerate(ordered_groups):
        if budget[0] >= MAX_NODES:
            omitted.append(group)
            continue
        roots = [root for root, value in group_of_root.items() if value == group]
        symbols = sum(
            len(_layout_tree(root, data)["positions"]) for root in roots
        )
        svg, _w, _h = _detail_svg(
            group, roots, data, group_colors[group], f"g{index}", budget
        )
        section_id = f"group-{_slug(group)}"
        sections.append(
            f"<section class='detail' id='{_esc(section_id)}'>"
            f"<div class='group-head'><h2><span class='dot' "
            f"style='background:{group_colors[group]}'></span>{_esc(group)}</h2>"
            f"<span class='muted'>{len(roots)} files · {symbols} symbols</span></div>"
            f"<div class='graph-wrap'>{svg}</div></section>"
        )

    architecture = _architecture_svg(data, group_colors)
    truncated = ""
    if budget[0] >= MAX_NODES:
        extra = (
            " Omitted packages: " + ", ".join(omitted) + "."
            if omitted
            else ""
        )
        truncated = (
            f"<p class='note'>Showing the first {MAX_NODES} symbols; the JSON "
            f"graph contains the rest.{_esc(extra)}</p>"
        )

    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Code graph · {_esc(_short(repo, 80))}</title>
<style>{_css()}</style></head><body class="hide-calls hide-imports">
<header>
<h1>Code graph · {_esc(_short(repo, 80))}</h1>
<p class="lead">The overview shows package dependencies as weighted edges. Below,
each package is a node-link graph: files are roots, modules sit beneath them, and
classes and functions branch out. Hover a node for its signature, docstring and
call links. Calls and imports are hidden by default to keep the hierarchy clean;
switch them on, or filter symbols by name.</p>
{stats}
<div class="controls">
<input id="filter" placeholder="Filter symbols by name, signature or file...">
<label class="toggle"><input type="checkbox" data-edge="calls"> calls <b>{edge_counts.get('CALLS', 0)}</b></label>
<label class="toggle"><input type="checkbox" data-edge="imports"> imports <b>{edge_counts.get('IMPORTS', 0)}</b></label>
<label class="toggle"><input type="checkbox" data-edge="inherits" checked> inherits <b>{edge_counts.get('INHERITS', 0)}</b></label>
<span class="legend"><span><i style="background:#2563eb"></i>function</span>
<span><i style="background:#16a34a"></i>class</span>
<span><i style="background:#d97706"></i>module</span>
<span><i style="background:#64748b"></i>file</span></span>
</div>
</header>
<main>
<div class="panel"><h2>Architecture · package dependencies</h2>
<p class="note">Each circle is a package; its number is how many symbols it contains.
Curved edges aggregate imports, calls and inheritance. Click a package to jump to
its detailed graph.</p>
<div class="graph-wrap">{architecture}</div></div>
{truncated}
{''.join(sections)}
</main>
<div id="tooltip"></div>
<script>{_js()}</script></body></html>
"""
    out_html.write_text(document, encoding="utf-8")
    return out_html
