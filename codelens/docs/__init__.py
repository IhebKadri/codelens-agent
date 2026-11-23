"""Documentation rendering helpers for CodeLens.

The public entry point is :func:`codelens.docs.render.render_site`, which turns
:class:`~codelens.models.DocUnit` objects into a small MkDocs site.
"""

from __future__ import annotations

from .render import render_site

__all__ = ["render_site"]
