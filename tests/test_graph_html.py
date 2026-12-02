"""The graph page is a structured node-link graph, not a floating hairball."""

from __future__ import annotations

import networkx as nx

from codelens.graph.visualize import render_graph


class _Store:
    repo_name = "demo"
    repo_path = "demo"

    def __init__(self, graph: nx.DiGraph) -> None:
        self.graph = graph


def _graph() -> nx.DiGraph:
    graph = nx.DiGraph()
    graph.add_node("file:app.py", kind="file", name="app.py", file="app.py")
    graph.add_node(
        "module:app.py",
        kind="module",
        name="app",
        file="app.py",
        start_line=1,
        end_line=40,
        docstring="Application entry points.",
    )
    graph.add_node(
        "class:app.Signer",
        kind="class",
        name="Signer",
        qualname="Signer",
        file="app.py",
        start_line=4,
        end_line=30,
        docstring="Signs and verifies values.",
    )
    graph.add_node(
        "function:app.Signer.sign",
        kind="function",
        name="sign",
        qualname="Signer.sign",
        signature="def sign(self, value)",
        file="app.py",
        start_line=8,
        end_line=18,
    )
    graph.add_node(
        "function:app.main",
        kind="function",
        name="main",
        qualname="main",
        signature="def main()",
        file="app.py",
        start_line=32,
        end_line=40,
    )
    graph.add_edge("file:app.py", "module:app.py", kind="CONTAINS")
    graph.add_edge("module:app.py", "class:app.Signer", kind="CONTAINS")
    graph.add_edge("class:app.Signer", "function:app.Signer.sign", kind="CONTAINS")
    graph.add_edge("module:app.py", "function:app.main", kind="CONTAINS")
    graph.add_edge("function:app.main", "function:app.Signer.sign", kind="CALLS")
    return graph


def test_graph_html_draws_architecture_and_detail_nodes(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "class='graph arch'" in text
    assert "class='graph detail'" in text
    assert "class='node file'" in text
    assert "class='node class'" in text
    assert "class='node function'" in text
    assert "data-id='function:app.Signer.sign'" in text
    assert "def main()" in text
    assert "calls" in text


def test_graph_html_has_containment_and_relation_edges(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "class='edge contains'" in text
    assert "data-source='file:app.py'" in text
    assert "data-target='module:app.py'" in text
    assert "class='edge calls'" in text
    assert "marker-end='url(#arrow-calls-" in text


def test_graph_html_is_self_contained(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "vis-network" not in text
    assert "cdn" not in text.lower()
    assert 'data-edge="calls"' in text
    assert "hide-calls" in text


def test_empty_graph_still_renders(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(nx.DiGraph()), out)
    assert out.is_file()
    assert "class='graph arch'" in out.read_text(encoding="utf-8")
