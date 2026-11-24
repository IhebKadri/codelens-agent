"""Render a repository graph as a self-contained interactive HTML page.

The graph is read from ``store.graph`` (a NetworkX directed graph).  At most
250 nodes are plotted, preferring functions and classes, and both node and
edge colours encode their kinds.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from pyvis.network import Network

MAX_NODES = 250

NODE_COLORS: dict[str, str] = {
    "function": "#3b82f6",
    "class": "#22c55e",
    "module": "#f59e0b",
    "file": "#9ca3af",
}
EDGE_COLORS: dict[str, str] = {
    "CONTAINS": "#9ca3af",
    "IMPORTS": "#f59e0b",
    "CALLS": "#2563eb",
    "INHERITS": "#16a34a",
}
_DEFAULT_NODE_COLOR = "#6b7280"
_DEFAULT_EDGE_COLOR = "#6b7280"
_PRIORITY = {"function": 0, "class": 0, "module": 1, "file": 2}


def _kind_of(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().lower()


def _edge_kind(attrs: dict[str, Any]) -> str:
    value = attrs.get("kind") or attrs.get("type") or attrs.get("label") or ""
    return str(value).strip().upper()


def _options() -> str:
    return json.dumps({
        "physics": {
            "enabled": True,
            "solver": "barnesHut",
            "stabilization": {"iterations": 200, "fit": True},
            "barnesHut": {
                "gravitationalConstant": -8000,
                "springLength": 130,
                "springConstant": 0.04,
                "damping": 0.09,
                "avoidOverlap": 0.2,
            },
        },
        "interaction": {"hover": True, "tooltipDelay": 150, "navigationButtons": True},
        "nodes": {"font": {"size": 14}},
        "edges": {"arrows": {"to": {"enabled": True}}, "smooth": {"enabled": True}},
    })


def render_graph(store: Any, out_html: Path) -> Path:
    """Plot a sample of ``store.graph`` to ``out_html`` and return its path."""
    out_html = Path(out_html)
    out_html.parent.mkdir(parents=True, exist_ok=True)

    graph = getattr(store, "graph", None)
    if graph is None:
        import networkx as nx

        graph = nx.DiGraph()

    net = Network(
        height="750px",
        width="100%",
        directed=True,
        notebook=False,
        cdn_resources="in_line",
    )
    net.set_options(_options())

    nodes = list(graph.nodes(data=True))
    nodes.sort(key=lambda item: (_PRIORITY.get(_kind_of(item[1] or {}), 3), str(item[0])))
    sample = nodes[:MAX_NODES]
    sampled_ids = {node_id for node_id, _ in sample}

    for node_id, attrs in sample:
        attrs = attrs or {}
        kind = _kind_of(attrs)
        name = str(attrs.get("name") or attrs.get("qualname") or node_id)
        label = name if len(name) <= 42 else name[:39] + "..."
        label = html.escape(label, quote=True)
        file_name = str(attrs.get("file") or "")
        lines = f"{attrs.get('start_line', '?')}-{attrs.get('end_line', '?')}"
        title = f"{kind or 'node'}: {node_id}"
        if file_name:
            title += f"\n{file_name}:{lines}"
        title = html.escape(title, quote=True)
        net.add_node(
            str(node_id),
            label=label,
            title=title,
            color=NODE_COLORS.get(kind, _DEFAULT_NODE_COLOR),
            kind=kind or "node",
        )

    for source, target, attrs in graph.edges(data=True):
        if source not in sampled_ids or target not in sampled_ids:
            continue
        kind = _edge_kind(attrs or {})
        net.add_edge(
            str(source),
            str(target),
            color=EDGE_COLORS.get(kind, _DEFAULT_EDGE_COLOR),
            title=kind or "EDGE",
        )

    # pyvis opens the output with the platform default encoding, which can be
    # cp1252 on Windows; write the generated HTML as UTF-8 ourselves.
    out_html.write_text(net.generate_html(notebook=False), encoding="utf-8")
    return out_html
