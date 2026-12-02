"""The graph page is a readable hierarchy, not a force-directed hairball."""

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


def test_graph_html_nests_symbols_under_their_file(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "<details class='file'" in text
    assert "Signer" in text and "def sign(self, value)" in text
    assert "calls" in text and "Signer.sign" in text
    # Hierarchy: the file card contains the module, which contains the class.
    file_body = text.split("class='file-body'", 1)[1]
    assert file_body.index("Signer") < file_body.index("main")


def test_graph_html_is_self_contained(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "vis-network" not in text
    assert "cdn" not in text.lower()
    assert "--function" in text  # CSS variables replace pyvis physics styling
