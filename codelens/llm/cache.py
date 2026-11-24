"""Deterministic on-disk cache for LLM responses.

A cache key is the SHA-256 digest of the canonical JSON representation of the
provider, model, prompt, schema and decoding parameters.  Values are UTF-8 JSON
files written atomically (temporary file followed by ``os.replace``), so a
concurrent or interrupted run can never expose a half-written response.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def make_cache_key(
    provider: str,
    model: str,
    prompt: str,
    schema: dict[str, Any] | None,
    temperature: float | None,
    max_tokens: int,
) -> str:
    """Return the stable hex digest used as the cache file name."""

    payload = {
        "provider": str(provider),
        "model": str(model),
        "prompt": prompt,
        "schema": schema,
        "temperature": temperature,
        "max_tokens": int(max_tokens),
    }
    # Canonical form: sorted keys, standard json.dumps separators, so the
    # digest can be recomputed independently by callers and tests.
    encoded = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# Backwards/forwards compatible shorter name used by some callers.
cache_key = make_cache_key


class DiskCache:
    """A minimal JSON file cache with atomic writes and safe reads."""

    def __init__(self, cache_dir: str | Path):
        self.dir = Path(cache_dir)

    def ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def get(self, key: str) -> Any | None:
        """Return the cached value, or ``None`` for a miss/corrupt entry."""

        path = self.path_for(key)
        try:
            raw = path.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, OSError, UnicodeError):
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None

    def put(self, key: str, value: Any) -> None:
        """Atomically store ``value`` under ``key``."""

        self.ensure()
        target = self.path_for(key)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{key}.", suffix=".tmp", dir=str(self.dir)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(
                    value,
                    handle,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def delete(self, key: str) -> None:
        """Remove one cache entry (used when it fails schema validation)."""

        try:
            self.path_for(key).unlink(missing_ok=True)
        except OSError:
            pass

    def clear(self) -> None:
        """Delete all cached JSON files (and leftover temporary files)."""

        if not self.dir.is_dir():
            return
        for pattern in ("*.json", ".*.tmp"):
            for path in self.dir.glob(pattern):
                try:
                    path.unlink()
                except OSError:
                    pass
