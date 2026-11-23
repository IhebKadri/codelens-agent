"""Tool surface exposed to the exploration agent.

Every tool is deterministic; only the *choice* of tool is LLM-driven. Two
tools (`search_files`, `read_file`) do not use the graph and are used by the
no-graph ablation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

EXCLUDED_DIRS = {".git", ".venv", "__pycache__", "build", "dist", "docs", "tests", "test"}


class AgentTools:
    """Execute the structured actions returned by the exploration planner."""

    def __init__(self, store: Any):
        self.store = store
        self.repo_path = Path(store.repo_path)

    def _resolve(self, argument: str) -> str | None:
        argument = argument.strip()
        if argument.startswith(("function:", "class:", "module:", "file:")):
            return argument
        hits = self.store.search_symbols(argument, limit=1)
        return hits[0] if hits else None

    def _source_files(self) -> list[Path]:
        return [
            p for p in self.repo_path.rglob("*.py")
            if not set(p.relative_to(self.repo_path).parts[:-1]) & EXCLUDED_DIRS
        ]

    def _read_file_lines(self, file: str, start: int = 1, count: int = 40) -> str:
        path = self.repo_path / file
        if not path.is_file():
            return f"File not found: {file}"
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        end = min(len(lines), start + count - 1)
        return "\n".join(f"{i + 1:4d}: {lines[i]}" for i in range(start - 1, end))

    def run(self, name: str, argument: str, max_chars: int = 1400) -> str:
        handlers = {
            "read_function": self._read_function,
            "find_references": self._find_references,
            "get_callers": self._get_callers,
            "get_callees": self._get_callees,
            "search_symbols": self._search_symbols,
            "trace_call_path": self._trace_path,
            "search_files": self._search_files,
            "read_file": self._read_file,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"Unknown tool: {name}"
        try:
            result = handler(argument)
        except Exception as exc:  # a broken tool must not kill the pipeline
            result = f"Tool {name} failed: {type(exc).__name__}"
        return result[:max_chars]

    def _read_function(self, argument: str) -> str:
        node_id = self._resolve(argument)
        if node_id is None:
            return f"No symbol matching {argument!r}"
        return self.store.read_symbol(node_id, max_lines=50)

    def _find_references(self, argument: str) -> str:
        ids = self.store.find_references(argument.strip(), limit=8)
        return "\n".join(ids) if ids else "No references found"

    def _get_callers(self, argument: str) -> str:
        node_id = self._resolve(argument)
        ids = self.store.callers(node_id, limit=8) if node_id else []
        return "\n".join(ids) if ids else "No callers found"

    def _get_callees(self, argument: str) -> str:
        node_id = self._resolve(argument)
        ids = self.store.callees(node_id, limit=8) if node_id else []
        return "\n".join(ids) if ids else "No callees found"

    def _search_symbols(self, argument: str) -> str:
        ids = self.store.search_symbols(argument.strip(), limit=8)
        return "\n".join(ids) if ids else "No symbols found"

    def _trace_path(self, argument: str) -> str:
        parts = [p.strip() for p in re.split(r"->|to|→", argument) if p.strip()]
        if len(parts) < 2:
            return "Usage: source_symbol -> target_symbol"
        src = self._resolve(parts[0])
        dst = self._resolve(parts[-1])
        if not src or not dst:
            return "One of the symbols was not found"
        paths = self.store.trace_path(src, dst, max_depth=6)
        return "\n".join(" -> ".join(path) for path in paths[:3]) if paths else "No call path found"

    def _search_files(self, argument: str) -> str:
        term = argument.strip().lower()
        matches: list[str] = []
        for path in self._source_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            if term in text.lower():
                rel = path.relative_to(self.repo_path).as_posix()
                matches.append(f"{rel}: {term!r} found")
                if len(matches) == 8:
                    break
        return "\n".join(matches) if matches else "No file contains that term"

    def _read_file(self, argument: str) -> str:
        match = re.match(r"([^\s:]+)(?::(\d+))?", argument.strip())
        if not match:
            return "Usage: path/to/file.py[:line]"
        return self._read_file_lines(match.group(1), int(match.group(2) or 1))
