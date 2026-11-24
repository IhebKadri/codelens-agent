"""Contained file access for repository-relative paths.

LLMs, generated JSON artifacts and user input can all supply file paths. Every
such path is resolved against a trusted repository root and rejected when it
escapes that root. Source reads are also size-capped so one generated path can
never turn into an unbounded read.
"""

from __future__ import annotations

from pathlib import Path

MAX_SOURCE_BYTES = 2 * 1024 * 1024


def contained_path(root: str | Path, relative: str | Path) -> Path:
    """Resolve ``relative`` under ``root`` and refuse traversal/absolute paths."""

    root_path = Path(root).resolve()
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"Path must stay inside the repository: {relative}")
    resolved = (root_path / candidate).resolve()
    if not resolved.is_relative_to(root_path):
        raise ValueError(f"Path escapes the repository: {relative}")
    return resolved


def safe_read(
    root: str | Path,
    relative: str | Path,
    *,
    max_bytes: int = MAX_SOURCE_BYTES,
    require_py: bool = False,
) -> str:
    """Read a text file under ``root`` with traversal and size protection."""

    path = contained_path(root, relative)
    if require_py and path.suffix.lower() != ".py":
        raise ValueError(f"Only Python files are readable: {relative}")
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {relative}")
    if path.stat().st_size > max_bytes:
        raise ValueError(f"File is too large to read: {relative}")
    return path.read_text(encoding="utf-8", errors="replace")
