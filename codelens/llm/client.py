"""LLM client with disk caching, retries, rate limiting and failover."""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from typing import Any

import jsonschema
from jsonschema import ValidationError

from codelens.config import Config
from codelens.llm.cache import DiskCache, make_cache_key
from codelens.llm.providers import (
    ProviderError,
    RateLimitError,
    TimeoutError,
    build_provider,
)
from codelens.llm.ratelimit import RateLimiter
from codelens.llm.stats import LOGGER
from codelens.security import redact

_MISS = object()
_CALL_LOCK = threading.Lock()
_CALLS_USED = 0

REPAIR_SUFFIX = (
    "\n\nThe previous response was invalid JSON for the schema. Error: {error}. "
    "Return corrected JSON only."
)


class BudgetExceeded(RuntimeError):
    """Raised before a call that would exceed the process-wide call ceiling."""


def _strip_fences(text: str) -> str:
    """Remove a single markdown code fence around a JSON response."""

    value = text.strip()
    if value.startswith("```"):
        value = value.split("\n", 1)[-1]
        if value.rstrip().endswith("```"):
            value = value.rstrip()[:-3]
    return value.strip()


class LLMClient:
    """Generate structured (or plain) LLM responses through a failover chain."""

    def __init__(self, config: Config, stage: str = "generic") -> None:
        self.config = config
        self.stage = str(stage)
        self.cache = DiskCache(config.cache_dir)
        self.rate_limiter = RateLimiter(config.rpm)
        entries = config.llm or [("mock", "mock-v1")]
        self.providers = [build_provider(name, config) for name, _model in entries]
        LOGGER.configure(config.runs_dir)

    @staticmethod
    def _prompt_hash(prompt: str) -> str:
        return hashlib.sha256(prompt.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_instance(instance: Any, schema: dict[str, Any] | None) -> Any:
        if schema is None:
            return instance
        jsonschema.validate(instance=instance, schema=schema)
        return instance

    @staticmethod
    def _validate(text: str, schema: dict[str, Any] | None) -> Any:
        if schema is None:
            # No wire format requested: return the provider text verbatim.
            return text
        data = json.loads(_strip_fences(text))
        return LLMClient._validate_instance(data, schema)

    def _valid_cache_entry(self, cached: Any, schema: dict[str, Any] | None) -> Any:
        try:
            return self._validate_instance(cached, schema)
        except (ValidationError, ValueError, TypeError):
            return _MISS

    def _reserve_call(self) -> None:
        """Count one real attempt against the process-wide cost ceiling."""

        global _CALLS_USED
        limit = max(1, int(getattr(self.config, "max_total_calls", 1000)))
        with _CALL_LOCK:
            if _CALLS_USED >= limit:
                raise BudgetExceeded(
                    f"LLM call budget exhausted: {_CALLS_USED}/{limit}"
                )
            _CALLS_USED += 1

    @classmethod
    def reset_call_counter(cls) -> None:
        """Reset the shared counter (used by isolated tests)."""

        global _CALLS_USED
        with _CALL_LOCK:
            _CALLS_USED = 0

    @classmethod
    def calls_used(cls) -> int:
        with _CALL_LOCK:
            return _CALLS_USED

    def _log(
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
        LOGGER.log(
            stage,
            provider,
            model,
            prompt_hash,
            cache_hit,
            attempts,
            ok,
            latency_ms,
            error,
        )

    def _cooldown_remaining(self, provider_name: str, provider: Any) -> float:
        """Largest active cooldown for a provider, in seconds."""

        try:
            parked_until = float(getattr(provider, "cooldown_until", 0.0) or 0.0)
        except (TypeError, ValueError):
            parked_until = 0.0
        return max(
            0.0,
            parked_until - time.time(),
            self.rate_limiter.cooldown_remaining(provider_name),
        )

    def generate(
        self,
        prompt: str,
        schema: dict[str, Any] | None = None,
        stage: str | None = None,
        tag: str = "",
        temperature: float | None = None,
        max_tokens: int = 1024,
    ) -> dict[str, Any] | str:
        """Return one validated response, using cache, retries and failover.

        ``tag`` is accepted for call-site readability (for example
        ``"function:sign"``); the cache key intentionally depends only on the
        provider, model, prompt, schema and decoding parameters.
        """

        del tag  # documented, intentionally not part of the cache key
        started = time.perf_counter()
        stage_name = stage or self.stage
        temperature = 0.0 if temperature is None else float(temperature)
        prompt_hash = self._prompt_hash(prompt)
        entries = self.config.llm or [("mock", "mock-v1")]
        primary = entries[0]
        primary_key = make_cache_key(
            primary[0], primary[1], prompt, schema, temperature, max_tokens
        )

        def elapsed_ms() -> float:
            return (time.perf_counter() - started) * 1000.0

        # Fast path: the first provider's key is the canonical request key.
        # Cached values are validated exactly like fresh responses so a poisoned
        # cache file can never bypass the output schema.
        cached = self.cache.get(primary_key)
        if cached is not None:
            value = self._valid_cache_entry(cached, schema)
            if value is not _MISS:
                self._log(
                    stage_name, primary[0], primary[1], prompt_hash,
                    True, 0, True, elapsed_ms(),
                )
                return value
            self.cache.delete(primary_key)

        failures: list[str] = []
        total_attempts = 0
        max_attempts = max(1, int(self.config.max_retries))
        cooldown_budget = max(0, int(getattr(self.config, "cooldown_wait", 0) or 0))
        waited = 0.0

        while True:
            failures = []
            for (provider_name, model), provider in zip(entries, self.providers):
                key = (
                    primary_key
                    if (provider_name, model) == primary
                    else make_cache_key(
                        provider_name, model, prompt, schema, temperature, max_tokens
                    )
                )
                # A previous failover or retry round may have filled this key.
                cached = self.cache.get(key)
                if cached is not None:
                    value = self._valid_cache_entry(cached, schema)
                    if value is not _MISS:
                        self._log(
                            stage_name, provider_name, model, prompt_hash,
                            True, 0, True, elapsed_ms(),
                        )
                        return value
                    self.cache.delete(key)

                if not provider.has_key():
                    failures.append(f"{provider_name}/{model}: no API key")
                    continue

                remaining = self._cooldown_remaining(provider_name, provider)
                if remaining > 0:
                    failures.append(
                        f"{provider_name}/{model}: cooling down ({remaining:.0f}s)"
                    )
                    continue

                attempts = 0

                def invoke(prompt_text: str, active_schema: dict[str, Any] | None) -> Any:
                    """Call a provider, with one fallback for Groq's empty JSON."""

                    nonlocal attempts
                    try:
                        return provider.generate(
                            prompt_text,
                            model,
                            active_schema,
                            temperature,
                            max_tokens,
                            self.config.timeout,
                        )
                    except ProviderError as exc:
                        # Groq can reject a structured request with an empty
                        # generation. The prompt already contains the schema, so
                        # a plain-text retry is safe and still locally validated.
                        if (
                            active_schema is not None
                            and exc.status_code == 400
                            and "json_validate_failed" in str(exc)
                        ):
                            self.rate_limiter.wait(provider_name)
                            self._reserve_call()
                            attempts += 1
                            return provider.generate(
                                prompt_text,
                                model,
                                None,
                                temperature,
                                max_tokens,
                                self.config.timeout,
                            )
                        raise

                for index in range(max_attempts):
                    self.rate_limiter.wait(provider_name)
                    self._reserve_call()
                    attempts += 1
                    try:
                        raw = invoke(prompt, schema)
                        try:
                            result = self._validate(raw, schema)
                        except (ValueError, TypeError, ValidationError) as exc:
                            # Exactly one schema-repair attempt per bad response.
                            repair_prompt = prompt + REPAIR_SUFFIX.format(error=exc)
                            self.rate_limiter.wait(provider_name)
                            self._reserve_call()
                            attempts += 1
                            repaired = invoke(repair_prompt, schema)
                            result = self._validate(repaired, schema)

                        try:
                            self.cache.put(key, result)
                        except OSError:
                            pass  # caching must never turn success into failure
                        self._log(
                            stage_name, provider_name, model, prompt_hash,
                            False, attempts, True, elapsed_ms(),
                        )
                        return result

                    except RateLimitError as exc:
                        self.rate_limiter.set_cooldown(provider_name, 60.0)
                        provider.cooldown_until = time.time() + 60.0
                        failures.append(
                            f"{provider_name}/{model}: rate limited "
                            f"(HTTP {exc.status_code or 429})"
                        )
                        break
                    except (TimeoutError, ProviderError) as exc:
                        failures.append(
                            f"{provider_name}/{model}: provider error: {exc}"
                            + (f" (HTTP {exc.status_code})" if exc.status_code else "")
                        )
                        if index + 1 < max_attempts:
                            time.sleep(0.5 * (2 ** min(index, 4)) + random.uniform(0.0, 0.1))
                        continue
                    except Exception as exc:  # invalid repair, malformed response, ...
                        failures.append(
                            f"{provider_name}/{model}: {type(exc).__name__}: {exc}"
                        )
                        break

                # Exhausted retries (or a rate limit): try the next provider.
                total_attempts += attempts

            # Only quota/cooldown failures are worth waiting for. Other errors
            # (bad key, bad model, malformed response) fail immediately.
            quota_only = bool(failures) and all(
                "cooling down" in item or "rate limited" in item
                for item in failures
            )
            if not quota_only or waited >= cooldown_budget:
                break

            waits = [
                self._cooldown_remaining(name, provider)
                for (name, _model), provider in zip(entries, self.providers)
            ]
            waits = [value for value in waits if value > 0]
            if not waits:
                break
            sleep_for = min(min(waits), cooldown_budget - waited)
            if sleep_for <= 0:
                break
            time.sleep(sleep_for)
            waited += sleep_for

        self._log(
            stage_name,
            entries[0][0],
            entries[0][1],
            prompt_hash,
            False,
            total_attempts,
            False,
            elapsed_ms(),
            error=redact("; ".join(failures))[:500],
        )
        raise RuntimeError("All LLM providers failed: " + redact("; ".join(failures)))

    def stats(self) -> dict[str, dict[str, int]]:
        """Aggregated counters from the global call logger."""

        return LOGGER.summary()
