"""Thin LLM wrapper: structured JSON output, retries, and a record/replay cache.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ADR-08.

Every LLM call in the factory goes through :meth:`LLMClient.complete_json`, which

1. derives a deterministic cache key from provider + model + temperature + prompts + schema,
2. serves the call from ``LLM_CACHE_DIR`` in ``replay`` mode (no API key, no network),
3. otherwise calls the provider transport, retrying with jittered exponential backoff on
   transport errors **and** on invalid JSON / schema-validation failures (the validation
   error is fed back to the model on the retry),
4. validates the response with the caller's Pydantic schema and, in ``record`` mode,
   persists the request/response pair (never headers or keys) for later replay.

Provider SDK selection is Decision D1 (Abhishek). Until it is announced no SDK is wired in:
``live``/``record`` calls that actually need the provider raise :class:`LLMError` explaining
that, while ``replay`` mode and :class:`FakeLLM` work fully.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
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


class Transport(Protocol):
    """Provider adapter: sends one request and returns the raw text of the model's reply.

    Raise :class:`LLMError` for non-retryable failures (e.g. authentication); any other
    exception is treated as transient (rate limit, 5xx, timeout) and retried.
    """

    def __call__(
        self, *, system: str, user: str, json_schema: dict[str, Any], temperature: float,
        timeout_sec: float,
    ) -> str: ...


def compute_cache_key(
    *, provider: str, model: str, temperature: float, system: str, user: str,
    json_schema: Mapping[str, Any],
) -> str:
    """Deterministic SHA-256 key over everything that influences the model's answer."""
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
    """Structured-output LLM client. Construct via :func:`get_llm_client`."""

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
        self.provider = provider
        self.model = model
        self.mode: LLMMode = mode
        self.temperature = float(temperature)
        self.timeout_sec = float(timeout_sec)
        self.max_retries = int(max_retries)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._transport_factory = transport_factory
        self._transport: Transport | None = None
        self._transport_lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(max(1, int(max_parallel)))
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._secrets = tuple(s for s in secrets if s)

    def __repr__(self) -> str:  # never include secrets
        return (f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r}, "
                f"mode={self.mode!r})")

    # ------------------------------------------------------------------ public API
    def complete_json(self, *, system: str, user: str, schema: type[T], purpose: str) -> T:
        """Return the model's answer parsed and validated as ``schema``.

        Raises :class:`LLMError` on provider failure after retries or a replay cache miss,
        and :class:`LLMResponseInvalid` when no attempt produced schema-valid JSON.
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

        result, raw = self._call_with_retries(
            system=system, user=user, schema=schema, json_schema=json_schema, purpose=purpose
        )
        if self.mode == "record":
            self._write_cache(key, purpose=purpose, system=system, user=user,
                              json_schema=json_schema, response=raw)
        return result

    # ------------------------------------------------------------------ internals
    def _call_with_retries(
        self, *, system: str, user: str, schema: type[T], json_schema: dict[str, Any],
        purpose: str,
    ) -> tuple[T, Any]:
        attempts = self.max_retries + 1
        prompt = user
        last_problem = ""
        last_invalid = False
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            try:
                with self._semaphore:
                    text = self._send(purpose=purpose, system=system, user=prompt,
                                      json_schema=json_schema)
            except (LLMError, ConfigError):  # fatal: auth/config problems are not retried
                raise
            # Provider SDK is not chosen yet (D1), so its transient error types (429/5xx/timeout)
            # are unknown: any other exception from the transport is treated as retryable.
            except Exception as exc:  # noqa: BLE001
                last_problem = self._redact(f"{type(exc).__name__}: {exc}")
                last_invalid = False
                logger.warning("LLM transport error purpose=%s attempt=%d/%d: %s",
                               purpose, attempt, attempts, last_problem)
            else:
                try:
                    data = _parse_json_text(text)
                    result = schema.model_validate(data)
                except (ValueError, ValidationError) as exc:
                    last_problem = self._redact(_short(exc))
                    last_invalid = True
                    logger.warning("LLM invalid response purpose=%s attempt=%d/%d: %s",
                                   purpose, attempt, attempts, last_problem[:300])
                    prompt = _with_feedback(user, last_problem)
                else:
                    logger.info("LLM call ok purpose=%s attempt=%d duration=%.2fs",
                                purpose, attempt, time.monotonic() - started)
                    return result, data
            if attempt < attempts:
                self._sleep(self._backoff(attempt))

        if last_invalid:
            raise LLMResponseInvalid(
                f"LLM returned invalid output for purpose={purpose!r} after {attempts} "
                f"attempt(s): {last_problem[:500]}"
            )
        raise LLMError(
            f"LLM call failed for purpose={purpose!r} after {attempts} attempt(s): "
            f"{last_problem[:500]}"
        )

    def _send(self, *, purpose: str, system: str, user: str, json_schema: dict[str, Any]) -> str:
        transport = self._get_transport()
        return transport(system=system, user=user, json_schema=json_schema,
                         temperature=self.temperature, timeout_sec=self.timeout_sec)

    def _get_transport(self) -> Transport:
        with self._transport_lock:
            if self._transport is None:
                if self._transport_factory is None:
                    raise LLMError(f"No transport configured for LLM provider {self.provider!r}")
                self._transport = self._transport_factory()
            return self._transport

    def _backoff(self, attempt: int) -> float:
        base = min(_BACKOFF_CAP_SEC, _BACKOFF_BASE_SEC * (2 ** (attempt - 1)))
        return base * self._rng.uniform(0.5, 1.5)

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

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
                     json_schema: dict[str, Any], response: Any) -> None:
        entry = {
            "cache_format": CACHE_FORMAT_VERSION,
            "key": key,
            "provider": self.provider,
            "model": self.model,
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
        logger.info("LLM response recorded purpose=%s key=%s", purpose, key[:12])


class FakeLLM(LLMClient):
    """Scripted LLM for unit tests. Runs the real validation/retry path, never the network.

    ``responses`` maps a ``purpose`` to the replies returned in order. Each reply may be a
    Pydantic model, a JSON-serialisable ``dict``/``list``, a raw ``str`` (useful for invalid
    JSON), or an exception instance to raise (non-``LLMError`` exceptions are retried).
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

    def _send(self, *, purpose: str, system: str, user: str, json_schema: dict[str, Any]) -> str:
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


# ---------------------------------------------------------------------- factory
def _build_transport(provider: str, model: str, api_key: str) -> Transport:
    """Create the provider adapter selected by Decision D1.

    D1 has not been announced yet, so no SDK is wired in. Adding the chosen provider here is
    the only change needed once it is (plus its dependency in ``pyproject.toml``, Abhishek).
    """
    raise LLMError(
        f"LLM provider {provider!r} (model {model!r}) is not wired in yet: provider choice is "
        "pending Decision D1. Use LLM_MODE=replay with a recorded cache, or FakeLLM in tests."
    )


def get_llm_client(mode: LLMMode | None = None) -> LLMClient:
    """Build the process LLM client from ``config.get_settings()``.

    ``mode`` overrides ``LLM_MODE``. ``replay`` needs no API key; ``live``/``record`` fail
    with :class:`ConfigError` on the first provider call if ``LLM_API_KEY`` is missing.
    """
    settings = get_settings()
    resolved_mode = mode or settings.llm_mode
    if resolved_mode not in _VALID_MODES:
        raise ConfigError(f"Invalid LLM mode {resolved_mode!r}; expected one of {_VALID_MODES}")
    provider = str(settings.llm_provider)
    model = str(settings.llm_model)
    api_key = _secret_text(getattr(settings, "llm_api_key", None))

    def transport_factory() -> Transport:
        if not api_key:
            raise ConfigError(f"LLM_API_KEY is not set (required for LLM_MODE={resolved_mode})")
        return _build_transport(provider, model, api_key)

    return LLMClient(
        provider=provider,
        model=model,
        mode=resolved_mode,
        temperature=float(settings.llm_temperature),
        timeout_sec=float(settings.llm_timeout_sec),
        max_retries=int(settings.llm_max_retries),
        max_parallel=int(settings.llm_max_parallel),
        cache_dir=Path(settings.llm_cache_dir),
        transport_factory=transport_factory,
        secrets=(api_key,) if api_key else (),
    )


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
