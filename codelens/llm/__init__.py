"""LLM facade: caching, rate limiting, statistics, providers and client."""

from __future__ import annotations

from codelens.llm.cache import DiskCache, cache_key, make_cache_key
from codelens.llm.client import LLMClient
from codelens.llm.providers import (
    BaseProvider,
    GeminiProvider,
    GroqProvider,
    MockProvider,
    ProviderError,
    RateLimitError,
    TimeoutError,
    build_provider,
)
from codelens.llm.ratelimit import RateLimiter
from codelens.llm.stats import LOGGER, CallLogger

__all__ = [
    "BaseProvider",
    "CallLogger",
    "DiskCache",
    "GeminiProvider",
    "GroqProvider",
    "LLMClient",
    "LOGGER",
    "MockProvider",
    "ProviderError",
    "RateLimitError",
    "RateLimiter",
    "TimeoutError",
    "build_provider",
    "cache_key",
    "make_cache_key",
]
