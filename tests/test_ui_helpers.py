"""Pure UI helpers can be tested without a running Streamlit server."""

from __future__ import annotations

import json
from pathlib import Path

from codelens.models import Citation, DocUnit
from codelens.ui.streamlit_app import _citation_markdown, _docs_from_file, _graph_file
from codelens.ui.streamlit_app import _load_metrics


def test_docs_and_metrics_load_from_a_run_dir(tmp_path: Path) -> None:
    doc = DocUnit(
        id="function:pkg/a.py:f",
        kind="function",
        repo="repo",
        name="f",
        summary="Does f.",
        claims=[],
        citations=[Citation(file="pkg/a.py", start_line=2, end_line=4)],
        text="Does f.",
    )
    (tmp_path / "docs.json").write_text(
        json.dumps({"docs": [doc.to_dict()]}), encoding="utf-8"
    )
    (tmp_path / "metrics.json").write_text(
        json.dumps({"doc_units": 1, "graph_nodes": 3}), encoding="utf-8"
    )

    assert [item.id for item in _docs_from_file(tmp_path / "docs.json")] == [doc.id]
    assert _load_metrics(tmp_path)["graph_nodes"] == 3


def test_citation_markdown_escapes_labels(tmp_path: Path) -> None:
    citation = Citation(file="pkg/<img>.py", start_line=7, end_line=9)
    rendered = _citation_markdown(citation)
    assert "<img>" not in rendered
    assert "%3Cimg%3E.py" in rendered
    assert "#L7-L9" in rendered


def test_graph_file_prefers_the_run_site_copy(tmp_path: Path) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "graph.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "graph.html").write_text("old", encoding="utf-8")
    assert _graph_file(tmp_path) == tmp_path / "site" / "graph.html"
