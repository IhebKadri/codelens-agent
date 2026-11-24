"""Global per-stage call accounting for LLM requests.

One JSON line per ``generate()`` call is appended to
``<runs_dir>/llm_calls.jsonl``.  In-memory counters are rebuilt from that file
when the logger is configured, so summaries survive a process restart.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from codelens.security import redact

FIELDS = ("calls", "cache_hits", "api_calls", "errors", "attempts")


class CallLogger:
    """Process-wide singleton collecting call statistics."""

    _instance: "CallLogger | None" = None

    def __new__(cls) -> "CallLogger":
        if cls._instance is None:
            obj = super().__new__(cls)
            obj._lock = threading.RLock()
            obj._runs_dir = Path("runs")
            obj._path = Path("runs") / "llm_calls.jsonl"
            obj._totals: dict[str, dict[str, int]] = {}
            cls._instance = obj
        return cls._instance

    @staticmethod
    def _blank() -> dict[str, int]:
        return {field: 0 for field in FIELDS}

    def _accumulate(self, stage: str, record: dict[str, Any]) -> None:
        counts = self._totals.setdefault(str(stage), self._blank())
        attempts = int(record.get("attempts", 0) or 0)
        counts["calls"] += 1
        counts["attempts"] += attempts
        if bool(record.get("cache_hit", False)):
            counts["cache_hits"] += 1
        else:
            counts["api_calls"] += 1
        if not bool(record.get("ok", False)):
            counts["errors"] += 1

    def configure(self, runs_dir: str | Path) -> None:
        """Point the logger at ``runs_dir`` and reload counters from disk."""

        with self._lock:
            self._runs_dir = Path(runs_dir)
            self._runs_dir.mkdir(parents=True, exist_ok=True)
            self._path = self._runs_dir / "llm_calls.jsonl"
            self._totals = {}
            if self._path.is_file():
                try:
                    lines = self._path.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeError):
                    lines = []
                for line in lines:
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict):
                        self._accumulate(record.get("stage", "generic"), record)

    @property
    def path(self) -> Path:
        return self._path

    def log(
        self,
        stage: str,
        provider: str,
        model: str,
        prompt_hash: str,
        cache_hit: bool,
        attempts: int,
        ok: bool,
        latency_ms: float,
        error: str = "",
    ) -> None:
        """Append one JSON line and update the in-memory counters."""

        record: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
            "stage": str(stage),
            "provider": str(provider),
            "model": str(model),
            "prompt_hash": str(prompt_hash),
            "cache_hit": bool(cache_hit),
            "attempts": int(attempts),
            "ok": bool(ok),
            "latency_ms": round(float(latency_ms), 3),
            "error": redact(str(error))[:500],
        }
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
                handle.write("\n")
            self._accumulate(record["stage"], record)

    def summary(self) -> dict[str, dict[str, int]]:
        """Return counters keyed by stage (five integer fields per stage)."""

        with self._lock:
            return {stage: dict(counts) for stage, counts in self._totals.items()}

    def dump_summary(self, path: str | Path) -> dict[str, dict[str, int]]:
        """Write the summary as JSON to ``path`` and return it."""

        result = self.summary()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        return result

    def reset(self, truncate: bool = False) -> None:
        """Clear counters; optionally truncate the JSONL file as well."""

        with self._lock:
            self._totals = {}
            if truncate and self._path.is_file():
                with self._path.open("w", encoding="utf-8"):
                    pass


LOGGER = CallLogger()
