"""Pure UI helpers can be tested without a running Streamlit server."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from codelens.models import Citation, DocUnit
from codelens.ui.streamlit_app import _citation_markdown, _docs_from_file, _graph_file
from codelens.ui.streamlit_app import (
    _file_breadcrumb,
    _filter_docs,
    _group_files_by_folder,
    _is_run_dir,
    _load_metrics,
    _run_dirs,
    _zip_run,
    _doc_search_index,
)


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


def test_citation_markdown_links_to_the_analysed_repository(tmp_path: Path) -> None:
    citation = Citation(file="pkg/<img>.py", start_line=7, end_line=9)
    rendered = _citation_markdown(
        citation, "https://github.com/owner/repo", "release/1.0"
    )
    assert "<img>" not in rendered
    assert "%3Cimg%3E.py" in rendered
    assert "https://github.com/owner/repo/blob/release/1.0/" in rendered
    assert "#L7-L9" in rendered

    plain = _citation_markdown(citation)
    assert "http" not in plain
    assert "&lt;img&gt;" in plain


def test_graph_file_prefers_the_run_site_copy(tmp_path: Path) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "graph.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "graph.html").write_text("old", encoding="utf-8")
    assert _graph_file(tmp_path) == tmp_path / "site" / "graph.html"


def test_run_dirs_accepts_one_run_or_a_folder_of_runs(tmp_path: Path) -> None:
    single = tmp_path / "single"
    (single / "site").mkdir(parents=True)
    (single / "metrics.json").write_text("{}", encoding="utf-8")
    assert _is_run_dir(single)
    assert not _is_run_dir(single / "site")
    assert _run_dirs(single) == [single]

    nested = tmp_path / "runs" / "config" / "repo"
    nested.mkdir(parents=True)
    (nested / "graph.json").write_text("{}", encoding="utf-8")
    (tmp_path / "runs" / "not-a-run").mkdir()
    found = _run_dirs(tmp_path / "runs")
    assert found == [nested]

    too_deep = tmp_path / "deep" / "a" / "b" / "c" / "run"
    too_deep.mkdir(parents=True)
    (too_deep / "docs.json").write_text("{}", encoding="utf-8")
    assert _run_dirs(tmp_path / "deep") == []


def test_doc_filter_matches_every_token_and_ranks_names_first() -> None:
    first = DocUnit(
        id="function:pkg/a.py:sign",
        kind="function",
        repo="repo",
        name="sign",
        summary="Signs a payload with a secret key.",
        claims=[],
        citations=[Citation(file="pkg/a.py", start_line=2, end_line=4)],
        text="Long body mentioning tokens.",
    )
    second = DocUnit(
        id="module:pkg/b.py",
        kind="module",
        repo="repo",
        name="helpers",
        summary="Utility helpers.",
        claims=[],
        citations=[Citation(file="pkg/b.py", start_line=1, end_line=9)],
        text="Signs tokens in the helper body.",
    )
    docs = [first, second]
    index = _doc_search_index(docs)

    # Every token must match, and a name hit beats a body-only hit.
    ranked = _filter_docs(docs, index, "sign token", "All", "All files")
    assert [doc.id for doc, _ in ranked] == [first.id, second.id]
    assert ranked[0][1] > ranked[1][1]

    # A file filter accepts both full paths and a bare basename.
    assert [doc.id for doc, _ in _filter_docs(docs, index, "", "All", "pkg/a.py")] == [first.id]
    assert [doc.id for doc, _ in _filter_docs(docs, index, "", "All", "b.py")] == [second.id]
    assert not _filter_docs(docs, index, "missing", "All", "All files")


def test_files_are_grouped_into_readable_folders() -> None:
    folders = _group_files_by_folder(
        ["src/routes/b.py", "src/routes/a.py", "src/models/m.py", "top.py"]
    )
    assert list(folders) == ["(root)", "src/models", "src/routes"]
    assert folders["src/routes"] == ["src/routes/a.py", "src/routes/b.py"]
    assert _file_breadcrumb("src/routes/a.py") == "src/routes<span>›</span><b>a.py</b>"


def test_zip_run_packages_the_whole_run(tmp_path: Path) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "docs.json").write_text("{}", encoding="utf-8")
    (tmp_path / "site" / "graph.html").write_text("<html></html>", encoding="utf-8")

    data, skipped = _zip_run(tmp_path)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())

    assert skipped == 0
    assert "docs.json" in names
    assert "site/graph.html" in names
