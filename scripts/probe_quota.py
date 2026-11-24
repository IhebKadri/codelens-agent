"""Probe real provider quotas with exactly one minimal call per provider.

Credentials are never printed: output only reports whether a key is present,
the HTTP status, success/failure and any rate-limit headers returned.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from codelens.config import Config
from codelens.llm.providers import (
    BaseProvider,
    ProviderError,
    build_provider,
)

PROMPT = 'Return a small JSON object: {"ok": true}'
TINY_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
}


def probe(provider: BaseProvider, model: str) -> None:
    print(f"provider: {provider.name}  model: {model}")
    has_key = provider.has_key()
    print(f"  key present: {'yes' if has_key else 'no'}")
    if not has_key:
        print("  skipped: no API key configured; no quota consumed")
        return
    success = False
    error = ""
    try:
        text = provider.generate(
            PROMPT,
            model,
            schema=TINY_SCHEMA,
            temperature=0.0,
            max_tokens=256,
            timeout=15,
        )
        success = bool(text.strip())
        if not success:
            error = "empty response"
    except ProviderError as exc:
        error = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # defensive: still report without leaking a key
        error = f"{type(exc).__name__}: {exc}"
    status = provider.last_status if provider.last_status is not None else "no HTTP response"
    print(f"  HTTP status: {status}")
    print(f"  success: {'yes' if success else 'no'}")
    headers = provider.last_headers
    print("  rate-limit headers: " + (
        ", ".join(f"{name}={value}" for name, value in sorted(headers.items()))
        if headers else "none observed"
    ))
    if error:
        print(f"  error: {error}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-real",
        action="store_true",
        help="do not contact any real provider",
    )
    args = parser.parse_args()

    config = Config.from_env()
    if args.skip_real:
        print("Skipping real providers (--skip-real); no quota consumed.")
        return

    seen: set[str] = set()
    real: list[tuple[str, str]] = []
    # Deduplicate while preserving failover order: one call per real provider.
    for name, model in config.llm:
        if name != "mock" and name not in seen:
            seen.add(name)
            real.append((name, model))
    if not real:
        print("Only mock is configured; no real quota was consumed.")
        return

    for name, model in real:
        provider = build_provider(name, config)
        probe(provider, model)


if __name__ == "__main__":
    main()
