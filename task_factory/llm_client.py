"""LLM client: structured JSON output, retries, primary -> fallback providers, record/replay.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ADR-08.

Every LLM call in the factory goes through :meth:`LLMClient.complete_json`, which

1. derives a deterministic cache key from the PRIMARY provider + model + temperature + prompts
   + schema (the logical request; independent of which provider finally answers),
2. serves the call from ``LLM_CACHE_DIR`` in ``replay`` mode (no API key, no network),
3. otherwise asks the **primary** provider, with bounded retries (``1 + LLM_MAX_RETRIES``
   attempts, jittered exponential backoff) on transient errors and on invalid JSON /
   schema-validation failures (the validation error is fed back to the model),
4. if the primary is exhausted by a *recoverable* failure and a **fallback** provider is
   configured, asks the fallback once, sequentially, with the same logical request and the
   same bounded retry policy,
5. validates the answer with the caller's Pydantic schema (invalid output is never returned)
   and, in ``record`` mode, persists the request/response pair (never keys or headers).

Providers (all implement :class:`Transport` and return the model's raw text; provider-specific
objects never leave this module):

* ``openai``      - OpenAI Chat Completions REST via ``httpx`` (native JSON-schema output).
* ``groq``        - Groq's OpenAI-compatible Chat Completions REST via ``httpx``.
* ``google-genai`` (aliases ``gemini``, ``google``) - Google Gemini via the google-genai SDK.

Recommended setup: ``LLM_PROVIDER=openai`` (primary) with ``LLM_FALLBACK_PROVIDER=google-genai``.

Failure handling per provider attempt:

==============================================  ======================  =====================
Failure                                          Retry same provider     Then fallback?
==============================================  ======================  =====================
HTTP 429, 408, 5xx, timeout, connection error    yes (bounded)           yes
HTTP 413 / 429 token budget (TPM "too large")    no (cannot succeed)     yes, immediately
HTTP 429 ``insufficient_quota`` (OpenAI)         no (cannot succeed)     yes, immediately
context window exceeded (400/413)                no (cannot succeed)     yes, immediately
invalid / empty / malformed JSON output          yes, with feedback      yes
HTTP 401 / 403 (auth), 404 (unknown model)       no -> ``ConfigError``   no
HTTP 400 / 422 / other 4xx incl. plain 413      no -> ``LLMError``      no
missing key / unsupported provider               no -> ``ConfigError``   no
==============================================  ======================  =====================

If every configured provider fails, an ``LLMError`` (or ``LLMResponseInvalid`` when all of them
returned invalid output) names each provider and its failure category; API keys are redacted
from every message, log line and cache entry.

Configuration (``config.get_settings()``; the only place env vars are read):

* primary: ``LLM_PROVIDER``, ``LLM_MODEL``, ``LLM_API_KEY``,
* fallback: ``LLM_FALLBACK_ENABLED``, ``LLM_FALLBACK_PROVIDER``, ``LLM_FALLBACK_MODEL``,
  ``LLM_FALLBACK_API_KEY`` - read with ``getattr`` defaults, so the fallback stays disabled
  until these settings exist in ``config.py``,
* shared: ``LLM_MODE``, ``LLM_TEMPERATURE``, ``LLM_TIMEOUT_SEC``, ``LLM_MAX_RETRIES``,
  ``LLM_MAX_PARALLEL``, ``LLM_CACHE_DIR``.

SDK/HTTP libraries are imported lazily on the first real call, so ``replay`` mode and
:class:`FakeLLM` need neither network libraries nor API keys.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import random
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, get_args

from pydantic import BaseModel, ValidationError

from task_factory.config import get_settings
from task_factory.errors import ConfigError, LLMError, LLMResponseInvalid
from task_factory.schemas import LLMMode

logger = logging.getLogger("task_factory.llm_client")

T = TypeVar("T", bound=BaseModel)

CACHE_FORMAT_VERSION = 1
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

_VALID_MODES: tuple[str, ...] = tuple(get_args(LLMMode)) or ("live", "record", "replay")
_MAX_FEEDBACK_CHARS = 2000
_BACKOFF_BASE_SEC = 1.0
_BACKOFF_CAP_SEC = 30.0
_PROMPT_SECTION_RE = re.compile(r"^=== (SYSTEM|USER) ===[ \t]*$", re.MULTILINE)
_PLACEHOLDER_RE = re.compile(r"\{\{([a-z_][a-z0-9_]*)\}\}")

GENAI_PROVIDERS = frozenset({"google-genai", "gemini", "google"})
GROQ_PROVIDERS = frozenset({"groq"})
OPENAI_PROVIDERS = frozenset({"openai"})
SUPPORTED_PROVIDERS = GENAI_PROVIDERS | GROQ_PROVIDERS | OPENAI_PROVIDERS
GROQ_CHAT_COMPLETIONS_URL = "https://api.groq.com/openai/v1/chat/completions"
OPENAI_CHAT_COMPLETIONS_URL = "https://api.openai.com/v1/chat/completions"

# Failure categories (see the module docstring table).
TRANSIENT_CATEGORIES = frozenset({"rate_limit", "server_error", "timeout", "network", "unknown"})
# Retrying the SAME provider cannot succeed, but another provider may:
TOKEN_LIMIT = "token_limit"          # request exceeds the provider's token budget (Groq 413 TPM)
QUOTA_EXHAUSTED = "quota_exhausted"  # account quota/billing exhausted (OpenAI insufficient_quota)
CONTEXT_LIMIT = "context_limit"      # prompt exceeds the model's context window
FALLBACK_ONLY_CATEGORIES = frozenset({TOKEN_LIMIT, QUOTA_EXHAUSTED, CONTEXT_LIMIT})
INVALID_OUTPUT = "invalid_output"
_TOKEN_LIMIT_MARKERS = ("token", "tpm", "rate_limit", "rate limit", "context length",
                        "context window")
# Machine-readable code only: Gemini reuses "exceeded your current quota ... billing" prose for
# per-minute limits, which a retry can still clear.
_QUOTA_MARKERS = ("insufficient_quota",)
_REQUEST_TOO_LARGE_MARKERS = ("request too large",)
_CONTEXT_MARKERS = ("context_length_exceeded", "maximum context length", "context window",
                    "input token count", "exceeds the maximum number of tokens")
_CONFIG_CATEGORIES = frozenset({"auth", "not_found"})


class Transport(Protocol):
    """Provider interface: sends one request and returns the raw text of the model's reply.

    Raise :class:`LLMError`/:class:`ConfigError` for fatal problems; any other exception is
    classified by :func:`classify_error` (HTTP status, timeout, network).
    """

    def __call__(
        self, *, system: str, user: str, json_schema: dict[str, Any], temperature: float,
        timeout_sec: float,
    ) -> str: ...


class ProviderError(Exception):
    """An HTTP-level failure reported by a provider adapter (``code`` = HTTP status).

    ``error_code``/``error_type`` carry the provider's machine-readable error fields (e.g.
    Groq's ``"rate_limit_exceeded"`` / ``"tokens"``) so classification does not rely on prose.
    """

    def __init__(self, provider: str, message: str, *, status: int | None = None,
                 error_code: str = "", error_type: str = "") -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.code = status
        self.error_code = error_code
        self.error_type = error_type


class _ProviderExhausted(Exception):
    """Internal: one provider failed recoverably after all its attempts."""

    def __init__(self, provider: str, category: str, detail: str, attempts: int) -> None:
        super().__init__(f"{provider}: {category}")
        self.provider = provider
        self.category = category
        self.detail = detail
        self.attempts = attempts


@dataclass
class _ProviderSlot:
    """One configured provider in the primary -> fallback chain (transport created lazily)."""

    role: str  # "primary" | "fallback"
    provider: str
    model: str
    factory: Callable[[], Transport] | None
    transport: Transport | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def label(self) -> str:
        return provider_display_name(self.provider)


def compute_cache_key(
    *, provider: str, model: str, temperature: float, system: str, user: str,
    json_schema: Mapping[str, Any],
) -> str:
    """Deterministic SHA-256 key over everything that defines the logical request."""
    payload = {
        "v": CACHE_FORMAT_VERSION,
        "provider": provider,
        "model": model,
        "temperature": float(temperature),
        "system": system,
        "user": user,
        "schema": json_schema,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LLMClient:
    """Structured-output LLM client with an optional fallback provider.

    Construct via :func:`get_llm_client`. ``provider``/``model``/``transport_factory`` describe
    the primary provider; ``fallback_*`` (all three required) add a fallback provider.
    """

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        mode: LLMMode = "live",
        temperature: float = 0.0,
        timeout_sec: float = 120.0,
        max_retries: int = 3,
        max_parallel: int = 3,
        cache_dir: Path | None = None,
        transport_factory: Callable[[], Transport] | None = None,
        fallback_provider: str | None = None,
        fallback_model: str | None = None,
        fallback_transport_factory: Callable[[], Transport] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        secrets: Sequence[str] = (),
    ) -> None:
        if mode not in _VALID_MODES:
            raise ConfigError(f"Invalid LLM mode {mode!r}; expected one of {_VALID_MODES}")
        if mode in ("record", "replay") and cache_dir is None:
            raise ConfigError(f"LLM mode {mode!r} requires a cache directory")
        if max_retries < 0:
            raise ConfigError("LLM max_retries must be >= 0")
        fallback_parts = (fallback_provider, fallback_model, fallback_transport_factory)
        if any(p is not None for p in fallback_parts) and not all(fallback_parts):
            raise ConfigError("fallback_provider, fallback_model and fallback_transport_factory "
                              "must be given together")
        self.provider = provider
        self.model = model
        self.mode: LLMMode = mode
        self.temperature = float(temperature)
        self.timeout_sec = float(timeout_sec)
        self.max_retries = int(max_retries)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._slots = [_ProviderSlot("primary", provider, model, transport_factory)]
        if fallback_transport_factory is not None:
            self._slots.append(_ProviderSlot("fallback", str(fallback_provider),
                                             str(fallback_model), fallback_transport_factory))
        self._semaphore = threading.BoundedSemaphore(max(1, int(max_parallel)))
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._secrets = tuple(s for s in secrets if s)

    @property
    def fallback_provider(self) -> str | None:
        return self._slots[1].provider if len(self._slots) > 1 else None

    def __repr__(self) -> str:  # never include secrets
        fallback = f", fallback={self.fallback_provider!r}" if self.fallback_provider else ""
        return (f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r}, "
                f"mode={self.mode!r}{fallback})")

    # ------------------------------------------------------------------ public API
    def complete_json(self, *, system: str, user: str, schema: type[T], purpose: str) -> T:
        """Return the model's answer parsed and validated as ``schema``.

        Raises :class:`ConfigError` for auth/configuration problems, :class:`LLMError` when
        every provider failed (or on a replay cache miss), and :class:`LLMResponseInvalid` when
        no provider produced schema-valid JSON.
        """
        json_schema = schema.model_json_schema()
        key = compute_cache_key(
            provider=self.provider, model=self.model, temperature=self.temperature,
            system=system, user=user, json_schema=json_schema,
        )

        if self.mode in ("record", "replay"):
            cached = self._read_cache(key)
            if cached is not None:
                try:
                    result = schema.model_validate(cached)
                except ValidationError as exc:
                    if self.mode == "replay":
                        raise LLMResponseInvalid(
                            f"Cached response {key[:12]} for purpose={purpose!r} no longer "
                            f"matches schema {schema.__name__}: {_short(exc)}"
                        ) from None
                    logger.warning("Ignoring stale cache entry %s (purpose=%s)", key[:12], purpose)
                else:
                    logger.info("LLM cache hit purpose=%s key=%s", purpose, key[:12])
                    return result
            if self.mode == "replay":
                raise LLMError(
                    f"Replay cache miss for purpose={purpose!r} (key {key[:12]}); "
                    "record this run first or switch LLM_MODE"
                )

        result, raw, served_by = self._generate(system=system, user=user, schema=schema,
                                                json_schema=json_schema, purpose=purpose)
        if self.mode == "record":
            self._write_cache(key, purpose=purpose, system=system, user=user,
                              json_schema=json_schema, response=raw, served_by=served_by)
        return result

    # ------------------------------------------------------------------ provider chain
    def _generate(self, *, system: str, user: str, schema: type[T],
                  json_schema: dict[str, Any], purpose: str) -> tuple[T, Any, _ProviderSlot]:
        """Primary first; on a recoverable exhaustion, the fallback (sequentially)."""
        failures: list[_ProviderExhausted] = []
        for index, slot in enumerate(self._slots):
            if index == 0:
                logger.info("Primary LLM provider: %s (model %s) purpose=%s", slot.label,
                            slot.model, purpose)
            else:
                logger.warning("Switching to fallback provider: %s (model %s) purpose=%s",
                               slot.label, slot.model, purpose)
            try:
                result, data = self._call_with_retries(slot, system=system, user=user,
                                                       schema=schema, json_schema=json_schema,
                                                       purpose=purpose)
            except _ProviderExhausted as exc:
                failures.append(exc)
                logger.warning("%s request failed: %s purpose=%s attempts=%d", slot.label,
                               exc.category, purpose, exc.attempts)
                continue
            if index > 0:
                logger.info("%s fallback request successful purpose=%s", slot.label, purpose)
            return result, data, slot
        raise self._all_failed(failures, purpose)

    def _all_failed(self, failures: list[_ProviderExhausted], purpose: str) -> LLMError:
        all_invalid = all(f.category == INVALID_OUTPUT for f in failures)
        error_type = LLMResponseInvalid if all_invalid else LLMError
        if len(failures) == 1:
            only = failures[0]
            verb = "returned invalid output" if all_invalid else "call failed"
            message = (f"LLM {verb} for purpose={purpose!r} after {only.attempts} attempt(s) "
                       f"({provider_display_name(only.provider)}: {only.category}): "
                       f"{only.detail[:500]}")
        else:
            parts = "; ".join(
                f"{provider_display_name(f.provider)}: {f.category} after {f.attempts} "
                f"attempt(s) ({f.detail[:300]})" for f in failures)
            message = f"All LLM providers failed for purpose={purpose!r}: {parts}"
        logger.error("LLM request failed on every provider purpose=%s: %s", purpose,
                     ", ".join(f"{f.provider}={f.category}" for f in failures))
        return error_type(self._redact(message))

    def _call_with_retries(
        self, slot: _ProviderSlot, *, system: str, user: str, schema: type[T],
        json_schema: dict[str, Any], purpose: str,
    ) -> tuple[T, Any]:
        """Bounded attempts on one provider; raises ``_ProviderExhausted`` when recoverable."""
        attempts = self.max_retries + 1
        prompt = user
        category = "unknown"
        problem = ""
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            try:
                with self._semaphore:
                    text = self._send(slot, purpose=purpose, system=system, user=prompt,
                                      json_schema=json_schema)
            except (LLMError, ConfigError):  # fatal: auth/config problems are not retried
                raise
            # SDK/HTTP exceptions share no base class: classify (status, timeout, network).
            except Exception as exc:  # noqa: BLE001
                category = classify_error(exc)
                problem = self._redact(f"{type(exc).__name__}: {exc}")
                if category in FALLBACK_ONLY_CATEGORIES:
                    logger.warning("%s request failed: %s purpose=%s (not retried on this "
                                   "provider)", slot.label, category, purpose)
                    raise _ProviderExhausted(slot.provider, category, problem, attempt) from None
                if category not in TRANSIENT_CATEGORIES:
                    raise self._permanent_error(slot, category, exc, problem, purpose) from None
                logger.warning("%s request failed: %s purpose=%s attempt=%d/%d", slot.label,
                               category, purpose, attempt, attempts)
            else:
                try:
                    data = _parse_json_text(text)
                    result = schema.model_validate(data)
                except (ValueError, ValidationError) as exc:
                    category = INVALID_OUTPUT
                    problem = self._redact(_short(exc))
                    logger.warning("%s returned invalid output purpose=%s attempt=%d/%d: %s",
                                   slot.label, purpose, attempt, attempts, problem[:300])
                    prompt = _with_feedback(user, problem)
                else:
                    logger.info("%s request successful purpose=%s attempt=%d latency=%.2fs",
                                slot.label, purpose, attempt, time.monotonic() - started)
                    return result, data
            if attempt < attempts:
                self._sleep(self._backoff(attempt))
        raise _ProviderExhausted(slot.provider, category, problem, attempts)

    def _permanent_error(self, slot: _ProviderSlot, category: str, exc: BaseException,
                         problem: str, purpose: str) -> Exception:
        status = http_status(exc)
        logger.error("%s request failed: %s (HTTP %s, not retried, no fallback) purpose=%s",
                     slot.label, category, status, purpose)
        message = (f"LLM provider {slot.provider!r} rejected the request for purpose={purpose!r} "
                   f"(HTTP {status}, not retried): {problem[:500]}")
        if category in _CONFIG_CATEGORIES:
            hint = ("check the API key" if category == "auth" else "check the model name")
            return ConfigError(f"{message} - {hint} for the {slot.role} LLM provider")
        return LLMError(message)

    def _send(self, slot: _ProviderSlot, *, purpose: str, system: str, user: str,
              json_schema: dict[str, Any]) -> str:
        transport = self._get_transport(slot)
        return transport(system=system, user=user, json_schema=json_schema,
                         temperature=self.temperature, timeout_sec=self.timeout_sec)

    def _get_transport(self, slot: _ProviderSlot) -> Transport:
        with slot.lock:
            if slot.transport is None:
                if slot.factory is None:
                    raise LLMError(f"No transport configured for LLM provider {slot.provider!r}")
                slot.transport = slot.factory()
            return slot.transport

    def _backoff(self, attempt: int) -> float:
        base = min(_BACKOFF_CAP_SEC, _BACKOFF_BASE_SEC * (2 ** (attempt - 1)))
        return base * self._rng.uniform(0.5, 1.5)

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

    # ------------------------------------------------------------------ cache
    def _cache_path(self, key: str) -> Path:
        assert self.cache_dir is not None
        return self.cache_dir / f"{key}.json"

    def _read_cache(self, key: str) -> Any | None:
        path = self._cache_path(key)
        if not path.is_file():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LLMError(f"Unreadable LLM cache entry {path.name}: {exc}") from None
        if not isinstance(entry, dict) or entry.get("key") != key or "response" not in entry:
            raise LLMError(f"Corrupt LLM cache entry {path.name}")
        return entry["response"]

    def _write_cache(self, key: str, *, purpose: str, system: str, user: str,
                     json_schema: dict[str, Any], response: Any,
                     served_by: _ProviderSlot) -> None:
        entry = {
            "cache_format": CACHE_FORMAT_VERSION,
            "key": key,
            "provider": self.provider,
            "model": self.model,
            "served_by": {"provider": served_by.provider, "model": served_by.model,
                          "role": served_by.role},
            "temperature": self.temperature,
            "purpose": purpose,
            "system": system,
            "user": user,
            "schema": json_schema,
            "response": response,
        }
        text = json.dumps(entry, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        text = self._redact(text)
        _atomic_write_lf(self._cache_path(key), text)
        logger.info("LLM response recorded purpose=%s key=%s served_by=%s", purpose, key[:12],
                    served_by.provider)


class FakeLLM(LLMClient):
    """Scripted LLM for unit tests. Runs the real validation/retry path, never the network.

    ``responses`` maps a ``purpose`` to the replies returned in order. Each reply may be a
    Pydantic model, a JSON-serialisable ``dict``/``list``, a raw ``str`` (useful for invalid
    JSON), or an exception instance to raise (non-``LLMError`` exceptions are classified like
    provider errors).
    """

    def __init__(self, responses: Mapping[str, Sequence[Any]] | None = None, *,
                 provider: str = "fake", model: str = "fake-model", mode: LLMMode = "live",
                 max_retries: int = 3, cache_dir: Path | None = None) -> None:
        super().__init__(provider=provider, model=model, mode=mode, temperature=0.0,
                         max_retries=max_retries, cache_dir=cache_dir,
                         sleep=lambda _seconds: None, rng=random.Random(0))
        self._script: dict[str, list[Any]] = {k: list(v) for k, v in (responses or {}).items()}
        self._script_lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def add_responses(self, purpose: str, *replies: Any) -> None:
        with self._script_lock:
            self._script.setdefault(purpose, []).extend(replies)

    def remaining(self, purpose: str) -> int:
        with self._script_lock:
            return len(self._script.get(purpose, []))

    def _send(self, slot: _ProviderSlot, *, purpose: str, system: str, user: str,
              json_schema: dict[str, Any]) -> str:
        with self._script_lock:
            self.calls.append({"purpose": purpose, "system": system, "user": user,
                               "schema": json_schema})
            queue = self._script.get(purpose)
            if not queue:
                raise LLMError(f"FakeLLM has no scripted response left for purpose={purpose!r}")
            reply = queue.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, BaseModel):
            return reply.model_dump_json()
        if isinstance(reply, str):
            return reply
        return json.dumps(reply)


# ---------------------------------------------------------------------- error classification
def http_status(exc: BaseException) -> int | None:
    """HTTP status carried by an SDK/HTTP exception (``.code`` on google-genai ``APIError`` and
    :class:`ProviderError`, ``.status_code`` or ``.response.status_code`` elsewhere)."""
    candidates = (getattr(exc, "code", None), getattr(exc, "status_code", None),
                  getattr(getattr(exc, "response", None), "status_code", None))
    for value in candidates:
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None


def category_for_status(status: int) -> str:
    if status == 429:
        return "rate_limit"
    if status == 408:
        return "timeout"
    if status >= 500:
        return "server_error"
    if status in (401, 403):
        return "auth"
    if status == 404:
        return "not_found"
    return "invalid_request"


def is_token_limit_error(exc: BaseException) -> bool:
    """HTTP 413 caused by the provider's token budget, not by a malformed request.

    Groq answers an over-budget request with ``413`` and ``{"error": {"code":
    "rate_limit_exceeded", "type": "tokens", "message": "Request too large ... tokens per minute
    (TPM) ..."}}``. A bare ``413 Payload Too Large`` without such signals stays
    ``invalid_request``.
    """
    if http_status(exc) != 413:
        return False
    fields = " ".join(str(getattr(exc, name, "") or "") for name in ("error_code", "error_type"))
    text = f"{fields} {exc}".lower()
    return any(marker in text for marker in _TOKEN_LIMIT_MARKERS)


def _error_text(exc: BaseException) -> str:
    fields = " ".join(str(getattr(exc, name, "") or "")
                      for name in ("error_code", "error_type", "status"))
    return f"{fields} {exc}".lower()


def classify_error(exc: BaseException) -> str:
    """Failure category for one provider attempt.

    * transient (retry same provider, then fallback): rate_limit | server_error | timeout |
      network | unknown
    * fallback only (no retry on the same provider): token_limit | quota_exhausted |
      context_limit
    * permanent (no retry, no fallback): auth | not_found | invalid_request

    Body signals are inspected so that e.g. OpenAI ``429 insufficient_quota`` (quota) is not a
    plain rate limit and a bare ``413 Payload Too Large`` stays ``invalid_request``.
    """
    status = http_status(exc)
    if status is not None:
        text = _error_text(exc)
        if is_token_limit_error(exc):
            return TOKEN_LIMIT
        if status == 429 and any(m in text for m in _QUOTA_MARKERS):
            return QUOTA_EXHAUSTED
        if status == 429 and any(m in text for m in _REQUEST_TOO_LARGE_MARKERS):
            return TOKEN_LIMIT  # a single request above the TPM budget never fits
        if status in (400, 413) and any(m in text for m in _CONTEXT_MARKERS):
            return CONTEXT_LIMIT
        return category_for_status(status)
    name = type(exc).__name__.lower()
    if isinstance(exc, TimeoutError) or "timeout" in name:
        return "timeout"
    if isinstance(exc, ConnectionError) or any(
            word in name for word in ("connect", "network", "transport", "protocol")):
        return "network"
    return "unknown"


def is_retryable_error(exc: BaseException) -> bool:
    """Transient (retry, then fallback) vs. permanent client/auth error (fail fast)."""
    return classify_error(exc) in TRANSIENT_CATEGORIES


# ---------------------------------------------------------------------- providers
def provider_display_name(provider: str) -> str:
    normalized = provider.strip().lower()
    if normalized in OPENAI_PROVIDERS:
        return "OpenAI"
    if normalized in GROQ_PROVIDERS:
        return "Groq"
    if normalized in GENAI_PROVIDERS:
        return "Gemini"
    return provider


def _require_supported_provider(provider: str, setting: str = "LLM_PROVIDER") -> str:
    normalized = provider.strip().lower()
    if normalized not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"Unsupported {setting} {provider!r}; supported: "
            f"{', '.join(sorted(SUPPORTED_PROVIDERS))}"
        )
    return normalized


def _import(module: str, package_hint: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError:
        raise ConfigError(f"{package_hint} is not installed; run pip install -e \".[dev]\"") \
            from None


class OpenAICompatibleProvider:
    """Chat Completions over plain ``httpx`` REST (OpenAI wire format; no vendor SDK, per D1).

    Subclasses set ``name``, ``label``, ``default_url`` and ``native_json_schema``: with native
    support the JSON schema is sent as ``response_format.json_schema`` (non-strict, because the
    Pydantic schemas are not written for strict mode); otherwise JSON-object mode is used and the
    schema is appended to the system message. The caller validates every reply with Pydantic.
    """

    name = "openai"
    label = "OpenAI"
    default_url = OPENAI_CHAT_COMPLETIONS_URL
    native_json_schema = True

    def __init__(self, model: str, api_key: str, *, http_client: Any | None = None,
                 url: str | None = None) -> None:
        if not model:
            raise ConfigError(f"{self.label} model is not set")
        if not api_key:
            raise ConfigError(f"{self.label} API key is not set")
        self._model = model
        self._api_key = api_key
        self._url = url or self.default_url
        self._send_temperature = True
        self._http = http_client if http_client is not None else _import(
            "httpx", "httpx").Client()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self._model!r})"

    def _payload(self, system: str, user: str, json_schema: dict[str, Any],
                 temperature: float) -> dict[str, Any]:
        if self.native_json_schema:
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": json_schema, "strict": False},
            }
            system_text = system
        else:
            schema_text = json.dumps(json_schema, sort_keys=True, separators=(",", ":"))
            response_format = {"type": "json_object"}
            system_text = (f"{system.rstrip()}\n\nReply with a single JSON object that conforms "
                           f"to this JSON Schema:\n{schema_text}")
        payload: dict[str, Any] = {
            "model": self._model,
            "response_format": response_format,
            "messages": [{"role": "system", "content": system_text},
                         {"role": "user", "content": user}],
        }
        if self._send_temperature:
            payload["temperature"] = temperature
        return payload

    def _post(self, payload: dict[str, Any], timeout_sec: float) -> Any:
        return self._http.post(
            self._url, json=payload, timeout=timeout_sec,
            headers={"Authorization": f"Bearer {self._api_key}",
                     "Content-Type": "application/json"},
        )

    def __call__(self, *, system: str, user: str, json_schema: dict[str, Any],
                 temperature: float, timeout_sec: float) -> str:
        payload = self._payload(system, user, json_schema, temperature)
        response = self._post(payload, timeout_sec)
        status = int(response.status_code)
        if status == 400 and self._send_temperature and _rejects_temperature(response):
            # Some models (e.g. reasoning models) only accept the default temperature.
            logger.warning("%s model %s rejects 'temperature'; retrying without it", self.label,
                           self._model)
            self._send_temperature = False
            payload.pop("temperature", None)
            response = self._post(payload, timeout_sec)
            status = int(response.status_code)
        if status >= 400:
            code, kind = _error_fields(response)
            raise ProviderError(self.name, f"HTTP {status}: {_error_message(response)}",
                                status=status, error_code=code, error_type=kind)
        try:
            choice = response.json()["choices"][0]
            content = choice["message"].get("content")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return ""  # malformed body -> treated as invalid output (retry, then fallback)
        if choice.get("finish_reason") == "length":
            logger.warning("%s reply hit the output token limit (finish_reason=length)",
                           self.label)
        return content if isinstance(content, str) else ""  # refusal/None -> invalid output


class OpenAIProvider(OpenAICompatibleProvider):
    """OpenAI Chat Completions with native JSON-schema structured output."""


class GroqProvider(OpenAICompatibleProvider):
    """Groq Chat Completions (OpenAI-compatible); JSON-object mode with the schema in-prompt."""

    name = "groq"
    label = "Groq"
    default_url = GROQ_CHAT_COMPLETIONS_URL
    native_json_schema = False


class GeminiProvider:
    """Google Gemini via the google-genai SDK with native JSON-schema output."""

    def __init__(self, model: str, api_key: str, *, client: Any | None = None) -> None:
        if not model:
            raise ConfigError("Gemini model is not set")
        if not api_key:
            raise ConfigError("Gemini API key is not set")
        self._model = model
        self._types = _import("google.genai.types", "google-genai")
        self._client = client if client is not None else _import(
            "google.genai", "google-genai").Client(api_key=api_key)

    def __repr__(self) -> str:
        return f"GeminiProvider(model={self._model!r})"

    def __call__(self, *, system: str, user: str, json_schema: dict[str, Any],
                 temperature: float, timeout_sec: float) -> str:
        types = self._types
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            response_mime_type="application/json",
            response_json_schema=json_schema,
            http_options=types.HttpOptions(timeout=max(1, int(timeout_sec * 1000))),  # ms
        )
        response = self._client.models.generate_content(model=self._model, contents=user,
                                                        config=config)
        text = getattr(response, "text", None)
        return text if isinstance(text, str) else ""  # empty/blocked -> invalid output


def _error_message(response: Any) -> str:
    """Short provider error message from a JSON error body (never echoes request headers)."""
    try:
        body = response.json()
        error = body.get("error", body) if isinstance(body, dict) else body
        message = error.get("message") if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError, TypeError):
        message = getattr(response, "text", "") or ""
    return " ".join(str(message).split())[:300]


def _error_fields(response: Any) -> tuple[str, str]:
    """``(error.code, error.type)`` from an OpenAI-style JSON error body, else empty strings."""
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError, TypeError):
        return "", ""
    if not isinstance(error, dict):
        return "", ""
    return str(error.get("code") or ""), str(error.get("type") or "")


def _rejects_temperature(response: Any) -> bool:
    """OpenAI ``400 unsupported_value`` for ``param: temperature``."""
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError, TypeError):
        return False
    return isinstance(error, dict) and error.get("param") == "temperature"


def _build_transport(provider: str, model: str, api_key: str) -> Transport:
    """Create the adapter for ``provider``. Imports SDK/HTTP libraries lazily."""
    kind = _require_supported_provider(provider)
    if kind in OPENAI_PROVIDERS:
        return OpenAIProvider(model, api_key)
    if kind in GROQ_PROVIDERS:
        return GroqProvider(model, api_key)
    return GeminiProvider(model, api_key)


# ---------------------------------------------------------------------- factory
def get_llm_client(mode: LLMMode | None = None) -> LLMClient:
    """Build the process LLM client from ``config.get_settings()``.

    ``mode`` overrides ``LLM_MODE``. ``replay`` needs no API key and accepts any provider name
    (it is only part of the cache key). ``live``/``record`` validate eagerly: supported primary
    provider, non-empty ``LLM_MODEL`` and ``LLM_API_KEY``, and - when
    ``LLM_FALLBACK_ENABLED`` - a supported fallback provider, model and key
    (``ConfigError`` otherwise).
    """
    settings = get_settings()
    resolved_mode = mode or settings.llm_mode
    if resolved_mode not in _VALID_MODES:
        raise ConfigError(f"Invalid LLM mode {resolved_mode!r}; expected one of {_VALID_MODES}")
    provider = str(settings.llm_provider)
    model = str(settings.llm_model)
    api_key = _secret_text(getattr(settings, "llm_api_key", None))

    fallback_enabled = _as_bool(getattr(settings, "llm_fallback_enabled", False))
    fb_provider = str(getattr(settings, "llm_fallback_provider", "") or "")
    fb_model = str(getattr(settings, "llm_fallback_model", "") or "")
    fb_key = _secret_text(getattr(settings, "llm_fallback_api_key", None))

    if resolved_mode != "replay":
        _require_supported_provider(provider)
        if not model.strip():
            raise ConfigError("LLM_MODEL is not set")
        if not api_key:
            raise ConfigError(f"LLM_API_KEY is not set (required for LLM_MODE={resolved_mode}; "
                              "use LLM_MODE=replay to run without a key)")
        if fallback_enabled:
            _require_supported_provider(fb_provider, "LLM_FALLBACK_PROVIDER")
            if not fb_model.strip():
                raise ConfigError("LLM_FALLBACK_MODEL is not set (LLM_FALLBACK_ENABLED=true)")
            if not fb_key:
                raise ConfigError("LLM_FALLBACK_API_KEY is not set (LLM_FALLBACK_ENABLED=true)")

    use_fallback = resolved_mode != "replay" and fallback_enabled
    client = LLMClient(
        provider=provider,
        model=model,
        mode=resolved_mode,
        temperature=float(settings.llm_temperature),
        timeout_sec=float(settings.llm_timeout_sec),
        max_retries=int(settings.llm_max_retries),
        max_parallel=int(settings.llm_max_parallel),
        cache_dir=Path(settings.llm_cache_dir),
        transport_factory=lambda: _build_transport(provider, model, api_key),
        fallback_provider=fb_provider if use_fallback else None,
        fallback_model=fb_model if use_fallback else None,
        fallback_transport_factory=(lambda: _build_transport(fb_provider, fb_model, fb_key))
        if use_fallback else None,
        secrets=tuple(k for k in (api_key, fb_key) if k),
    )
    if resolved_mode != "replay":
        logger.info("LLM client ready: primary=%s/%s fallback=%s", provider_display_name(provider),
                    model, f"{provider_display_name(fb_provider)}/{fb_model}" if use_fallback
                    else "disabled")
    return client


# ---------------------------------------------------------------------- prompt helpers
def load_prompt(name: str) -> tuple[str, str]:
    """Load ``prompts/<name>.md`` and split it into ``(system, user_template)``.

    The file must contain a ``=== SYSTEM ===`` section followed by a ``=== USER ===`` section.
    """
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise ConfigError(f"Invalid prompt name {name!r}")
    path = PROMPTS_DIR / f"{name}.md"
    try:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError as exc:
        raise ConfigError(f"Prompt template {path.name} not found: {exc}") from None
    parts = _PROMPT_SECTION_RE.split(text)
    # parts: [preamble, "SYSTEM", body, "USER", body]
    if len(parts) != 5 or parts[1] != "SYSTEM" or parts[3] != "USER":
        raise ConfigError(f"Prompt {path.name} must contain '=== SYSTEM ===' then '=== USER ==='")
    return parts[2].strip() + "\n", parts[4].strip() + "\n"


def render_template(template: str, values: Mapping[str, str]) -> str:
    """Single-pass ``{{name}}`` substitution; inserted values are never re-scanned.

    Raises :class:`ConfigError` if a placeholder has no value or a value is unused.
    """
    used: set[str] = set()

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise ConfigError(f"Prompt placeholder {{{{{name}}}}} has no value")
        used.add(name)
        return str(values[name])

    rendered = _PLACEHOLDER_RE.sub(_sub, template)
    unused = set(values) - used
    if unused:
        raise ConfigError(f"Unused prompt values: {sorted(unused)}")
    return rendered


def data_block(tag: str, content: str) -> str:
    """Wrap untrusted repository text in a delimited block the model must treat as data."""
    if not re.fullmatch(r"[a-z_]+", tag):
        raise ConfigError(f"Invalid data block tag {tag!r}")
    safe = content.replace(f"</{tag}>", f"<\\/{tag}>")
    return f"<{tag}>\n{safe.rstrip()}\n</{tag}>"


# ---------------------------------------------------------------------- utilities
def _parse_json_text(text: str) -> Any:
    """Parse the model's reply; tolerates a single surrounding ```json fence."""
    stripped = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", stripped, flags=re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()
    if not stripped:
        raise ValueError("empty response")
    return json.loads(stripped)


def _with_feedback(user: str, problem: str) -> str:
    return (
        f"{user.rstrip()}\n\n"
        "IMPORTANT: your previous reply was rejected because it was not valid JSON matching "
        "the required schema. Problem:\n"
        f"{problem[:_MAX_FEEDBACK_CHARS]}\n"
        "Reply again with ONLY a JSON object that matches the schema exactly.\n"
    )


def _short(exc: Exception) -> str:
    return " ".join(str(exc).split())


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _secret_text(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value)


def _atomic_write_lf(path: Path, text: str) -> None:
    """Write UTF-8 (no BOM), LF-only text atomically (temp file + ``os.replace``)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
