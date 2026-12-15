from __future__ import annotations

"""Git-diff driven incremental regeneration."""

from .incremental import apply_update, detect_changes

__all__ = ["detect_changes", "apply_update"]

