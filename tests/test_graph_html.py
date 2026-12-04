"""The graph page is one interactive Pyvis/vis-network canvas.

The page keeps the original Pyvis renderer but adds package/file clustering so
the full repository graph can be explored without dropping nodes.
"""

from __future__ import annotations

import json
import re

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

    graph.add_node("file:pkg/helper.py", kind="file", name="helper.py", file="pkg/helper.py")
    graph.add_node(
        "module:pkg.helper",
        kind="module",
        name="pkg.helper",
        file="pkg/helper.py",
        start_line=1,
        end_line=10,
    )
    graph.add_node(
        "function:pkg.helper.help",
        kind="function",
        name="help",
        qualname="help",
        file="pkg/helper.py",
        start_line=3,
        end_line=10,
    )
    graph.add_edge("file:pkg/helper.py", "module:pkg.helper", kind="CONTAINS")
    graph.add_edge("module:pkg.helper", "function:pkg.helper.help", kind="CONTAINS")
    graph.add_edge(
        "function:pkg.helper.help", "function:app.Signer.sign", kind="CALLS"
    )
    return graph


def _model(text: str) -> dict:
    match = re.search(
        r'<script id="graph-data" type="application/json">(.*?)</script>',
        text,
        re.S,
    )
    assert match is not None
    return json.loads(match.group(1))


def test_graph_html_is_complete_pyvis_canvas(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")
    model = _model(text)

    assert "vis-network" in text
    assert "vis.Network" in text
    assert "network.cluster" in text
    assert "cdn.jsdelivr.net/npm/bootstrap" not in text

    kinds = {node["kind"] for node in model["nodes"]}
    assert {"file", "module", "class", "function"} <= kinds
    assert len(model["nodes"]) == len(_graph().nodes)
    assert len(model["edges"]) == len(_graph().edges)
    by_id = {node["id"]: node for node in model["nodes"]}
    assert by_id["function:app.Signer.sign"]["signature"] == "def sign(self, value)"
    assert by_id["function:app.Signer.sign"]["file"] == "app.py"
    assert by_id["function:app.Signer.sign"]["package"] == "(root)"


def test_graph_html_has_package_file_structure(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    model = _model(out.read_text(encoding="utf-8"))

    packages = {item["id"]: item for item in model["packages"]}
    assert set(packages) == {"(root)", "pkg"}
    assert packages["(root)"]["files"] == 1
    assert packages["pkg"]["files"] == 1

    by_id = {node["id"]: node for node in model["nodes"]}
    assert by_id["file:app.py"]["package"] == "(root)"
    assert by_id["function:pkg.helper.help"]["package"] == "pkg"
    assert any(
        edge["kind"] == "CALLS"
        and edge["source"] == "function:app.main"
        and edge["target"] == "function:app.Signer.sign"
        for edge in model["edges"]
    )


def test_graph_html_has_interactive_controls(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "id='cl-expand'" in text
    assert "id='cl-collapse'" in text
    assert "id='cl-search'" in text
    assert "id='cl-fit'" in text
    assert "id='cl-breadcrumb'" in text
    assert "id='cl-hint'" in text
    assert "id='cl-ripple'" in text
    assert "id='cl-labels'" in text
    assert "data-edge='calls'" in text
    assert "data-edge='imports'" in text
    assert "data-edge='inherits'" in text
    assert "data-edge='contains'" in text
    assert "openCluster" in text
    assert "collapsePackage" in text
    assert "Reveal in graph" in text
    assert "updateBreadcrumb" in text
    # The layout freezes after each animation instead of drifting forever.
    assert "physics: { enabled: false }" in text
    assert '"shape": "hexagon"' in text
    assert '"shape": "box"' in text


def test_graph_html_freezes_physics_after_settle(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    script = out.read_text(encoding="utf-8")

    assert "settleToken" in script
    assert "stabilizationIterationsDone" in script
    assert "network.setOptions({ physics: { enabled: false } })" in script
    assert "function settle(" in script


def test_graph_html_has_no_250_node_truncation(tmp_path) -> None:
    graph = nx.DiGraph()
    for index in range(260):
        graph.add_node(
            f"function:pkg.mod.f{index}",
            kind="function",
            name=f"f{index}",
            qualname=f"mod.f{index}",
            file="pkg/mod.py",
            start_line=index + 1,
            end_line=index + 1,
        )
    out = tmp_path / "graph.html"
    render_graph(_Store(graph), out)
    model = _model(out.read_text(encoding="utf-8"))
    assert len(model["nodes"]) == 260


def test_empty_graph_still_renders(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(nx.DiGraph()), out)
    text = out.read_text(encoding="utf-8")

    assert out.is_file()
    assert "No code nodes were found." in text
    assert _model(text)["nodes"] == []
