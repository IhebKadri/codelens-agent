"""The graph page is one interactive, expandable node-link canvas."""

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


def test_graph_html_is_one_complete_canvas(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")
    model = _model(text)

    assert text.count("<svg") == 1
    assert 'id="graph"' in text
    assert 'id="viewport"' in text
    assert "class='graph detail'" not in text
    assert "class='graph arch'" not in text

    kinds = {node["kind"] for node in model["nodes"]}
    assert {"repo", "package", "file", "module", "class", "function"} <= kinds
    by_id = {node["id"]: node for node in model["nodes"]}
    assert by_id["function:app.Signer.sign"]["signature"] == "def sign(self, value)"
    assert by_id["function:app.Signer.sign"]["file"] == "app.py"


def test_graph_html_has_one_expandable_hierarchy(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    model = _model(out.read_text(encoding="utf-8"))
    by_id = {node["id"]: node for node in model["nodes"]}

    root = by_id[model["root"]]
    package = by_id["package:root"]
    file_node = by_id["file:app.py"]
    module = by_id["module:app.py"]
    signer = by_id["class:app.Signer"]
    sign = by_id["function:app.Signer.sign"]

    assert package["id"] in root["children"]
    assert file_node["id"] in package["children"]
    assert module["id"] in file_node["children"]
    assert package["kind"] == "package"
    assert module["kind"] == "module"
    assert signer["parent"] == module["id"]
    assert sign["parent"] == signer["id"]
    assert signer["id"] in module["children"]
    assert sign["id"] in signer["children"]

    assert any(
        edge["kind"] == "CALLS"
        and edge["source"] == "function:app.main"
        and edge["target"] == "function:app.Signer.sign"
        for edge in model["edges"]
    )
    assert any(
        edge["source"] == "package:pkg"
        and edge["target"] == "package:root"
        and edge["calls"] == 1
        for edge in model["package_edges"]
    )


def test_graph_html_has_interactive_controls(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert 'id="expand-all"' in text
    assert 'id="collapse-all"' in text
    assert 'id="search"' in text
    assert 'id="fit"' in text
    assert 'data-edge="calls"' in text
    assert 'data-edge="imports"' in text
    assert 'data-edge="inherits"' in text
    assert 'data-edge="package"' in text
    assert "expanded.has" in text
    assert "computeLayout" in text
    assert "wheel" in text
    assert "vis-network" not in text
    assert "cdn" not in text.lower()


def test_empty_graph_still_renders(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(nx.DiGraph()), out)
    text = out.read_text(encoding="utf-8")

    assert out.is_file()
    assert 'id="graph"' in text
    assert "No code nodes were found." in text
    assert _model(text)["nodes"] == []
