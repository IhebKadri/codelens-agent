"""The graph page is one interactive Pyvis/vis-network canvas.

The page keeps the original Pyvis renderer but replaces the force layout with a
deterministic, in-place expandable package -> file -> symbol tree, so the graph
stays readable as it grows.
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


def _network_edges(text: str) -> list[dict]:
    match = re.search(r"edges = new vis\.DataSet\((\[.*?\])\);", text, re.S)
    assert match is not None
    return json.loads(match.group(1))


def test_graph_html_is_complete_pyvis_canvas(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")
    model = _model(text)

    assert "vis-network" in text
    assert "vis.Network" in text
    assert "cdn.jsdelivr.net/npm/bootstrap" not in text

    kinds = {node["kind"] for node in model["nodes"]}
    assert {"file", "module", "class", "function"} <= kinds
    assert len(model["nodes"]) == len(_graph().nodes)
    assert len(model["edges"]) == len(_graph().edges)
    by_id = {node["id"]: node for node in model["nodes"]}
    assert by_id["function:app.Signer.sign"]["signature"] == "def sign(self, value)"
    assert by_id["function:app.Signer.sign"]["file"] == "app.py"
    assert by_id["function:app.Signer.sign"]["package"] == "(root)"

    # Labels are real names, not opaque ids.
    assert by_id["file:app.py"]["label"] == "app.py"
    assert by_id["module:app.py"]["label"] == "app"
    assert by_id["class:app.Signer"]["label"] == "Signer"
    assert by_id["function:app.Signer.sign"]["label"] == "sign()"
    assert by_id["function:app.main"]["label"] == "main()"


def test_graph_html_has_package_file_structure(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    model = _model(out.read_text(encoding="utf-8"))

    packages = {item["id"]: item for item in model["packages"]}
    assert set(packages) == {"(root)", "pkg"}
    assert packages["(root)"]["files"] == 1
    assert packages["pkg"]["files"] == 1

    tree = {item["name"]: item for item in model["tree"]["packages"]}
    assert set(tree) == {"(root)", "pkg"}
    root = tree["(root)"]
    assert root["file_count"] == 1
    app = root["files"][0]
    assert app["path"] == "app.py"
    assert app["label"] == "app.py"
    assert [item["label"] for item in app["classes"]] == ["Signer"]
    assert [item["label"] for item in app["classes"][0]["methods"]] == ["sign()"]
    assert [item["label"] for item in app["functions"]] == ["main()"]

    by_id = {node["id"]: node for node in model["nodes"]}
    assert by_id["file:app.py"]["package"] == "(root)"
    assert by_id["function:pkg.helper.help"]["package"] == "pkg"
    assert any(
        edge["kind"] == "CALLS"
        and edge["source"] == "function:app.main"
        and edge["target"] == "function:app.Signer.sign"
        for edge in model["edges"]
    )


def test_graph_html_disambiguates_duplicate_file_names(tmp_path) -> None:
    graph = nx.DiGraph()
    for path in ("pkg/llm/providers/__init__.py", "pkg/db/providers/__init__.py"):
        graph.add_node(f"file:{path}", kind="file", name="__init__.py", file=path)
    out = tmp_path / "graph.html"
    render_graph(_Store(graph), out)
    model = _model(out.read_text(encoding="utf-8"))
    labels = [file["label"] for file in model["tree"]["packages"][0]["files"]]
    assert labels == ["db/providers/__init__.py", "llm/providers/__init__.py"]


def test_graph_html_aggregates_architecture_relations(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    model = _model(out.read_text(encoding="utf-8"))

    package_edges = {
        (row["source"], row["target"]): row for row in model["relations"]["packages"]
    }
    assert ("meta:pkg:pkg", "meta:pkg:(root)") in package_edges
    assert package_edges[("meta:pkg:pkg", "meta:pkg:(root)")]["count"] == 1
    assert package_edges[("meta:pkg:pkg", "meta:pkg:(root)")]["kinds"] == {"CALLS": 1}

    file_edges = {
        (row["source"], row["target"]): row for row in model["relations"]["files"]
    }
    assert ("meta:file:pkg/helper.py", "meta:file:app.py") in file_edges
    assert file_edges[("meta:file:pkg/helper.py", "meta:file:app.py")]["rel_kind"] == "CALLS"


def test_graph_html_grows_children_in_place(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    # Expansion is additive: every ancestor stays visible, children are placed
    # under their parent instead of replacing the page.
    assert "expandedPackages" in text
    assert "expandedFiles" in text
    assert "function visibleNodeIds(" in text
    assert "function visibleTreeEdges(" in text
    assert "function buildLayout(" in text
    assert "function measurePackage(" in text
    assert "function measureFile(" in text
    assert "function measureSymbol(" in text
    assert "function flowRows(" in text
    assert "currentView" not in text
    assert "openOverview" not in text
    assert "openPackage" not in text
    assert "openFile" not in text

    # The hierarchy is wired as real tree edges: package -> file -> symbol.
    tree_edges = {
        (edge["from"], edge["to"])
        for edge in _network_edges(text)
        if edge.get("kind") == "TREE"
    }
    assert ("meta:pkg:(root)", "meta:file:app.py") in tree_edges
    assert ("meta:file:app.py", "module:app.py") in tree_edges
    assert ("module:app.py", "function:app.main") in tree_edges
    assert ("meta:file:app.py", "class:app.Signer") in tree_edges
    assert ("class:app.Signer", "function:app.Signer.sign") in tree_edges
    assert ("meta:pkg:pkg", "meta:file:pkg/helper.py") in tree_edges


def test_graph_html_has_interactive_controls(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    text = out.read_text(encoding="utf-8")

    assert "id='cl-collapse'" in text
    assert "id='cl-scope'" in text
    assert "id='cl-search'" in text
    assert "id='cl-results'" in text
    assert "id='cl-relations'" in text
    assert "id='cl-relpanel'" in text
    assert "data-rel='CALLS'" in text
    assert "data-rel='IMPORTS'" in text
    assert "data-rel='INHERITS'" in text
    assert "id='cl-rel-labels'" in text
    assert "id='cl-rel-clear'" in text
    assert "id='cl-labels'" in text
    assert "id='cl-fit'" in text
    assert "id='cl-zoom-in'" in text
    assert "id='cl-zoom-out'" in text
    assert "id='cl-detail'" in text
    assert "id='cl-hint'" in text
    assert "cl-ripple" not in text
    assert "window.__clFocus = focusTarget" in text
    assert "function focusTarget(" in text
    assert "function residualParts(" in text
    assert "Links off by default" in text
    assert "cl-back" not in text
    assert "cl-breadcrumb" not in text
    assert "Reveal in graph" in text
    assert "updateChrome" in text
    assert "refreshRelations" in text
    assert "computeRelations" in text
    # Relations are opt-in per kind and default to none.
    assert "relations: new Set()" in text
    assert "'CALLS', 'IMPORTS', 'INHERITS'" in text
    # The layout is explicit and frozen: nothing drifts after a view change.
    assert "physics: { enabled: false }" in text
    assert '"shape": "hexagon"' in text
    assert '"shape": "box"' in text


def test_graph_html_never_uses_force_physics(tmp_path) -> None:
    out = tmp_path / "graph.html"
    render_graph(_Store(_graph()), out)
    script = out.read_text(encoding="utf-8")

    assert "network.setOptions({ physics: { enabled: false } })" in script
    assert "network.stabilize(" not in script
    assert "function settle(" not in script
    assert "settleToken" not in script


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
