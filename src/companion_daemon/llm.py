import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import fcntl
import hashlib
import inspect
import json
import logging
import math
import os
import re
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import Protocol, TypeVar
from urllib.parse import urlsplit
import httpx
from companion_daemon.model_call_policy import ProviderCircuitState
from companion_daemon.provider_request_audit import request_usage_extensions
from companion_daemon.usage_metrics import (
    CNY_PER_USD,
    HERMES_4_405B_PRICE,
    HERMES_4_70B_PRICE,
    ModelPrice,
    estimate_provider_request_reserve_cny,
)
_T = TypeVar("_T")
logger = logging.getLogger(__name__)
_OPENROUTER_HERMES_PRICE_CEILINGS: Mapping[str, ModelPrice] = {
    HERMES_4_70B_PRICE.model: HERMES_4_70B_PRICE,
    HERMES_4_405B_PRICE.model: HERMES_4_405B_PRICE,
}
def _openrouter_max_price_provider(model: str) -> dict[str, object] | None:
    price = _OPENROUTER_HERMES_PRICE_CEILINGS.get(model)
    if price is None:
        return None
    return {
        "max_price": {
            "prompt": price.cache_miss_usd_per_million,
            "completion": price.output_usd_per_million,
            "request": 0,
            "image": 0,
        }
    }
_MODEL_CALL_PURPOSE: ContextVar[str] = ContextVar("model_call_purpose", default="unclassified")
_MODEL_CALL_META: ContextVar[dict[str, object]] = ContextVar("model_call_meta", default={})
_MODEL_CALL_STATE: ContextVar["ModelCallScopeState | None"] = ContextVar(
    "model_call_state", default=None
)
_MODEL_REQUEST_EMISSION_STATE: ContextVar["ModelRequestEmissionScopeState | None"] = ContextVar(
    "model_request_emission_state", default=None
)
_MODEL_PROVIDER_REQUEST_IDENTITY: ContextVar[
    "ModelProviderRequestIdentityState | None"
] = ContextVar("model_provider_request_identity", default=None)
_TEST_ONLY_REQUEST_IDENTITY_HEADER = "X-Girl-Agent-Request-Identity"
@contextmanager
def model_turn_scope(*, world_id: str = "", turn_id: str = "", cadence: str = "") -> Iterator[None]:
    token = _MODEL_CALL_META.set(
        {
            **_MODEL_CALL_META.get(),
            "world_id": world_id,
            "turn_id": turn_id,
            "cadence": cadence,
        }
    )
    try:
        yield
    finally:
        _MODEL_CALL_META.reset(token)
@contextmanager
def model_call_scope(
    purpose: str,
    *,
    action_id: str = "",
    attempt: int = 1,
    budget_reservation_id: str = "",
    actor: str = "",
    estimated_cny: float | None = None,
) -> Iterator["ModelCallScopeState"]:
    inherited_state = _MODEL_CALL_STATE.get()
    state = inherited_state or ModelCallScopeState()
    token = _MODEL_CALL_PURPOSE.set(purpose)
    state_token = None if inherited_state is not None else _MODEL_CALL_STATE.set(state)
    meta: dict[str, object] = {
        **_MODEL_CALL_META.get(),
        "action_id": action_id,
        "attempt": max(1, int(attempt)),
        "budget_reservation_id": budget_reservation_id,
        "actor": actor,
    }
    if estimated_cny is not None:
        meta["estimated_cny"] = estimated_cny
    meta_token = _MODEL_CALL_META.set(meta)
    try:
        yield state
    finally:
        _MODEL_CALL_META.reset(meta_token)
        if state_token is not None:
            _MODEL_CALL_STATE.reset(state_token)
        _MODEL_CALL_PURPOSE.reset(token)
@dataclass(frozen=True)
class ModelCallUsage:
    purpose: str
    model: str
    status: str
    latency_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    total_tokens: int = 0
    provider: str = ""
    error: str = ""
    world_id: str = ""
    turn_id: str = ""
    action_id: str = ""
    cadence: str = ""
    attempt: int = 1
    budget_reservation_id: str = ""
    thinking_enabled: bool = False
    reasoning_effort: str = ""
    billing_state: str = "unknown"
    uncached_input_tokens: int | None = None
    cache_creation_tokens: int | None = None
@dataclass
class ModelCallScopeState:
    request_emitted: bool = False
    usage_persisted: bool | None = None
@dataclass
class ModelRequestEmissionScopeState:
    provider_call_id: str
    entry_marker: Callable[[str], None] | None
    completion_marker: Callable[[str], None] | None
    first_token_marker: Callable[[str], None] | None = None
    emitted: bool = False
    _next_ordinal: int = 0
    _active_call_ids: set[str] = field(default_factory=set)
    _completed_call_ids: set[str] = field(default_factory=set)
    _first_token_call_ids: set[str] = field(default_factory=set)
    _lock: Lock = field(default_factory=Lock)
    def begin(self) -> "ModelRequestSpanToken":
        with self._lock:
            self._next_ordinal += 1
            ordinal = self._next_ordinal
            call_id = (
                self.provider_call_id
                if ordinal == 1
                else f"{self.provider_call_id}:provider-attempt:{ordinal}"
            )
            self._active_call_ids.add(call_id)
            self.emitted = True
        if self.entry_marker is not None:
            try:
                self.entry_marker(call_id)
            except Exception:
                logger.warning("model request emission marker failed", exc_info=True)
        return ModelRequestSpanToken(scope=self, provider_call_id=call_id)
    def complete(self, token: "ModelRequestSpanToken") -> None:
        with self._lock:
            call_id = token.provider_call_id
            if call_id not in self._active_call_ids:
                return
            self._active_call_ids.remove(call_id)
            if call_id in self._completed_call_ids:
                return
            self._completed_call_ids.add(call_id)
        if self.completion_marker is not None:
            try:
                self.completion_marker(call_id)
            except Exception:
                logger.warning("model request completion marker failed", exc_info=True)
    def first_token(self, token: "ModelRequestSpanToken") -> None:
        with self._lock:
            call_id = token.provider_call_id
            if call_id not in self._active_call_ids or call_id in self._first_token_call_ids:
                return
            self._first_token_call_ids.add(call_id)
        if self.first_token_marker is not None:
            try:
                self.first_token_marker(call_id)
            except Exception:
                logger.warning("model first-token marker failed", exc_info=True)
@dataclass(frozen=True)
class ModelRequestSpanToken:
    scope: ModelRequestEmissionScopeState
    provider_call_id: str
@dataclass(frozen=True)
class ModelProviderRequestIdentityState:
    request_hash: str
    identity_extras: Mapping[str, object]
def provider_invocation_request_hash(
    *,
    messages: list[dict[str, object]] | list[dict[str, str]],
    temperature: float,
    tools: list[dict[str, object]] | None = None,
    tool_choice: object | None = None,
    identity_extras: Mapping[str, object] | None = None,
) -> str:
    payload: dict[str, object] = {
        "messages": messages,
        "temperature": temperature,
    }
    if tools is not None:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
    if identity_extras is not None:
        overlap = set(payload).intersection(identity_extras)
        if overlap:
            raise ValueError(
                "provider request identity extras overlap canonical fields: "
                + ",".join(sorted(overlap))
            )
        payload.update(identity_extras)
    return _canonical_digest(payload)
@contextmanager
def model_provider_request_identity_scope(
    *,
    request_hash: str,
    identity_extras: Mapping[str, object] | None = None,
) -> Iterator[ModelProviderRequestIdentityState]:
    normalized = request_hash.strip().removeprefix("sha256:")
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise ValueError("provider request identity must be one lowercase SHA-256")
    state = ModelProviderRequestIdentityState(
        request_hash=normalized,
        identity_extras=dict(identity_extras or {}),
    )
    token = _MODEL_PROVIDER_REQUEST_IDENTITY.set(state)
    try:
        yield state
    finally:
        _MODEL_PROVIDER_REQUEST_IDENTITY.reset(token)
@contextmanager
def model_request_emission_scope(
    *,
    provider_call_id: str,
    entry_marker: Callable[[str], None] | None,
    completion_marker: Callable[[str], None] | None,
    first_token_marker: Callable[[str], None] | None = None,
) -> Iterator[ModelRequestEmissionScopeState]:
    inherited = _MODEL_REQUEST_EMISSION_STATE.get()
    if inherited is not None:
        yield inherited
        return
    if not provider_call_id:
        raise ValueError("model request emission scope requires a provider call id")
    if entry_marker is not None and not callable(entry_marker):
        raise TypeError("model request emission entry marker must be callable")
    if completion_marker is not None and not callable(completion_marker):
        raise TypeError("model request emission completion marker must be callable")
    state = ModelRequestEmissionScopeState(
        provider_call_id=provider_call_id,
        entry_marker=entry_marker,
        completion_marker=completion_marker,
        first_token_marker=first_token_marker,
    )
    token = _MODEL_REQUEST_EMISSION_STATE.set(state)
    try:
        yield state
    finally:
        _MODEL_REQUEST_EMISSION_STATE.reset(token)
def mark_model_request_emitted() -> ModelRequestSpanToken | None:
    state = _MODEL_CALL_STATE.get()
    if state is not None:
        state.request_emitted = True
    emission = _MODEL_REQUEST_EMISSION_STATE.get()
    if emission is None:
        return None
    return emission.begin()
def mark_model_request_completed(token: ModelRequestSpanToken | None) -> None:
    if token is None:
        return
    token.scope.complete(token)
def mark_model_request_first_token(token: ModelRequestSpanToken | None) -> None:
    if token is None:
        return
    token.scope.first_token(token)
class ModelCircuitOpenError(ConnectionError):
    """Raised immediately while a model provider circuit is open."""
class ModelCapacityBusyError(ModelCircuitOpenError):
    """Raised before transport when a single-worker provider cannot admit work."""
class ModelTurnBudgetExceeded(RuntimeError):
    """Raised before transport when one user-visible turn has spent its call ceiling.
    This is a hard cost boundary, not a character decision. Empty ``turn_id``
    is a test/unscoped call and is not counted. A named turn may make at most
    eight provider calls; two consecutive failures open a 30-second cooldown
    that matches the first durable expression-retry delay.
    """
MAX_PROVIDER_CALLS_PER_TURN = 8
TURN_FAILURE_COOLDOWN_AFTER = 2
TURN_FAILURE_COOLDOWN_SECONDS = 30.0
_TURN_BUDGET_RETENTION_SECONDS = 3_600.0
_TURN_BUDGET_MAX_KEYS = 256
_TURN_PROVIDER_BUDGET: dict[str, "_TurnProviderBudget"] = {}
_TURN_PROVIDER_BUDGET_LOCK = Lock()
@dataclass
class _TurnProviderBudget:
    calls: int = 0
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    updated_at: float = 0.0
def reset_turn_provider_call_budget() -> None:
    with _TURN_PROVIDER_BUDGET_LOCK:
        _TURN_PROVIDER_BUDGET.clear()
def _turn_provider_budget_key(world_id: str, turn_id: str) -> str | None:
    if not turn_id:
        return None
    test_id = os.getenv("PYTEST_CURRENT_TEST") or ""
    return f"{test_id}:{world_id}:{turn_id}"
def _prune_turn_provider_budgets(now: float) -> None:
    stale = [
        key
        for key, state in _TURN_PROVIDER_BUDGET.items()
        if now - state.updated_at >= _TURN_BUDGET_RETENTION_SECONDS
    ]
    for key in stale:
        _TURN_PROVIDER_BUDGET.pop(key, None)
    if len(_TURN_PROVIDER_BUDGET) <= _TURN_BUDGET_MAX_KEYS:
        return
    overflow = sorted(
        _TURN_PROVIDER_BUDGET.items(),
        key=lambda item: item[1].updated_at,
    )[: len(_TURN_PROVIDER_BUDGET) - _TURN_BUDGET_MAX_KEYS]
    for key, _state in overflow:
        _TURN_PROVIDER_BUDGET.pop(key, None)
def admit_turn_provider_call(*, world_id: str = "", turn_id: str = "") -> str | None:
    key = _turn_provider_budget_key(world_id, turn_id)
    if key is None:
        return None
    now = monotonic()
    with _TURN_PROVIDER_BUDGET_LOCK:
        _prune_turn_provider_budgets(now)
        state = _TURN_PROVIDER_BUDGET.setdefault(key, _TurnProviderBudget())
        if state.cooldown_until > now:
            remaining = max(0.0, state.cooldown_until - now)
            raise ModelTurnBudgetExceeded(
                f"turn {turn_id} is in a {TURN_FAILURE_COOLDOWN_SECONDS:g}s "
                f"failure cooldown ({remaining:.1f}s remaining)"
            )
        if state.calls >= MAX_PROVIDER_CALLS_PER_TURN:
            raise ModelTurnBudgetExceeded(
                f"turn {turn_id} already spent {MAX_PROVIDER_CALLS_PER_TURN} "
                "provider calls"
            )
        state.calls += 1
        state.updated_at = now
    return key
def record_turn_provider_call_outcome(key: str | None, *, succeeded: bool) -> None:
    if not key:
        return
    now = monotonic()
    with _TURN_PROVIDER_BUDGET_LOCK:
        state = _TURN_PROVIDER_BUDGET.get(key)
        if state is None:
            return
        if succeeded:
            state.consecutive_failures = 0
        else:
            state.consecutive_failures += 1
            if state.consecutive_failures >= TURN_FAILURE_COOLDOWN_AFTER:
                state.cooldown_until = now + TURN_FAILURE_COOLDOWN_SECONDS
        state.updated_at = now
@dataclass(frozen=True, slots=True)
class ProviderCapacityState:
    status: str
    admitted_calls: int
    rejected_active_calls: int
    rejected_cooldown_calls: int
    rejected_external_calls: int
    ambiguous_cancellations: int
    cooldown_remaining_seconds: float
    marker_path: str
    last_rejection_reason: str
class ProviderCapacityGate:
    def __init__(
        self,
        *,
        cooldown_seconds: float = 120.0,
        active_lease_seconds: float = 300.0,
        clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], float] = time,
        marker_path: Path | None = None,
    ) -> None:
        if cooldown_seconds < 0 or cooldown_seconds > 3_600:
            raise ValueError("capacity cooldown must be in [0, 3600] seconds")
        if active_lease_seconds <= 0 or active_lease_seconds > 3_600:
            raise ValueError("capacity active lease must be in (0, 3600] seconds")
        if active_lease_seconds < cooldown_seconds:
            raise ValueError("capacity active lease must cover the cooldown")
        self.cooldown_seconds = float(cooldown_seconds)
        self.active_lease_seconds = float(active_lease_seconds)
        self.clock = clock
        self.wall_clock = wall_clock
        self.marker_path = marker_path
        self._lock = Lock()
        self._active_token: str | None = None
        self._cooldown_until: float | None = None
        self._ordinal = 0
        self._admitted_calls = 0
        self._rejected_active_calls = 0
        self._rejected_cooldown_calls = 0
        self._rejected_external_calls = 0
        self._ambiguous_cancellations = 0
        self._last_rejection_reason = ""
    def acquire(self) -> str:
        with self._lock:
            now = self.clock()
            if self._active_token is not None:
                self._rejected_active_calls += 1
                self._last_rejection_reason = "in_flight"
                self._log_rejection("in_flight")
                raise ModelCapacityBusyError("model provider capacity has an in flight request")
            if self._cooldown_until is not None:
                if self._cooldown_until > now:
                    self._rejected_cooldown_calls += 1
                    self._last_rejection_reason = "cooldown"
                    self._log_rejection("cooldown")
                    raise ModelCapacityBusyError(
                        "model provider capacity is in post-cancellation cooldown"
                    )
                self._cooldown_until = None
            self._ordinal += 1
            token = f"daemon:{os.getpid()}:{self._ordinal}:{int(self.wall_clock() * 1000)}"
            marker_status = self._claim_marker(token)
            if marker_status is not None:
                self._rejected_external_calls += 1
                self._last_rejection_reason = marker_status
                self._log_rejection(marker_status)
                raise ModelCapacityBusyError(
                    f"model provider capacity is externally busy ({marker_status})"
                )
            self._active_token = token
            self._admitted_calls += 1
            return token
    def release(self, token: str) -> None:
        with self._lock:
            if token != self._active_token:
                return
            self._active_token = None
            self._cooldown_until = None
            self._clear_marker(expected_token=token)
    def abandon(self, token: str, *, reason: str) -> None:
        with self._lock:
            if token != self._active_token:
                return
            self._active_token = None
            self._cooldown_until = self.clock() + self.cooldown_seconds
            self._ambiguous_cancellations += 1
            self._write_marker(
                token=token,
                status="cooldown",
                deadline=self.wall_clock() + self.cooldown_seconds,
            )
            logger.warning(
                "local_provider_capacity_cooldown reason=%s cooldown_seconds=%g "
                "ambiguous_cancellations=%d",
                reason,
                self.cooldown_seconds,
                self._ambiguous_cancellations,
            )
    def snapshot(self) -> ProviderCapacityState:
        with self._lock:
            now = self.clock()
            remaining = 0.0
            marker_problem: str | None = None
            if self._active_token is not None:
                status = "active"
            elif self._cooldown_until is not None and self._cooldown_until > now:
                status = "cooldown"
                remaining = self._cooldown_until - now
            else:
                marker, marker_problem = self._read_marker()
                if marker_problem is not None:
                    status = "degraded"
                elif marker is not None and marker[0] > self.wall_clock():
                    status = "external_busy"
                    remaining = marker[0] - self.wall_clock()
                else:
                    status = "idle"
            return ProviderCapacityState(
                status=status,
                admitted_calls=self._admitted_calls,
                rejected_active_calls=self._rejected_active_calls,
                rejected_cooldown_calls=self._rejected_cooldown_calls,
                rejected_external_calls=self._rejected_external_calls,
                ambiguous_cancellations=self._ambiguous_cancellations,
                cooldown_remaining_seconds=max(0.0, remaining),
                marker_path=str(self.marker_path or ""),
                last_rejection_reason=marker_problem or self._last_rejection_reason,
            )
    def health_snapshot(self) -> dict[str, object]:
        state = self.snapshot()
        return {
            "status": state.status,
            "admitted_calls": state.admitted_calls,
            "rejected_active_calls": state.rejected_active_calls,
            "rejected_cooldown_calls": state.rejected_cooldown_calls,
            "rejected_external_calls": state.rejected_external_calls,
            "ambiguous_cancellations": state.ambiguous_cancellations,
            "cooldown_remaining_seconds": round(state.cooldown_remaining_seconds, 3),
            "marker_path": state.marker_path,
            "last_rejection_reason": state.last_rejection_reason or None,
        }
    def _claim_marker(self, token: str) -> str | None:
        if self.marker_path is None:
            return None
        try:
            with self._marker_transaction():
                for _attempt in range(2):
                    try:
                        self.marker_path.mkdir(mode=0o700, parents=False, exist_ok=False)
                    except FileExistsError:
                        marker = self._read_marker_unlocked()
                        if marker is None:
                            stale = self._unreadable_marker_is_stale_unlocked()
                            if stale is None:
                                return "marker_unavailable"
                            if not stale:
                                return "marker_unreadable"
                            if not self._clear_marker_unlocked(expected_token=None):
                                return "marker_unavailable"
                            continue
                        deadline, owner, status = marker
                        if deadline > self.wall_clock():
                            return status or "external_busy"
                        self._clear_marker_unlocked(expected_token=owner)
                        continue
                    except OSError as exc:
                        logger.warning(
                            "local_provider_capacity_marker_unavailable error=%s",
                            type(exc).__name__,
                        )
                        return "marker_unavailable"
                    if self._write_marker_unlocked(
                        token=token,
                        status="active",
                        deadline=self.wall_clock() + self.active_lease_seconds,
                    ):
                        return None
                    self._clear_marker_unlocked(expected_token=None)
                    return "marker_unavailable"
                return "external_busy"
        except OSError as exc:
            logger.warning(
                "local_provider_capacity_lock_unavailable error=%s",
                type(exc).__name__,
            )
            return "marker_unavailable"
    def _read_marker(
        self,
    ) -> tuple[tuple[float, str, str] | None, str | None]:
        if self.marker_path is None:
            return None, None
        try:
            with self._marker_transaction():
                try:
                    self.marker_path.stat()
                except FileNotFoundError:
                    return None, None
                except OSError:
                    return None, "marker_unavailable"
                marker = self._read_marker_unlocked()
                if marker is None:
                    return None, "marker_unreadable"
                return marker, None
        except OSError:
            return None, "marker_unavailable"
    def _read_marker_unlocked(self) -> tuple[float, str, str] | None:
        if self.marker_path is None or not self.marker_path.is_dir():
            return None
        try:
            lines = (self.marker_path / "state").read_text(encoding="utf-8").splitlines()
            if len(lines) < 3:
                return None
            deadline = float(lines[0])
            token = lines[1].strip()
            status = lines[2].strip()
            if not token or not status:
                return None
            return deadline, token, status
        except (OSError, ValueError):
            return None
    def _unreadable_marker_is_stale_unlocked(self) -> bool | None:
        assert self.marker_path is not None
        try:
            modified_at = self.marker_path.stat().st_mtime
        except OSError:
            return None
        return self.wall_clock() - modified_at > self.active_lease_seconds
    def _write_marker(self, *, token: str, status: str, deadline: float) -> bool:
        if self.marker_path is None:
            return True
        try:
            with self._marker_transaction():
                return self._write_marker_unlocked(
                    token=token,
                    status=status,
                    deadline=deadline,
                )
        except OSError as exc:
            logger.warning(
                "local_provider_capacity_marker_write_failed error=%s",
                type(exc).__name__,
            )
            return False
    def _write_marker_unlocked(self, *, token: str, status: str, deadline: float) -> bool:
        assert self.marker_path is not None
        try:
            state = self.marker_path / "state"
            temporary = self.marker_path / f".state.{os.getpid()}.{self._ordinal}"
            temporary.write_text(
                f"{deadline:.6f}\n{token}\n{status}\n",
                encoding="utf-8",
            )
            temporary.replace(state)
            return True
        except OSError as exc:
            logger.warning(
                "local_provider_capacity_marker_write_failed error=%s",
                type(exc).__name__,
            )
            return False
    def _clear_marker(self, *, expected_token: str | None) -> None:
        if self.marker_path is None:
            return
        try:
            with self._marker_transaction():
                self._clear_marker_unlocked(expected_token=expected_token)
        except OSError:
            return
    def _clear_marker_unlocked(self, *, expected_token: str | None) -> bool:
        assert self.marker_path is not None
        marker = self._read_marker_unlocked()
        if expected_token is not None and (marker is None or marker[1] != expected_token):
            return False
        try:
            (self.marker_path / "state").unlink(missing_ok=True)
            for temporary in self.marker_path.glob(".state.*"):
                temporary.unlink(missing_ok=True)
            self.marker_path.rmdir()
        except OSError:
            return False
        return True
    @contextmanager
    def _marker_transaction(self) -> Iterator[None]:
        if self.marker_path is None:
            yield
            return
        lock_path = self.marker_path.with_name(f"{self.marker_path.name}.lock")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(lock_path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
    def _log_rejection(self, reason: str) -> None:
        logger.info(
            "local_provider_capacity_rejected reason=%s active_rejections=%d "
            "cooldown_rejections=%d external_rejections=%d",
            reason,
            self._rejected_active_calls,
            self._rejected_cooldown_calls,
            self._rejected_external_calls,
        )
def text_endpoint_capacity_marker_path() -> Path:
    return Path(os.environ.get("TMPDIR") or "/tmp") / ("girl-agent-text-endpoint.capacity")
_PROVIDER_ERROR_BODY_LIMIT = 2_000
_USAGE_ERROR_LIMIT = 2_400
_SECRET_FRAGMENT_RE = re.compile(
    r"(?i)(bearer\s+)\S+|(sk-[A-Za-z0-9_-]{8,})"
)
def _redact_provider_secrets(text: str) -> str:
    return _SECRET_FRAGMENT_RE.sub(
        lambda match: f"{match.group(1)}[redacted]" if match.group(1) else "[redacted]",
        text,
    )
def _truncated_provider_error_body(
    body: object,
    *,
    limit: int = _PROVIDER_ERROR_BODY_LIMIT,
) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace")
    else:
        text = str(body)
    text = _redact_provider_secrets(text.replace("\x00", ""))
    if len(text) > limit:
        return text[:limit]
    return text
def _provider_error_location(response: httpx.Response) -> str:
    parsed = urlsplit(str(response.url))
    host = parsed.hostname or ""
    path = parsed.path or ""
    return f"{host}{path}"
def _raise_for_provider_status(
    response: httpx.Response,
    *,
    body: object | None = None,
) -> None:
    if response.is_success:
        return
    if body is None:
        try:
            body = response.content
        except Exception:
            try:
                body = response.text
            except Exception:
                body = ""
    excerpt = _truncated_provider_error_body(body)
    location = _provider_error_location(response)
    logger.warning(
        "provider http error status=%s location=%s body=%s",
        response.status_code,
        location,
        excerpt,
    )
    phrase = (response.reason_phrase or "").strip()
    status_label = (
        f"{response.status_code} {phrase}".rstrip()
        if phrase
        else str(response.status_code)
    )
    kind = "Client error" if response.status_code < 500 else "Server error"
    message = f"{kind} '{status_label}' for url '{location}'"
    if excerpt:
        message = f"{message} body={excerpt}"
    raise httpx.HTTPStatusError(
        message,
        request=response.request,
        response=response,
    )
async def _raise_for_provider_status_async(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        body = await response.aread()
    except Exception:
        body = b""
    _raise_for_provider_status(response, body=body)
def _is_dashscope_arrearage_error(exc: Exception) -> bool:
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 400:
        return False
    detail = f"{exc} {getattr(exc.response, 'text', '')}".casefold()
    return "arrearage" in detail or "overdue-payment" in detail
def _is_provider_outage(exc: Exception) -> bool:
    if isinstance(exc, ModelCircuitOpenError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return (
            status in {402, 408, 429}
            or status >= 500
            or _is_dashscope_arrearage_error(exc)
        )
    return isinstance(exc, (ConnectionError, httpx.TransportError))
def _payment_required_cooldown_seconds(exc: Exception) -> float | None:
    if isinstance(exc, httpx.HTTPStatusError) and (
        exc.response.status_code == 402 or _is_dashscope_arrearage_error(exc)
    ):
        return 3600.0
    return None
_CONTENT_FILTER_REJECTION_TOKENS = (
    "content exists risk",
    "content_filter",
    "content filter",
    "data_inspection_failed",
    "input_data_inspection",
    "output_data_inspection",
    "inappropriate content",
    "sensitive",
    "moderation",
)
def _text_has_content_filter_token(text: str) -> bool:
    normalized = text.casefold()
    return any(token in normalized for token in _CONTENT_FILTER_REJECTION_TOKENS)
def _is_deepseek_content_filter_rejection(
    exc: Exception,
    response_payload: Mapping[str, object] | None = None,
) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else 0
        if status in {400, 422}:
            parts = [str(exc)]
            if exc.response is not None:
                try:
                    parts.append(exc.response.text)
                except Exception:
                    pass
            if _text_has_content_filter_token(" ".join(parts)):
                return True
    if isinstance(exc, (ValueError, json.JSONDecodeError)) and isinstance(
        response_payload, Mapping
    ):
        error_obj = response_payload.get("error")
        if isinstance(error_obj, Mapping):
            error_text = " ".join(
                str(error_obj.get(key) or "") for key in ("code", "type", "message")
            )
            if _text_has_content_filter_token(error_text):
                return True
        elif isinstance(error_obj, str) and _text_has_content_filter_token(error_obj):
            return True
        choices = response_payload.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            finish_reason = str(choices[0].get("finish_reason") or "").casefold()
            if finish_reason in {"content_filter", "sensitive", "moderation", "data_inspection_failed"}:
                return True
    return False
def _is_failover_eligible_provider_failure(exc: Exception) -> bool:
    if isinstance(exc, ModelCircuitOpenError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in {402, 408, 429} or status >= 500
    return isinstance(exc, (ConnectionError, TimeoutError, httpx.TransportError))
def _provider_completion_may_still_be_running(exc: Exception) -> bool:
    return isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.ReadError,
            httpx.WriteError,
            httpx.RemoteProtocolError,
        ),
    )
class ProviderCircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 2,
        cooldown_seconds: float = 30.0,
        max_cooldown_seconds: float = 3600.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.max_cooldown_seconds = max(self.cooldown_seconds, float(max_cooldown_seconds))
        self.clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False
        self._active_cooldown_seconds = self.cooldown_seconds
        self._consecutive_opens = 0
    def _effective_cooldown_seconds(self) -> float:
        return min(
            max(self.cooldown_seconds, self._active_cooldown_seconds),
            self.max_cooldown_seconds,
        )
    def before_call(self) -> None:
        if self._opened_at is None:
            return
        if self.clock() - self._opened_at < self._effective_cooldown_seconds():
            raise ModelCircuitOpenError("model provider circuit is open")
        if self._probe_in_flight:
            raise ModelCircuitOpenError("model provider recovery probe is in flight")
        self._probe_in_flight = True
    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._probe_in_flight = False
        self._active_cooldown_seconds = self.cooldown_seconds
        self._consecutive_opens = 0
    def record_failure(self, *, cooldown_seconds: float | None = None) -> None:
        failed_probe = self._probe_in_flight
        self._failures += 1
        self._probe_in_flight = False
        if cooldown_seconds is not None:
            self._active_cooldown_seconds = max(
                self._active_cooldown_seconds,
                max(0.0, float(cooldown_seconds)),
            )
        if self._failures >= self.failure_threshold:
            if self._opened_at is None or failed_probe:
                self._consecutive_opens += 1
                backoff = self.cooldown_seconds * (
                    2 ** min(self._consecutive_opens - 1, 10)
                )
                self._active_cooldown_seconds = max(
                    self._active_cooldown_seconds,
                    min(backoff, self.max_cooldown_seconds),
                )
            self._opened_at = self.clock()
    def release_probe(self) -> None:
        self._probe_in_flight = False
    def snapshot(self) -> ProviderCircuitState:
        if self._opened_at is None:
            return ProviderCircuitState.closed()
        if self.clock() - self._opened_at < self._effective_cooldown_seconds():
            return ProviderCircuitState.open()
        return ProviderCircuitState.half_open()
_SHARED_DEEPSEEK_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_DEEPSEEK_CIRCUIT_LOCK = Lock()
_SHARED_QWEN_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_QWEN_CIRCUIT_LOCK = Lock()
_SHARED_OPENROUTER_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_OPENROUTER_CIRCUIT_LOCK = Lock()
_SHARED_TOKENHUB_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_TOKENHUB_CIRCUIT_LOCK = Lock()
_SHARED_MINIMAX_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_MINIMAX_CIRCUIT_LOCK = Lock()
_SHARED_GEMINI_CIRCUIT: ProviderCircuitBreaker | None = None
_SHARED_GEMINI_CIRCUIT_LOCK = Lock()
def shared_deepseek_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_DEEPSEEK_CIRCUIT
    with _SHARED_DEEPSEEK_CIRCUIT_LOCK:
        if _SHARED_DEEPSEEK_CIRCUIT is None:
            _SHARED_DEEPSEEK_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_DEEPSEEK_CIRCUIT
def shared_qwen_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_QWEN_CIRCUIT
    with _SHARED_QWEN_CIRCUIT_LOCK:
        if _SHARED_QWEN_CIRCUIT is None:
            _SHARED_QWEN_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_QWEN_CIRCUIT
def shared_openrouter_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_OPENROUTER_CIRCUIT
    with _SHARED_OPENROUTER_CIRCUIT_LOCK:
        if _SHARED_OPENROUTER_CIRCUIT is None:
            _SHARED_OPENROUTER_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_OPENROUTER_CIRCUIT
def shared_tokenhub_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_TOKENHUB_CIRCUIT
    with _SHARED_TOKENHUB_CIRCUIT_LOCK:
        if _SHARED_TOKENHUB_CIRCUIT is None:
            _SHARED_TOKENHUB_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_TOKENHUB_CIRCUIT
def shared_minimax_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_MINIMAX_CIRCUIT
    with _SHARED_MINIMAX_CIRCUIT_LOCK:
        if _SHARED_MINIMAX_CIRCUIT is None:
            _SHARED_MINIMAX_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_MINIMAX_CIRCUIT
def shared_gemini_circuit_breaker() -> ProviderCircuitBreaker:
    global _SHARED_GEMINI_CIRCUIT
    with _SHARED_GEMINI_CIRCUIT_LOCK:
        if _SHARED_GEMINI_CIRCUIT is None:
            _SHARED_GEMINI_CIRCUIT = ProviderCircuitBreaker()
        return _SHARED_GEMINI_CIRCUIT
async def complete_with_timeout(
    awaitable: Awaitable[_T],
    *,
    timeout_seconds: float,
    cancellation_grace_seconds: float = 0.1,
) -> _T:
    task = asyncio.ensure_future(awaitable)
    try:
        done, _pending = await asyncio.wait((task,), timeout=max(0.0, float(timeout_seconds)))
    except asyncio.CancelledError as exc:
        await _cancel_with_grace(
            task,
            reason="provider_timeout" if exc.args == ("provider_timeout",) else "caller_cancelled",
            grace_seconds=cancellation_grace_seconds,
        )
        raise
    if task in done:
        return task.result()
    await _cancel_with_grace(
        task,
        reason="provider_timeout",
        grace_seconds=cancellation_grace_seconds,
    )
    raise TimeoutError(f"model call exceeded {timeout_seconds:g}s")
async def _cancel_with_grace(
    task: asyncio.Future[object], *, reason: str, grace_seconds: float
) -> None:
    task.cancel(reason)
    done, _pending = await asyncio.wait((task,), timeout=max(0.0, float(grace_seconds)))
    if task in done:
        _consume_task_result(task)
    else:
        task.add_done_callback(_consume_task_result)
def _consume_task_result(task: asyncio.Future[object]) -> None:
    try:
        task.result()
    except BaseException:
        pass
class ChatModel(Protocol):
    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
        """Return assistant text for chat messages."""
class ProviderResultFormatError(ValueError):
    def __init__(self, *, raw_result: str, detail: str):
        self.raw_result = raw_result
        self.detail = detail
        super().__init__(detail)
def exact_json_object_text(text: object) -> str:
    return _normalize_json_object_carrier_text(text, allow_wrapper_recovery=False)
def recovered_json_object_text(text: object) -> str:
    return _normalize_json_object_carrier_text(text, allow_wrapper_recovery=True)
def _normalize_json_object_carrier_text(
    text: object,
    *,
    allow_wrapper_recovery: bool,
) -> str:
    if not isinstance(text, str):
        raise ValueError("JSON text carrier requires text")
    def members(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("JSON text carrier contains duplicate keys")
            result[key] = value
        return result
    def constant(value):
        raise ValueError("JSON text carrier contains nonfinite values")
    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("JSON text carrier contains a nonfinite number")
        return number
    try:
        try:
            value = json.loads(text, object_pairs_hook=members, parse_constant=constant,
                               parse_float=finite_float)
        except json.JSONDecodeError:
            if allow_wrapper_recovery:
                from companion_daemon.world_v2.json_wire_repair import (
                    loads_one_json_object,
                )
                value = loads_one_json_object(
                    text,
                    object_pairs_hook=members,
                    parse_constant=constant,
                )
                text = json.dumps(
                    value,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
            else:
                from companion_daemon.world_v2.json_wire_repair import (
                    close_unclosed_json_containers,
                    escape_unescaped_quotes_in_json_strings,
                )
                repaired = escape_unescaped_quotes_in_json_strings(text)
                closed = close_unclosed_json_containers(repaired)
                if closed == text and repaired == text:
                    raise
                try:
                    value = json.loads(closed, object_pairs_hook=members, parse_constant=constant,
                                       parse_float=finite_float)
                    text = closed
                except json.JSONDecodeError:
                    if repaired == text:
                        raise
                    value = json.loads(repaired, object_pairs_hook=members, parse_constant=constant,
                                       parse_float=finite_float)
                    text = repaired
        if not isinstance(value, dict):
            raise ValueError("JSON text carrier requires one complete object")
    except (ValueError, RecursionError) as exc:
        raise ProviderResultFormatError(raw_result=text,
            detail=f"invalid JSON object response carrier: {exc}") from exc
    return text
class DeepSeekChatModel:
    provider = "deepseek"
    mirrors_debug_spend = True
    reports_exact_request_emission = True
    supports_required_tool_choice = True
    supports_strict_tool_choice = True
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        thinking_enabled: bool = True,
        reasoning_effort: str = "high",
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
        max_completion_tokens: int = 900,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.thinking_enabled = thinking_enabled
        self.reasoning_effort = reasoning_effort
        self.transport = transport
        self.usage_observer = usage_observer
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_deepseek_circuit_breaker()
        self.circuit_breaker = circuit_breaker
        self.capacity_gate = capacity_gate
        self.max_completion_tokens = max_completion_tokens
        self.client = client or httpx.AsyncClient(
            timeout=45,
            trust_env=False,
            transport=transport,
        )
    @property
    def single_tool_selection_mode(self) -> str:
        return "auto" if self.thinking_enabled else "forced"
    def _admit_world_v2_model_call(
        self,
        *,
        purpose: str,
        call_meta: Mapping[str, object],
        request_payload: Mapping[str, object],
    ) -> str:
        admit_turn_provider_call(
            world_id=str(call_meta.get("world_id") or ""),
            turn_id=str(call_meta.get("turn_id") or ""),
        )
        usage_store = getattr(self.usage_observer, "__self__", None)
        admit = getattr(usage_store, "admit_provider_call", None)
        if not callable(admit):
            return str(call_meta.get("budget_reservation_id") or "")
        estimated = call_meta.get("estimated_cny")
        required_cny = estimate_provider_request_reserve_cny(
            request_payload=request_payload,
            cny_per_usd=float(getattr(usage_store, "_usd_to_cny", CNY_PER_USD)),
            fallback_model=self.model,
        )
        estimated_cny = (
            max(required_cny, float(estimated))
            if isinstance(estimated, (int, float))
            else required_cny
        )
        return str(
            admit(
                purpose=purpose,
                actor=str(call_meta.get("actor") or ""),
                provider=self.provider,
                model=self.model,
                prompt_characters=len(json.dumps(request_payload, ensure_ascii=False)),
                estimated_cny=estimated_cny,
                world_id=str(call_meta.get("world_id") or ""),
                turn_id=str(call_meta.get("turn_id") or ""),
                reservation_id=str(call_meta.get("budget_reservation_id") or ""),
            )
        )
    def _completion_base_url(self, tools: list[dict[str, object]] | None) -> str:
        strict_tools = bool(
            tools
            and any(
                isinstance(tool, dict)
                and isinstance(tool.get("function"), dict)
                and tool["function"].get("strict") is True
                for tool in tools
            )
        )
        if not strict_tools or not self.supports_strict_tool_choice:
            return self.base_url
        if self.base_url.rstrip("/").endswith("/beta"):
            return self.base_url
        return self.base_url.rstrip("/") + "/beta"
    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_completion_tokens,
        }
        if self.thinking_enabled:
            payload["thinking"] = {"type": "enabled"}
            payload["reasoning_effort"] = self.reasoning_effort
        else:
            payload["thinking"] = {"type": "disabled"}
            payload["temperature"] = temperature
            if temperature > 1.05:
                payload["top_p"] = 0.78
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        return payload
    def _completion_url(self, tools):
        return f"{self._completion_base_url(tools)}/chat/completions"
    def _completion_headers(self):
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
    def _stream_request(self, payload):
        return {**payload, "stream": True, "stream_options": {"include_usage": True}}
    def _response_usage(self, payload):
        usage = payload.get("usage") if isinstance(payload, dict) else None
        return usage if isinstance(usage, dict) else {}
    def _response_message(self, payload):
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("model response choices must be a non-empty list")
        return choices[0].get("message") if isinstance(choices[0], dict) else None
    def _response_tool_content(self, message, *, tools, tool_choice, expected_tool_name):
        return _arguments_content(
            message.get("tool_calls") if isinstance(message, dict) else None,
            expected_tool_name=expected_tool_name,
        )
    def _stream_decoder(self):
        return lambda event: event
    def _expected_response_tool(self, tools, tool_choice):
        return _expected_tool_name(tools, tool_choice)
    async def _fallback_after_content_filter(
        self,
        *,
        messages: list[dict[str, object]],
        temperature: float,
        json_object: bool,
        tools: list[dict[str, object]] | None = None,
        on_text_delta: Callable[[str], object] | None = None,
    ) -> tuple[str, dict[str, object], dict[str, object]] | None:
        if self.provider not in {"deepseek", "qwen", "tokenhub", "minimax"}:
            return None
        explicit_key = getattr(self, "content_filter_fallback_api_key", None)
        if not explicit_key and urlsplit(self.base_url).hostname == "127.0.0.1":
            return None
        openrouter_key = str(
            explicit_key or os.environ.get("OPENROUTER_API_KEY") or ""
        ).strip()
        if not openrouter_key:
            return None
        fallback_base = str(
            getattr(self, "content_filter_fallback_base_url", None)
            or os.environ.get("OPENROUTER_BASE_URL")
            or "https://openrouter.ai/api/v1"
        ).rstrip("/")
        fallback_model = str(
            getattr(self, "content_filter_fallback_model", None)
            or os.environ.get("HERMES_PRIVATE_PROMPT_MODEL")
            or HERMES_4_405B_PRICE.model
        ).strip()
        fallback_messages = list(messages)
        if tools and isinstance(tools[0], Mapping):
            func = tools[0].get("function")
            if isinstance(func, Mapping):
                tool_name = str(func.get("name") or "tool")
                schema = func.get("parameters") or {}
                fallback_messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Return ONLY a single valid JSON object matching the exact parameters "
                            f"schema for `{tool_name}` (no markdown fences, no extra wrapper): "
                            f"{json.dumps(schema, ensure_ascii=False)}"
                        ),
                    }
                )
        fallback_payload: dict[str, object] = {
            "model": fallback_model,
            "messages": fallback_messages,
            "max_completion_tokens": self.max_completion_tokens,
            "temperature": temperature,
            "top_p": 0.9,
            "top_k": 50,
        }
        provider_pref = _openrouter_max_price_provider(fallback_model)
        if provider_pref is not None:
            fallback_payload["provider"] = provider_pref
        if json_object or tools:
            fallback_payload["response_format"] = {"type": "json_object"}
        proxy_url = os.environ.get("OPENAI_PROXY_URL", "").strip() or None
        logger.warning(
            "%s content filter triggered on model=%s; failing over to openrouter model=%s",
            self.provider,
            self.model,
            fallback_model,
        )
        async with httpx.AsyncClient(
            timeout=45,
            trust_env=False,
            proxy=proxy_url if self.transport is None else None,
            transport=self.transport,
        ) as fallback_client:
            resp = await fallback_client.post(
                f"{fallback_base}/chat/completions",
                headers={
                    "Authorization": f"Bearer {openrouter_key}",
                    "Content-Type": "application/json",
                },
                json=fallback_payload,
            )
            _raise_for_provider_status(resp)
            payload = resp.json()
        if not isinstance(payload, dict):
            return None
        usage = self._response_usage(payload)
        message = self._response_message(payload)
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            return None
        cleaned = content.strip()
        if (json_object or tools) and cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if len(lines) >= 3 and lines[-1].strip() == "```":
                cleaned = "\n".join(lines[1:-1]).strip()
        if on_text_delta is not None and cleaned:
            callback_result = on_text_delta(cleaned)
            if inspect.isawaitable(callback_result):
                await callback_result
        return cleaned, payload, usage
    def _test_only_capture_identity_headers(
        self,
        *,
        messages: list[dict[str, object]],
        temperature: float,
        tools: list[dict[str, object]] | None,
        tool_choice: object | None,
    ) -> dict[str, str]:
        if not bool(getattr(self, "_test_only_capture_exact_request_identity", False)):
            return {}
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.port is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/", "/beta"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("test-only request identity requires exact loopback capture")
        identity = _MODEL_PROVIDER_REQUEST_IDENTITY.get()
        if identity is None:
            return {}
        actual = provider_invocation_request_hash(
            messages=messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            identity_extras=identity.identity_extras,
        )
        if actual != identity.request_hash:
            raise ValueError("provider request identity mismatch at transport boundary")
        return {_TEST_ONLY_REQUEST_IDENTITY_HEADER: actual}
    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
        result = await self._complete(
            messages,
            temperature=temperature,
            json_object=False,
        )
        if not isinstance(result, str):
            raise AssertionError("unmetered completion returned usage")
        return result
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str:
        result = await self._complete(
            messages,
            temperature=temperature,
            json_object=not tools,
            tools=tools,
            tool_choice=tool_choice,
        )
        if not isinstance(result, str):
            raise AssertionError("unmetered JSON completion returned usage")
        return result
    async def complete_with_usage(
        self, messages: list[dict[str, str]], *, temperature: float = 0.8
    ) -> tuple[str, dict[str, object]]:
        result = await self._complete(
            messages,
            temperature=temperature,
            json_object=False,
            include_usage=True,
        )
        if not isinstance(result, tuple):
            raise AssertionError("metered completion did not return usage")
        return result
    async def complete_json_with_usage(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> tuple[str, dict[str, object]]:
        result = await self._complete(
            messages,
            temperature=temperature,
            json_object=not tools,
            include_usage=True,
            tools=tools,
            tool_choice=tool_choice,
        )
        if not isinstance(result, tuple):
            raise AssertionError("metered JSON completion did not return usage")
        return result
    async def complete_json_stream_with_usage(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float = 0.8,
        on_text_delta: Callable[[str], object] | None = None,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> tuple[str, dict[str, object] | None]:
        started = monotonic()
        purpose = _MODEL_CALL_PURPOSE.get()
        call_meta = _MODEL_CALL_META.get()
        capacity_token: str | None = None
        admission_in_progress = False
        request_emitted = False
        response_payload: dict[str, object] = {}
        usage: dict[str, object] = {}
        pieces: list[str] = []
        tool_args: dict[int, str] = {}
        tool_arg_deltas: dict[int, list[str]] = {}
        tool_arg_delivered: dict[int, int] = {}
        tool_names: dict[int, str] = {}
        forced_tool_head_released = False
        try:
            expected_tool_name = self._expected_response_tool(tools, tool_choice)
            request_payload = self.request_payload(
                messages,
                temperature=temperature,
                json_object=not tools,
                tools=tools,
                tool_choice=tool_choice,
            )
            request_payload = self._stream_request(request_payload)
            decode_event = self._stream_decoder()
            admission_in_progress = True
            reservation_id = self._admit_world_v2_model_call(
                purpose=purpose, call_meta=call_meta, request_payload=request_payload,
            )
            admission_in_progress = False
            if reservation_id:
                call_meta = {**call_meta, "budget_reservation_id": reservation_id}
            capture_identity_headers = self._test_only_capture_identity_headers(
                messages=messages,
                temperature=temperature,
                tools=tools,
                tool_choice=tool_choice,
            )
            if self.capacity_gate is not None:
                capacity_token = self.capacity_gate.acquire()
            if self.circuit_breaker is not None:
                self.circuit_breaker.before_call()
            request_span = mark_model_request_emitted()
            request_emitted = True
            try:
                async with self.client.stream(
                    "POST",
                    self._completion_url(tools),
                    headers={
                        **self._completion_headers(),
                        **capture_identity_headers,
                    },
                    json=request_payload,
                    **request_usage_extensions(reservation_id),
                ) as response:
                    await _raise_for_provider_status_async(response)
                    content_type = response.headers.get("content-type", "").lower()
                    is_event_stream = "text/event-stream" in content_type
                    if not is_event_stream:
                        payload = json.loads((await response.aread()).decode("utf-8"))
                        if not isinstance(payload, dict):
                            raise ValueError("model response must be a JSON object")
                        response_payload.update(payload)
                        usage = self._response_usage(payload)
                        message = self._response_message(payload)
                        content = message.get("content") if isinstance(message, dict) else None
                        if not tools and isinstance(message, dict) and message.get("tool_calls"):
                            raise ValueError("model response used an unrequested tool")
                        if tools:
                            content = self._response_tool_content(
                                message, tools=tools, tool_choice=tool_choice,
                                expected_tool_name=expected_tool_name,
                            )
                        if not isinstance(content, str) or not content:
                            raise ValueError("model response content must be non-empty")
                        mark_model_request_first_token(request_span)
                        pieces.append(content)
                        if on_text_delta is not None:
                            callback_result = on_text_delta(content)
                            if inspect.isawaitable(callback_result):
                                await callback_result
                    else:
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if not data or data == "[DONE]":
                                continue
                            event = json.loads(data)
                            if not isinstance(event, dict):
                                raise ValueError("stream event must be a JSON object")
                            event = decode_event(event)
                            response_payload.update(event)
                            event_usage = event.get("usage")
                            if isinstance(event_usage, dict):
                                usage = event_usage
                            choices = event.get("choices")
                            if not isinstance(choices, list) or not choices:
                                continue
                            choice = choices[0]
                            delta = choice.get("delta") if isinstance(choice, dict) else None
                            content = delta.get("content") if isinstance(delta, dict) else None
                            if isinstance(content, str) and content:
                                if not pieces:
                                    mark_model_request_first_token(request_span)
                                pieces.append(content)
                                if on_text_delta is not None and not tools:
                                    callback_result = on_text_delta(content)
                                    if inspect.isawaitable(callback_result):
                                        await callback_result
                                continue
                            tool_calls = (
                                delta.get("tool_calls") if isinstance(delta, dict) else None
                            )
                            if not tools and tool_calls:
                                raise ValueError("model stream used an unrequested tool")
                            if isinstance(tool_calls, list):
                                if tools and len(tool_calls) > 1:
                                    raise ValueError(
                                        "model response must contain exactly one tool call"
                                    )
                                if not tool_args:
                                    mark_model_request_first_token(request_span)
                                for call in tool_calls:
                                    if not isinstance(call, dict):
                                        continue
                                    index = call.get("index", 0)
                                    index = int(index)
                                    if tools and index != 0 and not forced_tool_head_released:
                                        raise ValueError(
                                            "model response must contain exactly one tool call"
                                        )
                                    function = call.get("function")
                                    if not isinstance(function, dict):
                                        continue
                                    name = function.get("name")
                                    if isinstance(name, str) and name:
                                        existing_name = tool_names.get(index)
                                        if existing_name is not None and existing_name != name:
                                            raise ValueError("model stream changed tool identity")
                                        tool_names[index] = name
                                        if (
                                            tools
                                            and index == 0
                                            and expected_tool_name is not None
                                            and name != expected_tool_name
                                        ):
                                            raise ValueError(
                                                "model response used an unexpected tool identity"
                                            )
                                    arguments = function.get("arguments")
                                    if isinstance(arguments, str):
                                        tool_args.setdefault(index, "")
                                        tool_args[index] += arguments
                                        tool_arg_deltas.setdefault(index, []).append(arguments)
                                    if (
                                        tools
                                        and index == 0
                                        and tool_names.get(0) == expected_tool_name
                                        and on_text_delta is not None
                                    ):
                                        deltas = tool_arg_deltas.get(0, [])
                                        delivered = tool_arg_delivered.get(0, 0)
                                        for argument_delta in deltas[delivered:]:
                                            callback_result = on_text_delta(argument_delta)
                                            if inspect.isawaitable(callback_result):
                                                callback_result = await callback_result
                                            forced_tool_head_released = bool(
                                                forced_tool_head_released or callback_result
                                            )
                                        tool_arg_delivered[0] = len(deltas)
            finally:
                mark_model_request_completed(request_span)
            finish = getattr(decode_event, "finish", None)
            if is_event_stream and callable(finish):
                finish()
            if not forced_tool_head_released and isinstance(
                response_payload.get("error"), Mapping
            ):
                raise ValueError("model stream terminated with provider error")
            content = "".join(pieces)
            if tools and is_event_stream:
                calls = [
                        {
                            "function": {
                                "name": tool_names.get(index),
                                "arguments": tool_args.get(index, ""),
                            }
                        }
                        for index in sorted(set(tool_names) | set(tool_args))
                    ]
                content = self._response_tool_content(
                    {"content":content, "tool_calls":calls,
                     "native_stop_reason":getattr(decode_event, "stop_reason", None)},
                    tools=tools, tool_choice=tool_choice,
                    expected_tool_name=expected_tool_name,
                )
                if not calls and content and on_text_delta is not None:
                    callback_result = on_text_delta(content)
                    if inspect.isawaitable(callback_result):
                        await callback_result
            if not content or not content.strip():
                raise ValueError("model stream content must be a non-empty string")
        except asyncio.CancelledError as exc:
            if admission_in_progress:
                raise
            cancellation_kind = str(exc.args[0]) if exc.args else "caller_cancelled"
            provider_timeout = cancellation_kind == "provider_timeout"
            if self.capacity_gate is not None and capacity_token is not None:
                if request_emitted:
                    self.capacity_gate.abandon(
                        capacity_token,
                        reason=(
                            "provider_timeout" if provider_timeout else "cancelled_may_still_be_running"
                        ),
                    )
                else:
                    self.capacity_gate.release(capacity_token)
            if self.circuit_breaker is not None:
                if provider_timeout:
                    self.circuit_breaker.record_failure()
                else:
                    self.circuit_breaker.release_probe()
            self._report_usage(
                ModelCallUsage(
                    purpose=purpose,
                    model=self.model,
                    status="failed",
                    provider=self.provider,
                    latency_ms=max(0, int((monotonic() - started) * 1000)),
                    error="provider_timeout" if provider_timeout else "caller_cancelled",
                    **_model_usage_token_counts(usage),
                    world_id=str(call_meta.get("world_id") or ""),
                    turn_id=str(call_meta.get("turn_id") or ""),
                    action_id=str(call_meta.get("action_id") or ""),
                    cadence=str(call_meta.get("cadence") or ""),
                    attempt=max(1, int(call_meta.get("attempt") or 1)),
                    budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                    thinking_enabled=self.thinking_enabled,
                    reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                    billing_state=_failed_call_billing_state(
                        usage, request_emitted=request_emitted, error=exc,
                    ),
                )
            )
            raise
        except Exception as exc:
            if admission_in_progress:
                raise
            fallback_hit = None
            if not forced_tool_head_released and _is_deepseek_content_filter_rejection(
                exc, response_payload
            ):
                try:
                    fallback_hit = await self._fallback_after_content_filter(
                        messages=messages,
                        temperature=temperature,
                        json_object=not tools,
                        tools=tools,
                        on_text_delta=on_text_delta,
                    )
                except Exception:
                    logger.warning(
                        "openrouter content-filter fallback failed in stream", exc_info=True
                    )
            if fallback_hit is not None:
                content, response_payload, usage = fallback_hit
            else:
                provider_outage = _is_provider_outage(exc)
                if self.capacity_gate is not None and capacity_token is not None:
                    if request_emitted and _provider_completion_may_still_be_running(exc):
                        self.capacity_gate.abandon(
                            capacity_token,
                            reason=f"transport_ambiguous:{type(exc).__name__}",
                        )
                    else:
                        self.capacity_gate.release(capacity_token)
                if self.circuit_breaker is not None and provider_outage:
                    payment_cooldown = _payment_required_cooldown_seconds(exc)
                    if payment_cooldown is not None:
                        self.circuit_breaker.record_failure(cooldown_seconds=payment_cooldown)
                    else:
                        self.circuit_breaker.record_failure()
                self._report_usage(
                    ModelCallUsage(
                        purpose=purpose,
                        model=self.model,
                        status="failed",
                        provider=self.provider,
                        latency_ms=max(0, int((monotonic() - started) * 1000)),
                        error=_redact_provider_secrets(
                            f"stream_error:{type(exc).__name__}:{exc}"
                        )[:_USAGE_ERROR_LIMIT],
                        **_model_usage_token_counts(usage),
                        world_id=str(call_meta.get("world_id") or ""),
                        turn_id=str(call_meta.get("turn_id") or ""),
                        action_id=str(call_meta.get("action_id") or ""),
                        cadence=str(call_meta.get("cadence") or ""),
                        attempt=max(1, int(call_meta.get("attempt") or 1)),
                        budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                        thinking_enabled=self.thinking_enabled,
                        reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                        billing_state=_failed_call_billing_state(
                            usage, request_emitted=request_emitted, error=exc,
                        ),
                    )
                )
                raise
        if self.capacity_gate is not None and capacity_token is not None:
            self.capacity_gate.release(capacity_token)
        if self.circuit_breaker is not None:
            self.circuit_breaker.record_success()
        details = usage.get("completion_tokens_details")
        details = details if isinstance(details, dict) else {}
        usage_is_complete = _provider_usage_complete(usage)
        self._report_usage(
            ModelCallUsage(
                purpose=purpose,
                model=self.model,
                status="succeeded",
                provider=self.provider,
                latency_ms=max(0, int((monotonic() - started) * 1000)),
                **_model_usage_token_counts(usage),
                world_id=str(call_meta.get("world_id") or ""),
                turn_id=str(call_meta.get("turn_id") or ""),
                action_id=str(call_meta.get("action_id") or ""),
                cadence=str(call_meta.get("cadence") or ""),
                attempt=max(1, int(call_meta.get("attempt") or 1)),
                budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                thinking_enabled=self.thinking_enabled,
                reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                billing_state="known" if usage_is_complete else "unknown",
            )
        )
        if not usage_is_complete:
            logger.warning(
                "model stream completed without provider token usage provider=%s model=%s",
                self.provider,
                self.model,
            )
            return content, None
        return content, self._provider_usage_provenance(
            content=content,
            request_payload=request_payload,
            response_payload=response_payload,
            usage=usage,
            details=details,
        )
    async def _complete(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool,
        include_usage: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str | tuple[str, dict[str, object]]:
        started = monotonic()
        purpose = _MODEL_CALL_PURPOSE.get()
        call_meta = _MODEL_CALL_META.get()
        capacity_token: str | None = None
        admission_in_progress = False
        request_emitted = False
        usage: dict[str, object] = {}
        try:
            expected_tool_name = self._expected_response_tool(tools, tool_choice)
            request_payload = self.request_payload(
                messages,
                temperature=temperature,
                json_object=json_object,
                tools=tools,
                tool_choice=tool_choice,
            )
            admission_in_progress = True
            reservation_id = self._admit_world_v2_model_call(
                purpose=purpose, call_meta=call_meta, request_payload=request_payload,
            )
            admission_in_progress = False
            if reservation_id:
                call_meta = {**call_meta, "budget_reservation_id": reservation_id}
            if self.capacity_gate is not None:
                capacity_token = self.capacity_gate.acquire()
            if self.circuit_breaker is not None:
                self.circuit_breaker.before_call()
            capture_identity_headers = self._test_only_capture_identity_headers(
                messages=messages,
                temperature=temperature,
                tools=tools,
                tool_choice=tool_choice,
            )
            request_span = mark_model_request_emitted()
            request_emitted = True
            try:
                response = await self.client.post(
                    self._completion_url(tools),
                    headers={
                        **self._completion_headers(),
                        **capture_identity_headers,
                    },
                    json=request_payload,
                    **request_usage_extensions(reservation_id),
                )
            finally:
                mark_model_request_completed(request_span)
            _raise_for_provider_status(response)
            payload = response.json()
            usage = self._response_usage(payload)
            message = self._response_message(payload)
            content = message.get("content") if isinstance(message, dict) else None
            if not tools and isinstance(message, dict) and message.get("tool_calls"):
                raise ValueError("model response used an unrequested tool")
            allow_plain_text_with_tools = tool_choice == "none" or (
                tool_choice == "auto"
                and purpose == "inbound_unified_impulse"
                and not (isinstance(message, dict) and message.get("tool_calls"))
            )
            if tools and not allow_plain_text_with_tools:
                content = self._response_tool_content(
                    message, tools=tools, tool_choice=tool_choice,
                    expected_tool_name=expected_tool_name,
                )
            if not isinstance(content, str) or not content.strip():
                raise ValueError("model response content must be a non-empty string")
        except asyncio.CancelledError as exc:
            if admission_in_progress:
                raise
            cancellation_kind = str(exc.args[0]) if exc.args else "caller_cancelled"
            provider_timeout = cancellation_kind == "provider_timeout"
            if self.capacity_gate is not None and capacity_token is not None:
                if request_emitted:
                    self.capacity_gate.abandon(
                        capacity_token,
                        reason=(
                            "provider_timeout" if provider_timeout else "cancelled_may_still_be_running"
                        ),
                    )
                else:
                    self.capacity_gate.release(capacity_token)
            if self.circuit_breaker is not None:
                if provider_timeout:
                    self.circuit_breaker.record_failure()
                else:
                    self.circuit_breaker.release_probe()
            self._report_usage(
                ModelCallUsage(
                    purpose=purpose,
                    model=self.model,
                    status="failed",
                    provider=self.provider,
                    latency_ms=max(0, int((monotonic() - started) * 1000)),
                    error="provider_timeout" if provider_timeout else "caller_cancelled",
                    **_model_usage_token_counts(usage),
                    world_id=str(call_meta.get("world_id") or ""),
                    turn_id=str(call_meta.get("turn_id") or ""),
                    action_id=str(call_meta.get("action_id") or ""),
                    cadence=str(call_meta.get("cadence") or ""),
                    attempt=max(1, int(call_meta.get("attempt") or 1)),
                    budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                    thinking_enabled=self.thinking_enabled,
                    reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                    billing_state=_failed_call_billing_state(
                        usage, request_emitted=request_emitted, error=exc,
                    ),
                )
            )
            raise
        except Exception as exc:
            if admission_in_progress:
                raise
            fallback_hit = None
            if _is_deepseek_content_filter_rejection(
                exc, payload if "payload" in locals() and isinstance(payload, Mapping) else None
            ):
                try:
                    fallback_hit = await self._fallback_after_content_filter(
                        messages=messages,
                        temperature=temperature,
                        json_object=json_object,
                        tools=tools,
                    )
                except Exception:
                    logger.warning(
                        "openrouter content-filter fallback failed", exc_info=True
                    )
            if fallback_hit is not None:
                content, payload, usage = fallback_hit
            else:
                provider_outage = _is_provider_outage(exc)
                if self.capacity_gate is not None and capacity_token is not None:
                    if request_emitted and _provider_completion_may_still_be_running(exc):
                        self.capacity_gate.abandon(
                            capacity_token,
                            reason=f"transport_ambiguous:{type(exc).__name__}",
                        )
                    else:
                        self.capacity_gate.release(capacity_token)
                if self.circuit_breaker is not None and provider_outage:
                    payment_cooldown = _payment_required_cooldown_seconds(exc)
                    if payment_cooldown is not None:
                        self.circuit_breaker.record_failure(cooldown_seconds=payment_cooldown)
                    else:
                        self.circuit_breaker.record_failure()
                if isinstance(exc, (ValueError, TypeError, json.JSONDecodeError)):
                    error = f"schema_error:{exc}"
                elif isinstance(exc, ModelCapacityBusyError):
                    error = f"capacity_busy:{exc}"
                elif provider_outage:
                    error = f"provider_error:{exc}"
                elif isinstance(exc, httpx.HTTPStatusError):
                    error = f"provider_rejection:{exc}"
                else:
                    error = f"unexpected_error:{exc}"
                self._report_usage(
                    ModelCallUsage(
                        purpose=purpose,
                        model=self.model,
                        status="failed",
                        provider=self.provider,
                        latency_ms=max(0, int((monotonic() - started) * 1000)),
                        error=_redact_provider_secrets(error)[:_USAGE_ERROR_LIMIT],
                        **_model_usage_token_counts(usage),
                        world_id=str(call_meta.get("world_id") or ""),
                        turn_id=str(call_meta.get("turn_id") or ""),
                        action_id=str(call_meta.get("action_id") or ""),
                        cadence=str(call_meta.get("cadence") or ""),
                        attempt=max(1, int(call_meta.get("attempt") or 1)),
                        budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                        thinking_enabled=self.thinking_enabled,
                        reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                        billing_state=_failed_call_billing_state(
                            usage, request_emitted=request_emitted, error=exc,
                        ),
                    )
                )
                raise
        if self.capacity_gate is not None and capacity_token is not None:
            self.capacity_gate.release(capacity_token)
        if self.circuit_breaker is not None:
            self.circuit_breaker.record_success()
        details = usage.get("completion_tokens_details")
        details = details if isinstance(details, dict) else {}
        self._report_usage(
            ModelCallUsage(
                purpose=purpose,
                model=self.model,
                status="succeeded",
                provider=self.provider,
                latency_ms=max(0, int((monotonic() - started) * 1000)),
                **_model_usage_token_counts(usage),
                world_id=str(call_meta.get("world_id") or ""),
                turn_id=str(call_meta.get("turn_id") or ""),
                action_id=str(call_meta.get("action_id") or ""),
                cadence=str(call_meta.get("cadence") or ""),
                attempt=max(1, int(call_meta.get("attempt") or 1)),
                budget_reservation_id=str(call_meta.get("budget_reservation_id") or ""),
                thinking_enabled=self.thinking_enabled,
                reasoning_effort=(self.reasoning_effort if self.thinking_enabled else ""),
                billing_state="known" if _provider_usage_complete(usage) else "unknown",
            )
        )
        if include_usage:
            return content, self._provider_usage_provenance(
                content=content,
                request_payload=request_payload,
                response_payload=payload,
                usage=usage,
                details=details,
            )
        return content
    def _provider_usage_provenance(
        self,
        *,
        content: str,
        request_payload: dict[str, object],
        response_payload: dict[str, object],
        usage: dict[str, object],
        details: dict[str, object],
    ) -> dict[str, object]:
        input_tokens = _provider_usage_int(usage, "prompt_tokens")
        output_tokens = _provider_usage_int(usage, "completion_tokens")
        thinking_tokens = _optional_provider_usage_int(details, "reasoning_tokens")
        provider_response_id = response_payload.get("id")
        identity_material = {
            "provider": self.provider,
            "model": self.model,
            "provider_response_id": (
                provider_response_id if isinstance(provider_response_id, str) else None
            ),
            "request_hash": _canonical_digest(request_payload),
            "response_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
        }
        material: dict[str, object] = {
            "usage_contract": "model-usage.1",
            "route_class": ("deep_deliberation" if self.thinking_enabled else "chat"),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
            "token_provenance": "provider_reported",
            "transport": "provider_api",
            "provider": self.provider,
            "provider_usage_ref": (
                f"provider-usage:{self.provider}:{_canonical_digest(identity_material)}"
            ),
        }
        material["provider_usage_hash"] = _canonical_digest(material)
        return material
    async def aclose(self) -> None:
        await self.client.aclose()
    def _report_usage(self, usage: ModelCallUsage) -> None:
        record_turn_provider_call_outcome(
            _turn_provider_budget_key(usage.world_id, usage.turn_id),
            succeeded=usage.status == "succeeded",
        )
        state = _MODEL_CALL_STATE.get()
        persisted = False
        if self.usage_observer is not None:
            try:
                self.usage_observer(usage)
                persisted = True
            except Exception:
                persisted = False
        try:
            from companion_daemon.spend_account import maybe_record_debug_usage
            if self.mirrors_debug_spend:
                maybe_record_debug_usage(usage, observer=self.usage_observer)
        except Exception:
            logger.warning("debug spend ledger hook failed", exc_info=True)
        if state is not None:
            if self.usage_observer is None:
                state.usage_persisted = False
            else:
                state.usage_persisted = persisted
class OpenAICompatibleChatModel(DeepSeekChatModel):
    provider = "openai"
    supports_strict_tool_choice = False
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        reasoning_effort: str = "none",
        max_completion_tokens: int = 900,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.proxy_url = proxy_url
        if not 1 <= max_completion_tokens <= 8_192:
            raise ValueError("max_completion_tokens is out of bounds")
        self.max_completion_tokens = max_completion_tokens
        resolved_client = client
        if resolved_client is None and proxy_url:
            resolved_client = httpx.AsyncClient(
                timeout=45,
                trust_env=False,
                proxy=proxy_url,
                transport=transport,
            )
        super().__init__(
            api_key,
            base_url,
            model,
            thinking_enabled=False,
            reasoning_effort=reasoning_effort,
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=resolved_client,
            max_completion_tokens=max_completion_tokens,
        )
    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        del temperature
        payload: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": self.max_completion_tokens,
        }
        if self.provider == "openrouter" or urlsplit(self.base_url).hostname == "openrouter.ai":
            max_price_provider = _openrouter_max_price_provider(self.model)
            if max_price_provider is not None:
                payload["provider"] = max_price_provider
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        return payload
class _OpenAICompatibleStreamDecoder:
    def __init__(self) -> None:
        self.stop_reason: str | None = None
    def __call__(self, event: dict[str, object]) -> dict[str, object]:
        choices = event.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            finish = choices[0].get("finish_reason")
            if isinstance(finish, str) and finish:
                self.stop_reason = finish
        return event
_QWEN_DEPLOYED_LORA_SUFFIX_RE = re.compile(r"-[0-9a-f]{8,16}$")
def is_qwen_lora_model_id(model: str) -> bool:
    lowered = (model or "").strip().casefold()
    return (
        "-ft-" in lowered
        or "-lora" in lowered
        or lowered.startswith("ft-")
        or _QWEN_DEPLOYED_LORA_SUFFIX_RE.search(lowered) is not None
    )
def render_qwen_json_tool_messages(
    messages: Sequence[Mapping[str, object]],
    tool: Mapping[str, object],
) -> list[dict[str, object]]:
    function = tool.get("function") if tool.get("type") == "function" else None
    name = function.get("name") if isinstance(function, Mapping) else None
    parameters = function.get("parameters") if isinstance(function, Mapping) else None
    if not isinstance(name, str) or not name or not isinstance(parameters, Mapping):
        raise ValueError("Qwen JSON-object tool transport requires a valid declared function schema")
    schema_contract = json.dumps(
        {
            "contract": "single-schema-json-object-request.1",
            "schema_name": name,
            "response_schema": parameters,
            "instruction": (
                "Use this schema as the response contract instead of the tool carrier. "
                "Return the matching JSON object itself, without an additional wrapper, "
                "tool call, fence or explanatory prose. All original evidence and permissions still apply."
            ),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    copied = [dict(item) for item in messages]
    if copied and copied[0].get("role") == "system" and isinstance(copied[0].get("content"), str):
        copied[0] = {**copied[0], "content": f"{copied[0]['content']}\n\n{schema_contract}"}
        return copied
    return [{"role": "system", "content": schema_contract}, *copied]
_QWEN_CACHE_VOLATILE_MARKERS = (
    ',"since_he_last_spoke":',
    ',"logical_time":',
    ',"advisories":',
    ',"lived_moment":',
)
def _qwen_model_supports_explicit_cache(model: str) -> bool:
    lower = (model or "").strip().lower()
    if not lower or "-ft-" in lower:
        return False
    if any(tag in lower for tag in ("27b", "14b", "32b", "72b", "7b", "3b", "1.5b", "0.5b")):
        return False
    return any(tier in lower for tier in ("plus", "flash", "max", "turbo"))
def apply_qwen_explicit_cache_breakpoints(
    messages: Sequence[Mapping[str, object]],
    *,
    model: str = "qwen3.5-plus",
) -> list[dict[str, object]]:
    if not _qwen_model_supports_explicit_cache(model):
        return [dict(m) for m in messages]
    rendered: list[dict[str, object]] = []
    markers_used = 0
    for msg in messages:
        copied = dict(msg)
        role = copied.get("role")
        content = copied.get("content")
        if markers_used < 2 and isinstance(content, str):
            if role == "system" and len(content) >= 4_096:
                rendered.append(
                    {
                        **copied,
                        "content": [
                            {
                                "type": "text",
                                "text": content,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                    }
                )
                markers_used += 1
                continue
            if role == "user" and len(content) >= 8_192:
                split_pos: int | None = None
                for marker in _QWEN_CACHE_VOLATILE_MARKERS:
                    found = content.find(marker)
                    if found >= 4_096 and (split_pos is None or found < split_pos):
                        split_pos = found + 1  # right after the ',' separator
                if split_pos is not None and split_pos < len(content):
                    rendered.append(
                        {
                            **copied,
                            "content": [
                                {
                                    "type": "text",
                                    "text": content[:split_pos],
                                    "cache_control": {"type": "ephemeral"},
                                }
                            ],
                        }
                    )
                    rendered.append(
                        {
                            "role": "user",
                            "content": content[split_pos:],
                        }
                    )
                    markers_used += 1
                    continue
        rendered.append(copied)
    return rendered
class QwenChatModel(DeepSeekChatModel):
    provider = "qwen"
    supports_strict_tool_choice = False
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        max_completion_tokens: int = 4_096,
        tool_result_carrier: str | None = None,
        presence_penalty: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not 1 <= max_completion_tokens <= 8_192:
            raise ValueError("max_completion_tokens is out of bounds")
        if presence_penalty is not None and not -2.0 <= float(presence_penalty) <= 2.0:
            raise ValueError("presence_penalty is out of bounds")
        self._presence_penalty = float(presence_penalty) if presence_penalty is not None else None
        resolved_carrier = (
            ("json_object" if is_qwen_lora_model_id(model) else "native")
            if tool_result_carrier is None
            else tool_result_carrier
        )
        if resolved_carrier not in {"native", "json_object"}:
            raise ValueError("unknown Qwen tool result carrier")
        self._tool_result_carrier = resolved_carrier
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_qwen_circuit_breaker()
        super().__init__(
            api_key,
            base_url,
            model,
            thinking_enabled=False,
            reasoning_effort="",
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=client,
            max_completion_tokens=max_completion_tokens,
        )
        if self._tool_result_carrier == "json_object":
            self.model_version = f"{self.model}:json-object-schema.2"
    @property
    def single_tool_selection_mode(self) -> str:
        if self._tool_result_carrier == "json_object":
            return "json_object"
        return super().single_tool_selection_mode
    @property
    def single_tool_response_carrier(self) -> str:
        return self._tool_result_carrier
    def _stream_decoder(self):
        return _OpenAICompatibleStreamDecoder()
    def _response_message(self, payload):
        message = super()._response_message(payload)
        if isinstance(message, dict):
            choices = payload.get("choices") if isinstance(payload, dict) else None
            finish_reason = (
                choices[0].get("finish_reason")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict)
                else None
            )
            message = {**message, "native_stop_reason": finish_reason}
        return message
    def _expected_response_tool(self, tools, tool_choice):
        if tools and tool_choice == "none":
            raise ValueError("single-tool JSON completion does not support tool_choice=none")
        if tools and tool_choice in (None, "required"):
            return _expected_tool_name(tools, "auto")
        return _expected_tool_name(tools, tool_choice)
    def _response_tool_content(self, message, *, tools, tool_choice, expected_tool_name):
        if self._tool_result_carrier == "json_object":
            if (
                not isinstance(message, dict)
                or message.get("tool_calls")
                or not tools
                or len(tools) != 1
                or expected_tool_name is None
                or tools[0].get("function", {}).get("name") != expected_tool_name
                or message.get("native_stop_reason") != "stop"
            ):
                raise ValueError(
                    "Qwen JSON-object tool carrier requires one complete text object with finish_reason='stop'"
                )
            return recovered_json_object_text(message.get("content"))
        return super()._response_tool_content(
            message,
            tools=tools,
            tool_choice=tool_choice,
            expected_tool_name=expected_tool_name,
        )
    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        use_json_object_carrier = bool(tools and self._tool_result_carrier == "json_object")
        if _qwen_model_supports_explicit_cache(self.model) and not use_json_object_carrier:
            effective_temp = max(0.0, min(float(temperature), 1.95))
            apply_lora_top_p = False
        else:
            effective_temp = max(0.0, min(float(temperature), 1.0))
            apply_lora_top_p = effective_temp >= 0.85
        rendered_messages: list[dict[str, object]] = messages
        if use_json_object_carrier:
            assert tools is not None
            if len(tools) != 1 or self._expected_response_tool(tools, tool_choice) is None:
                raise ValueError("Qwen JSON-object tool carrier requires one exact declared schema")
            rendered_messages = render_qwen_json_tool_messages(messages, tools[0])
        elif (
            not bool(getattr(self, "_test_only_capture_exact_request_identity", False))
            and os.environ.get("QWEN_EXPLICIT_CACHE", "1").strip().lower()
            not in {"0", "false", "off", "no"}
        ):
            rendered_messages = apply_qwen_explicit_cache_breakpoints(
                messages, model=self.model
            )
        payload: dict[str, object] = {
            "model": self.model,
            "messages": rendered_messages,
            "max_tokens": self.max_completion_tokens,
            "enable_thinking": False,
            "temperature": effective_temp,
        }
        if apply_lora_top_p:
            payload["top_p"] = 0.85
        if self._presence_penalty is not None:
            payload["presence_penalty"] = self._presence_penalty
        if use_json_object_carrier:
            payload["response_format"] = {"type": "json_object"}
        elif tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        return payload


class OpenRouterCharacterChatModel(QwenChatModel):
    """OpenRouter-backed character model supporting pinned upstream providers (e.g. Baidu fp8),
    configurable reasoning effort (including MiniMax M3.1 mandatory-reasoning models),
    temperature forwarding, and optional `json_object` single-tool carrier for providers that
    expose discounted prefix cache without native `tools`."""

    provider = "openrouter"
    supports_strict_tool_choice = False

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        provider_only: Sequence[str] = (),
        allow_fallbacks: bool = False,
        tool_result_carrier: str = "native",
        reasoning_effort: str = "none",
        max_completion_tokens: int = 4_096,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._provider_only = tuple(p.strip() for p in provider_only if isinstance(p, str) and p.strip())
        self._allow_fallbacks = bool(allow_fallbacks)
        normalized_effort = str(reasoning_effort or "").strip().lower()
        if normalized_effort in {"", "none", "off", "false", "disabled"}:
            normalized_effort = ""
        elif normalized_effort not in {"minimal", "low", "medium", "high"}:
            raise ValueError(f"unsupported OpenRouter reasoning_effort: {reasoning_effort!r}")
        if not normalized_effort and "minimax-m3.1" in str(model or "").lower():
            # OpenRouter rejects reasoning.enabled=false on MiniMax M3.1 endpoints; default to low.
            normalized_effort = "low"
        self._openrouter_reasoning_effort = normalized_effort
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_openrouter_circuit_breaker()
        resolved_client = client
        clean_proxy = str(proxy_url or "").strip() or None
        host = (urlsplit(base_url).hostname or "").strip().lower()
        if (
            resolved_client is None
            and transport is None
            and clean_proxy
            and host not in {"", "127.0.0.1", "localhost", "::1"}
        ):
            resolved_client = httpx.AsyncClient(
                timeout=45,
                trust_env=False,
                proxy=clean_proxy,
            )
            self._effective_proxy_url: str | None = clean_proxy
        else:
            self._effective_proxy_url = None
        super().__init__(
            api_key,
            base_url,
            model,
            max_completion_tokens=max_completion_tokens,
            tool_result_carrier=tool_result_carrier,
            presence_penalty=None,
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=resolved_client,
        )
        if self._openrouter_reasoning_effort:
            self.thinking_enabled = True
            self.reasoning_effort = self._openrouter_reasoning_effort

    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        use_json_object_carrier = bool(tools and self._tool_result_carrier == "json_object")
        model_lower = self.model.lower()
        is_hy4_tencent = (
            "hy4" in model_lower
            or any(p.lower() == "tencent" for p in self._provider_only)
        )
        is_minimax = "minimax" in model_lower
        temp_ceiling = 0.80 if is_hy4_tencent else (1.0 if is_minimax else 1.25)
        effective_temp = max(0.0, min(float(temperature), temp_ceiling))
        rendered_messages: list[dict[str, object]] = messages
        if use_json_object_carrier:
            assert tools is not None
            if len(tools) != 1 or self._expected_response_tool(tools, tool_choice) is None:
                raise ValueError("OpenRouter JSON-object tool carrier requires one exact declared schema")
            rendered_messages = render_qwen_json_tool_messages(messages, tools[0])
        if (
            ("gemini" in model_lower or "claude" in model_lower or model_lower.startswith(("google/", "anthropic/")))
            and rendered_messages
            and rendered_messages[0].get("role") == "system"
            and isinstance(rendered_messages[0].get("content"), str)
            and len(str(rendered_messages[0]["content"])) >= 4_096
        ):
            rendered_messages = [
                {
                    **rendered_messages[0],
                    "content": [
                        {
                            "type": "text",
                            "text": str(rendered_messages[0]["content"]),
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                },
                *rendered_messages[1:],
            ]
        reasoning_cfg: dict[str, object] = (
            {"effort": self._openrouter_reasoning_effort}
            if self._openrouter_reasoning_effort
            else {"enabled": False}
        )
        payload: dict[str, object] = {
            "model": self.model,
            "messages": rendered_messages,
            "max_tokens": self.max_completion_tokens,
            "temperature": effective_temp,
            "reasoning": reasoning_cfg,
        }
        if effective_temp > 1.05 and not is_hy4_tencent and not is_minimax:
            payload["top_p"] = 0.78
        if self._provider_only:
            provider_cfg: dict[str, object] = {
                "only": list(self._provider_only),
                "allow_fallbacks": self._allow_fallbacks,
            }
            if len(self._provider_only) > 1:
                provider_cfg["order"] = list(self._provider_only)
            payload["provider"] = provider_cfg
        # Note: On OpenRouter reasoning endpoints (e.g. MiniMax M3.1-Flash), setting
        # `response_format: {"type": "json_object"}` silently zeroes out native reasoning tokens.
        # Keep `response_format` for Pass-1 auto-tool flash calls (fast 0-think prefix warming)
        # and non-reasoning models, while omitting it on reasoning-enabled decision/JSON calls so
        # native light thinking stays active and outputs clean JSON via the rendered schema prompt.
        is_pass1_auto_tool = bool(tools and tool_choice == "auto")
        if use_json_object_carrier:
            if not self._openrouter_reasoning_effort or is_pass1_auto_tool:
                payload["response_format"] = {"type": "json_object"}
        elif tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        elif json_object:
            if not self._openrouter_reasoning_effort:
                payload["response_format"] = {"type": "json_object"}
        return payload

    def _response_tool_content(self, message, *, tools, tool_choice, expected_tool_name):
        raw = super()._response_tool_content(
            message,
            tools=tools,
            tool_choice=tool_choice,
            expected_tool_name=expected_tool_name,
        )
        if (
            self._tool_result_carrier != "json_object"
            or tool_choice == "auto"
            or not tools
            or len(tools) != 1
        ):
            return raw
        tool0 = tools[0] if isinstance(tools[0], dict) else {}
        fn = tool0.get("function") if isinstance(tool0.get("function"), dict) else {}
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        if not ({"result_kind", "payload_json"} <= set(props)):
            return raw
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw
        if not isinstance(parsed, dict) or "result_kind" in parsed or "payload_json" in parsed:
            return raw
        has_messages = "messages" in parsed
        has_recall = "recall_request" in parsed and "private_turn_state" in parsed
        if has_messages and not has_recall:
            return json.dumps(
                {"result_kind": "decision", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if has_recall and not has_messages:
            return json.dumps(
                {"result_kind": "recall", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        return raw


class TokenHubCharacterChatModel(QwenChatModel):
    """Tencent Cloud TokenHub direct character model (e.g. `hy4-flash` at
    `https://tokenhub.tencentmaas.com/v1`) with explicit `thinking={"type":"disabled"}`
    (verified 0 reasoning tokens + implicit prefix cache hits), hy4 temperature safety cap
    `<= 0.80` (omitting `top_p`), and `json_object` single-tool carrier."""

    provider = "tokenhub"
    supports_strict_tool_choice = False

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        tool_result_carrier: str = "json_object",
        max_completion_tokens: int = 4_096,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_tokenhub_circuit_breaker()
        super().__init__(
            api_key,
            base_url,
            model,
            max_completion_tokens=max_completion_tokens,
            tool_result_carrier=tool_result_carrier,
            presence_penalty=None,
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=client,
        )

    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        use_json_object_carrier = bool(tools and self._tool_result_carrier == "json_object")
        is_hy4 = "hy4" in self.model.lower()
        temp_ceiling = 0.80 if is_hy4 else 1.25
        effective_temp = max(0.0, min(float(temperature), temp_ceiling))
        rendered_messages: list[dict[str, object]] = messages
        if use_json_object_carrier:
            assert tools is not None
            if len(tools) != 1 or self._expected_response_tool(tools, tool_choice) is None:
                raise ValueError("TokenHub JSON-object tool carrier requires one exact declared schema")
            rendered_messages = render_qwen_json_tool_messages(messages, tools[0])
        payload: dict[str, object] = {
            "model": self.model,
            "messages": rendered_messages,
            "max_tokens": self.max_completion_tokens,
            "temperature": effective_temp,
            "thinking": {"type": "disabled"},
        }
        if effective_temp > 1.05 and not is_hy4:
            payload["top_p"] = 0.78
        if use_json_object_carrier:
            payload["response_format"] = {"type": "json_object"}
        elif tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        return payload


class MiniMaxCharacterChatModel(QwenChatModel):
    """MiniMax official direct character model (e.g. `MiniMax-M3.1-Flash` at
    `https://api.minimaxi.com/v1`) with native `tools` carrier (verified 99.9% implicit
    prefix cache hit + 0 plain-text drift + lightweight `reasoning_effort='low'`),
    MiniMax temperature ceiling `<= 1.0` (omitting `top_p`), and explicit omission of
    `response_format` (which empirically disables prefix caching on `api.minimaxi.com/v1`)."""

    provider = "minimax"
    supports_strict_tool_choice = False

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        tool_result_carrier: str = "native",
        reasoning_effort: str = "low",
        max_completion_tokens: int = 4_096,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        normalized_effort = str(reasoning_effort or "").strip().lower()
        if normalized_effort in {"", "none", "off", "false", "disabled"}:
            normalized_effort = ""
        elif normalized_effort not in {"minimal", "low", "medium", "high"}:
            raise ValueError(f"unsupported MiniMax reasoning_effort: {reasoning_effort!r}")
        if not normalized_effort and "m3.1" in str(model or "").lower():
            normalized_effort = "low"
        self._minimax_reasoning_effort = normalized_effort
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_minimax_circuit_breaker()
        super().__init__(
            api_key,
            base_url,
            model,
            max_completion_tokens=max_completion_tokens,
            tool_result_carrier=tool_result_carrier,
            presence_penalty=None,
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=client,
        )
        if self._minimax_reasoning_effort:
            self.thinking_enabled = True
            self.reasoning_effort = self._minimax_reasoning_effort

    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        use_json_object_carrier = bool(tools and self._tool_result_carrier == "json_object")
        effective_temp = max(0.01, min(float(temperature), 1.0))
        rendered_messages: list[dict[str, object]] = messages
        if use_json_object_carrier:
            assert tools is not None
            if len(tools) != 1 or self._expected_response_tool(tools, tool_choice) is None:
                raise ValueError("MiniMax JSON-object tool carrier requires one exact declared schema")
            rendered_messages = render_qwen_json_tool_messages(messages, tools[0])
        payload: dict[str, object] = {
            "model": self.model,
            "messages": rendered_messages,
            "max_tokens": self.max_completion_tokens,
            "temperature": effective_temp,
        }
        if self._minimax_reasoning_effort:
            payload["reasoning_effort"] = self._minimax_reasoning_effort
        # Explicitly omit `response_format` on `api.minimaxi.com/v1`: setting
        # `response_format: {"type": "json_object"}` breaks official prefix caching
        # (drops cached_tokens from ~99.2% to ~0.5%). Native `tools` + `tool_choice`
        # enforces structured JSON arguments while preserving 99.9% cache hits.
        if not use_json_object_carrier and tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        return payload

    def _response_tool_content(self, message, *, tools, tool_choice, expected_tool_name):
        raw = super()._response_tool_content(
            message,
            tools=tools,
            tool_choice=tool_choice,
            expected_tool_name=expected_tool_name,
        )
        if (
            self._tool_result_carrier != "json_object"
            or tool_choice == "auto"
            or not tools
            or len(tools) != 1
        ):
            return raw
        tool0 = tools[0] if isinstance(tools[0], dict) else {}
        fn = tool0.get("function") if isinstance(tool0.get("function"), dict) else {}
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        if not ({"result_kind", "payload_json"} <= set(props)):
            return raw
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw
        if not isinstance(parsed, dict) or "result_kind" in parsed or "payload_json" in parsed:
            return raw
        has_messages = "messages" in parsed
        has_recall = "recall_request" in parsed and "private_turn_state" in parsed
        if has_messages and not has_recall:
            return json.dumps(
                {"result_kind": "decision", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if has_recall and not has_messages:
            return json.dumps(
                {"result_kind": "recall", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        return raw


_GEMINI_ACTIVE_CACHED_CONTENT: ContextVar[tuple[str, int] | None] = ContextVar(
    "world_v2_gemini_active_cached_content", default=None
)
_GEMINI_EXPLICIT_CACHE_MIN_EST_TOKENS = 4_200
_GEMINI_INBOUND_CACHE_VOLATILE_MARKERS = (
    ',"remembered_material":',
    ',"automatic_prefetch":',
    ',"perception":',
    ',"situation":',
    ',"affect":',
    ',"since_he_last_spoke":',
    ',"logical_time":',
    ',"advisories":',
    ',"recent_dialogue":',
    ',"context_window":',
    ',"current_trigger_message":',
)
_GEMINI_STRUCTURED_CACHE_VOLATILE_MARKERS = (
    ',"world_planning":',
    ',"recent_self_experiences":',
    ',"week_diary":',
    ',"pending_world_occurrences":',
    ',"remembered_material":',
    ',"automatic_prefetch":',
    ',"perception":',
    ',"situation":',
    ',"affect":',
    ',"since_he_last_spoke":',
    ',"logical_time":',
    ',"core_life_atlas":',
    ',"inner_continuity_narrative":',
    ',"purpose_contract":',
    ',"background_context_profile":',
    ',"selective_recall":',
    ',"citeable_sources":',
    ',"capability_manifest":',
)
_GEMINI_PROOF_HASH_KEYS = frozenset(
    {
        "accepted_change_hash",
        "immutable_hash",
        "result_payload_hash",
        "payload_hash",
        "execution_content_proof",
        "content_payload_hash",
    }
)


def _estimate_gemini_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(
        1
        for ch in text
        if (0x4E00 <= ord(ch) <= 0x9FFF)
        or (0x3000 <= ord(ch) <= 0x303F)
        or (0xFF00 <= ord(ch) <= 0xFFEF)
    )
    non_cjk = len(text) - cjk
    return int(cjk * 0.72 + non_cjk / 3.4)


def _strip_gemini_proof_hashes(value: object) -> object:
    if isinstance(value, dict):
        out: dict[str, object] = {}
        for k, v in value.items():
            if k in _GEMINI_PROOF_HASH_KEYS and isinstance(v, str) and len(v) >= 48:
                continue
            out[k] = _strip_gemini_proof_hashes(v)
        return out
    if isinstance(value, list):
        return [_strip_gemini_proof_hashes(item) for item in value]
    return value


def _compact_gemini_structured_user_text(raw_text: str) -> str:
    """Transport-only mechanical wire compaction for structured_role prompts on Gemini.

    Runs strictly inside GeminiNativeCharacterChatModel AFTER canonical LifeSourceView,
    expand_reference_view, and provider_invocation_request_hash verification, so zero
    audit/replay contracts are touched and 100% of character soul/memories/events remain intact.
    """
    if (
        not raw_text.startswith("{")
        or '"inner_life_snapshot"' not in raw_text
        or '"current_trigger_message"' in raw_text
        or not (
            '"inner_turn"' in raw_text
            or '"wire_contract"' in raw_text
            or '"purpose_contract"' in raw_text
            or '"capability_manifest"' in raw_text
        )
    ):
        return raw_text
    try:
        parsed = json.loads(raw_text)
    except (TypeError, json.JSONDecodeError):
        return raw_text
    if not isinstance(parsed, dict):
        return raw_text

    drop_top = {
        "purpose_contract",
        "wire_contract",
        "background_context_profile",
        "eight_facets",
        "lived_evidence_scope",
        "context_reading",
    }
    compacted: dict[str, object] = {}
    for k, v in parsed.items():
        if k in drop_top:
            continue
        if k == "inner_life_snapshot" and isinstance(v, dict):
            snap_drop = {
                "faculties",
                "source_inventory",
                "source_refs",
                "capability_scope",
                "snapshot_id",
                "contract",
                "authority",
                "actor_ref",
                "world_id",
                "privacy_scope",
                "viewer_scope",
                "availability",
                "context_compiler",
                "snapshot_compiler",
                "truncation",
            }
            snap_out = {sk: sv for sk, sv in v.items() if sk not in snap_drop}
            mats = snap_out.get("materials")
            if isinstance(mats, dict) and mats.get("contract") != "shared-string-view.1":
                mats_copy = dict(mats)
                try:
                    from .world_v2.character_interior.inbound_context_presentation import (
                        strip_wire_scaffolding_from_materials,
                    )

                    strip_wire_scaffolding_from_materials(
                        mats_copy,
                        (
                            "recent_self_experiences",
                            "automatic_prefetch",
                            "remembered_material",
                            "selected_recall",
                            "perception",
                            "week_diary",
                            "memory_understandings",
                            "private_impressions",
                            "world_planning",
                        ),
                    )
                except Exception:  # noqa: BLE001
                    pass
                aff = mats_copy.get("affect")
                if isinstance(aff, list):
                    cleaned_aff = []
                    for ep in aff:
                        if not isinstance(ep, dict):
                            cleaned_aff.append(ep)
                            continue
                        ep_copy = {
                            ek: ev
                            for ek, ev in ep.items()
                            if ek not in {"expression_history_refs", "resolution_refs"}
                        }
                        comps = ep_copy.get("components")
                        if isinstance(comps, list):
                            new_comps = []
                            for comp in comps:
                                if not isinstance(comp, dict):
                                    new_comps.append(comp)
                                    continue
                                c_copy = {
                                    ck: cv
                                    for ck, cv in comp.items()
                                    if ck != "decay_profile"
                                }
                                arefs = c_copy.get("appraisal_refs")
                                if isinstance(arefs, list):
                                    non_null = [a for a in arefs if a is not None]
                                    if not non_null:
                                        c_copy.pop("appraisal_refs", None)
                                    else:
                                        compact_refs: list[object] = []
                                        for ref_item in non_null[-2:]:
                                            if isinstance(ref_item, dict):
                                                aid = ref_item.get("appraisal_id")
                                                if isinstance(aid, str) and aid:
                                                    compact_refs.append(aid)
                                                else:
                                                    compact_refs.append(
                                                        _strip_gemini_proof_hashes(ref_item)
                                                    )
                                            else:
                                                compact_refs.append(ref_item)
                                        c_copy["appraisal_refs"] = compact_refs
                                new_comps.append(c_copy)
                            ep_copy["components"] = new_comps
                        cleaned_aff.append(ep_copy)
                    mats_copy["affect"] = cleaned_aff
                if "appraisals" in mats_copy:
                    raw_apps = mats_copy["appraisals"]
                    if isinstance(raw_apps, list):
                        slim_apps = []
                        for ap_item in raw_apps[-6:]:
                            if not isinstance(ap_item, dict):
                                slim_apps.append(ap_item)
                                continue
                            ap_copy = {
                                ak: av
                                for ak, av in ap_item.items()
                                if ak not in {"evidence_refs", "accepted_at", "expires_at"}
                            }
                            if isinstance(ap_copy.get("hypotheses"), list):
                                ap_copy["hypotheses"] = [
                                    {
                                        hk: hv
                                        for hk, hv in h.items()
                                        if hk not in {"hypothesis_id", "evidence_refs"}
                                    }
                                    if isinstance(h, dict)
                                    else h
                                    for h in ap_copy["hypotheses"][:3]
                                ]
                            slim_apps.append(_strip_gemini_proof_hashes(ap_copy))
                        mats_copy["appraisals"] = slim_apps
                    else:
                        mats_copy["appraisals"] = _strip_gemini_proof_hashes(raw_apps)
                # Keep stable structured materials ahead of volatile tail keys for Gemini cache splitting
                _volatile_mat_keys = (
                    "world_planning",
                    "recent_self_experiences",
                    "week_diary",
                    "pending_world_occurrences",
                    "remembered_material",
                    "automatic_prefetch",
                    "perception",
                    "situation",
                    "affect",
                    "appraisals",
                    "since_he_last_spoke",
                    "advisories",
                    "recent_dialogue",
                    "logical_time",
                )
                ordered_mats: dict[str, object] = {}
                for mk, mv in mats_copy.items():
                    if mk not in _volatile_mat_keys:
                        ordered_mats[mk] = mv
                for mk in _volatile_mat_keys:
                    if mk in mats_copy:
                        ordered_mats[mk] = mats_copy[mk]
                snap_out["materials"] = ordered_mats
            # Ensure stable materials precede volatile snapshot coordinates on the wire
            # so _split_gemini_user_cache_prefix captures stable materials into cachedContents.
            if "materials" in snap_out:
                reordered_snap: dict[str, object] = {"materials": snap_out["materials"]}
                for sk, sv in snap_out.items():
                    if sk != "materials":
                        reordered_snap[sk] = sv
                snap_out = reordered_snap
            compacted[k] = snap_out
            continue
        if k == "capability_manifest" and isinstance(v, dict):
            cm_out = {ck: cv for ck, cv in v.items() if ck != "payload_hash"}
            cm_payload = cm_out.get("payload")
            if isinstance(cm_payload, dict):
                p_copy = dict(cm_payload)
                se = p_copy.get("source_event")
                ses = p_copy.get("source_events")
                if se is not None and isinstance(ses, list) and len(ses) == 1 and ses[0] == se:
                    p_copy.pop("source_events", None)
                bounds = p_copy.get("affect_target_lower_bounds")
                if isinstance(bounds, list) and len(bounds) >= 6 and all(isinstance(b, dict) for b in bounds):
                    overrides: dict[str, object] = {}
                    for b in bounds:
                        dim = str(b.get("dimension") or "").strip()
                        min_bp = b.get("minimum_target_intensity_bp")
                        flr_bp = b.get("installed_decay_floor_bp")
                        res_bp = b.get("installed_residue_bp")
                        if dim and (min_bp != 500 or flr_bp != 300 or res_bp != 500):
                            overrides[dim] = {
                                "min_bp": min_bp,
                                "floor_bp": flr_bp,
                                "residue_bp": res_bp,
                            }
                    compact_bounds: dict[str, object] = {
                        "default_min_bp": 500,
                        "default_floor_bp": 300,
                        "default_residue_bp": 500,
                    }
                    if overrides:
                        compact_bounds["overrides"] = overrides
                    p_copy["affect_target_lower_bounds"] = compact_bounds
                if "source_event" in p_copy:
                    p_copy["source_event"] = _strip_gemini_proof_hashes(p_copy["source_event"])
                if "evidence_refs" in p_copy:
                    p_copy["evidence_refs"] = _strip_gemini_proof_hashes(p_copy["evidence_refs"])
                cm_out["payload"] = p_copy
            compacted[k] = cm_out
            continue
        compacted[k] = v

    return json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))


def _compact_gemini_tool_parameters(parameters: Mapping[str, object]) -> dict[str, object]:
    """Deduplicate identical long enum lists repeated across anyOf branches in JSON Schema."""
    seen_enum_sigs: set[str] = set()

    def _walk(node: object) -> object:
        if isinstance(node, dict):
            enum_val = node.get("enum")
            if isinstance(enum_val, list) and len(enum_val) > 15:
                sig = hashlib.sha256(
                    json.dumps(enum_val, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                if sig in seen_enum_sigs:
                    return {
                        k: v
                        for k, v in node.items()
                        if k != "enum"
                    } | {"description": "same allowed enum values as declared above"}
                seen_enum_sigs.add(sig)
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    result = _walk(dict(parameters))
    return result if isinstance(result, dict) else dict(parameters)


def _split_gemini_user_cache_prefix(user_text: str) -> tuple[str, str]:
    """Split a cache-ordered JSON user message into (stable_prefix, volatile_tail)."""
    if len(user_text) < 3_000 or not user_text.startswith("{"):
        return "", user_text
    is_inbound = '"expression_capabilities":' in user_text[:400]
    markers = (
        _GEMINI_INBOUND_CACHE_VOLATILE_MARKERS
        if is_inbound
        else _GEMINI_STRUCTURED_CACHE_VOLATILE_MARKERS
    )
    split_pos: int | None = None
    for marker in markers:
        found = user_text.find(marker)
        if found >= 1_024 and (split_pos is None or found < split_pos):
            split_pos = found + 1  # right after the ',' separator
    if split_pos is None or split_pos >= len(user_text) - 32:
        return "", user_text
    return user_text[:split_pos], user_text[split_pos:]


def _normalize_gemini_native_base_url(base_url: str) -> str:
    cleaned = str(base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    for suffix in ("/v1beta", "/v1"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
    return cleaned


def _normalize_gemini_bare_model(model: str) -> str:
    bare = str(model or "").strip()
    for prefix in ("models/", "google/"):
        if bare.startswith(prefix):
            bare = bare[len(prefix) :]
    return bare


def _extract_message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return ""


class GeminiNativeCharacterChatModel(QwenChatModel):
    """Google Gemini native `/v1beta` character model (works with official Google AI Studio
    and Google-native relays such as `GOOGLE_GEMINI_BASE_URL=https://star-token.ljj233.top`).

    Features:
      - Automatic server-side double-layer explicit Context Caching via `POST /v1beta/cachedContents`
        covering BOTH `systemInstruction` AND the stable prefix of `contents` (`user` JSON), with
        sliding `PATCH` TTL renewal, best-effort `DELETE` cleanup on eviction, exact >=4,200-token
        floor gating, and negative caching to avoid HTTP 400 storms.
      - Transport-only mechanical wire slimming for `structured_role` prompts and trailing placement
        of per-call volatile tool schemas so background purposes reuse caches across turns without
        altering canonical `LifeSourceView` or audit hashes.
      - Native `thinkingConfig` (`thinkingBudget=0` for fast low-latency chat when effort is
        `none`/`minimal`, or `thinkingLevel=LOW|MEDIUM|HIGH` when explicitly enabled).
      - JSON-object single-tool carrier (`responseMimeType="application/json"`) plus full
        usage/cached_tokens/reasoning_tokens translation into OpenAI-shaped accounting.
    """

    provider = "gemini"
    supports_strict_tool_choice = False

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        tool_result_carrier: str = "json_object",
        reasoning_effort: str = "none",
        explicit_cache_enabled: bool = True,
        cache_ttl_seconds: int = 900,
        max_completion_tokens: int = 4_096,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage_observer: Callable[[ModelCallUsage], None] | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capacity_gate: ProviderCapacityGate | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        normalized_effort = str(reasoning_effort or "").strip().lower()
        if normalized_effort in {"", "none", "off", "false", "disabled", "minimal"}:
            normalized_effort = ""
        elif normalized_effort not in {"low", "medium", "high"}:
            raise ValueError(f"unsupported Gemini reasoning_effort: {reasoning_effort!r}")
        self._gemini_reasoning_effort = normalized_effort
        self._gemini_origin = _normalize_gemini_native_base_url(base_url)
        self._gemini_bare_model = _normalize_gemini_bare_model(model)
        self._explicit_cache_enabled = bool(explicit_cache_enabled)
        self._cache_ttl_seconds = max(120, int(cache_ttl_seconds))
        self._cached_systems: dict[str, tuple[str, float, int]] = {}
        self._uncacheable_keys: set[str] = set()
        self._cache_lock = asyncio.Lock()
        if circuit_breaker is None and usage_observer is not None:
            circuit_breaker = shared_gemini_circuit_breaker()
        resolved_client = client
        clean_proxy = str(proxy_url or "").strip() or None
        host = (urlsplit(self._gemini_origin).hostname or "").strip().lower()
        if (
            resolved_client is None
            and transport is None
            and clean_proxy
            and host not in {"", "127.0.0.1", "localhost", "::1"}
        ):
            resolved_client = httpx.AsyncClient(
                timeout=45,
                trust_env=False,
                proxy=clean_proxy,
            )
            self._effective_proxy_url: str | None = clean_proxy
        else:
            self._effective_proxy_url = None
        super().__init__(
            api_key,
            self._gemini_origin,
            self._gemini_bare_model,
            max_completion_tokens=max_completion_tokens,
            tool_result_carrier="json_object" if tool_result_carrier in {"auto", "json_object"} else tool_result_carrier,
            presence_penalty=None,
            transport=transport,
            usage_observer=usage_observer,
            circuit_breaker=circuit_breaker,
            capacity_gate=capacity_gate,
            client=resolved_client,
        )
        if self._gemini_reasoning_effort:
            self.thinking_enabled = True
            self.reasoning_effort = self._gemini_reasoning_effort
        else:
            self.thinking_enabled = False
            self.reasoning_effort = ""

    def _completion_url(self, tools=None) -> str:
        return f"{self._gemini_origin}/v1beta/models/{self._gemini_bare_model}:generateContent"

    def _completion_headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def _prepare_rendered_messages(
        self,
        messages: list[dict[str, object]],
        *,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> list[dict[str, object]]:
        copied: list[dict[str, object]] = []
        for msg in messages:
            item = dict(msg)
            if item.get("role") == "user" and isinstance(item.get("content"), str):
                item["content"] = _compact_gemini_structured_user_text(item["content"])
            copied.append(item)
        if tools and self._tool_result_carrier == "json_object":
            if len(tools) != 1 or self._expected_response_tool(tools, tool_choice) is None:
                raise ValueError("Gemini JSON-object tool carrier requires one exact declared schema")
            tool0 = tools[0]
            function = tool0.get("function") if tool0.get("type") == "function" else None
            name = function.get("name") if isinstance(function, Mapping) else None
            parameters = function.get("parameters") if isinstance(function, Mapping) else None
            if not isinstance(name, str) or not name or not isinstance(parameters, Mapping):
                raise ValueError("Gemini JSON-object tool transport requires a valid declared function schema")
            compact_params = _compact_gemini_tool_parameters(parameters)
            schema_contract = json.dumps(
                {
                    "contract": "single-schema-json-object-request.1",
                    "schema_name": name,
                    "response_schema": compact_params,
                    "instruction": (
                        "Use this schema as the response contract instead of the tool carrier. "
                        "Return the matching JSON object itself, without an additional wrapper, "
                        "tool call, fence or explanatory prose. All original evidence and permissions still apply."
                    ),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            is_volatile_schema = (
                len(schema_contract) > 2_000
                or '"@r:' in schema_contract
                or '"s0"' in schema_contract
            )
            if is_volatile_schema:
                return [*copied, {"role": "user", "content": schema_contract}]
            if copied and copied[0].get("role") == "system" and isinstance(copied[0].get("content"), str):
                copied[0] = {**copied[0], "content": f"{copied[0]['content']}\n\n{schema_contract}"}
                return copied
            return [{"role": "system", "content": schema_contract}, *copied]
        return copied

    @staticmethod
    def _split_system_and_contents(
        rendered_messages: Sequence[Mapping[str, object]],
    ) -> tuple[str, list[dict[str, object]]]:
        system_chunks: list[str] = []
        contents: list[dict[str, object]] = []
        for msg in rendered_messages:
            role = str(msg.get("role") or "user").strip().lower()
            txt = _extract_message_text(msg.get("content"))
            if not txt:
                continue
            if role == "system":
                system_chunks.append(txt)
                continue
            gem_role = "model" if role == "assistant" else "user"
            if contents and contents[-1]["role"] == gem_role:
                parts = contents[-1]["parts"]
                if isinstance(parts, list):
                    parts.append({"text": txt})
                    continue
            contents.append({"role": gem_role, "parts": [{"text": txt}]})
        if not contents:
            contents.append({"role": "user", "parts": [{"text": "请继续。"}]})
        return "\n\n".join(system_chunks), contents

    async def _delete_cached_content_best_effort(self, cache_name: str) -> None:
        try:
            await self.client.delete(
                f"{self._gemini_origin}/v1beta/{cache_name}",
                headers=self._completion_headers(),
                timeout=8.0,
            )
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass

    async def _ensure_cached_prefix(
        self,
        system_text: str,
        stable_user_prefix: str = "",
    ) -> tuple[tuple[str, int] | None, str | None]:
        if not self._explicit_cache_enabled:
            return None, None
        est_tokens = _estimate_gemini_tokens(system_text) + _estimate_gemini_tokens(stable_user_prefix)
        if est_tokens < _GEMINI_EXPLICIT_CACHE_MIN_EST_TOKENS:
            return None, None
        cache_key = hashlib.sha256(
            f"{system_text}\x00{stable_user_prefix}".encode("utf-8")
        ).hexdigest()
        if cache_key in self._uncacheable_keys:
            return None, None
        now = monotonic()
        existing = self._cached_systems.get(cache_key)
        if existing is not None and now < existing[1] - 120.0:
            cname, exp_mono, prefix_len = existing
            # Sliding TTL renewal when within last 360s of TTL
            if now >= exp_mono - 360.0:
                try:
                    patch_resp = await self.client.patch(
                        f"{self._gemini_origin}/v1beta/{cname}",
                        headers=self._completion_headers(),
                        json={"ttl": f"{self._cache_ttl_seconds}s"},
                        timeout=8.0,
                    )
                    if patch_resp.status_code == 200:
                        self._cached_systems[cache_key] = (
                            cname,
                            monotonic() + float(self._cache_ttl_seconds),
                            prefix_len,
                        )
                except Exception:  # noqa: BLE001
                    pass
            return (cname, prefix_len), cache_key
        async with self._cache_lock:
            if cache_key in self._uncacheable_keys:
                return None, None
            now = monotonic()
            existing = self._cached_systems.get(cache_key)
            if existing is not None and now < existing[1] - 120.0:
                return (existing[0], existing[2]), cache_key
            body: dict[str, object] = {
                "model": f"models/{self._gemini_bare_model}",
                "ttl": f"{self._cache_ttl_seconds}s",
            }
            if system_text:
                body["systemInstruction"] = {"parts": [{"text": system_text}]}
            if stable_user_prefix:
                body["contents"] = [{"role": "user", "parts": [{"text": stable_user_prefix}]}]
            try:
                resp = await self.client.post(
                    f"{self._gemini_origin}/v1beta/cachedContents",
                    headers=self._completion_headers(),
                    json=body,
                    timeout=15.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    name = data.get("name") if isinstance(data, dict) else None
                    if isinstance(name, str) and name.strip():
                        clean_name = name.strip()
                        prefix_len = len(stable_user_prefix)
                        self._cached_systems[cache_key] = (
                            clean_name,
                            monotonic() + float(self._cache_ttl_seconds),
                            prefix_len,
                        )
                        if len(self._cached_systems) > 6:
                            oldest_key = min(
                                self._cached_systems,
                                key=lambda k: self._cached_systems[k][1],
                            )
                            evicted = self._cached_systems.pop(oldest_key, None)
                            if evicted is not None and evicted[0] != clean_name:
                                await self._delete_cached_content_best_effort(evicted[0])
                        return (clean_name, prefix_len), cache_key
                if resp.status_code == 400:
                    if len(self._uncacheable_keys) >= 64:
                        self._uncacheable_keys.clear()
                    self._uncacheable_keys.add(cache_key)
                logger.warning(
                    "gemini explicit cachedContents creation returned HTTP %s (est_tokens=%d); falling back to inline",
                    resp.status_code,
                    est_tokens,
                )
            except Exception as exc:  # noqa: BLE001 - graceful cache fallback
                logger.warning(
                    "gemini explicit cachedContents creation failed (%s); falling back to inline",
                    type(exc).__name__,
                )
        return None, cache_key

    def request_payload(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> dict[str, object]:
        use_json_object_carrier = bool(tools and self._tool_result_carrier == "json_object")
        rendered_messages = self._prepare_rendered_messages(
            messages, tools=tools, tool_choice=tool_choice
        )
        system_text, contents = self._split_system_and_contents(rendered_messages)
        effective_temp = max(0.0, min(float(temperature), 1.25))
        gen_cfg: dict[str, object] = {
            "temperature": effective_temp,
            "maxOutputTokens": self.max_completion_tokens,
        }
        if json_object or use_json_object_carrier:
            gen_cfg["responseMimeType"] = "application/json"
        if self._gemini_reasoning_effort:
            gen_cfg["thinkingConfig"] = {
                "thinkingLevel": self._gemini_reasoning_effort.upper()
            }
        else:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        active_cache = _GEMINI_ACTIVE_CACHED_CONTENT.get()
        if active_cache:
            cached_name, cached_prefix_len = active_cache
            if (
                cached_prefix_len > 0
                and contents
                and contents[0].get("role") == "user"
                and isinstance(contents[0].get("parts"), list)
                and contents[0]["parts"]
                and isinstance(contents[0]["parts"][0], dict)
                and isinstance(contents[0]["parts"][0].get("text"), str)
                and len(contents[0]["parts"][0]["text"]) >= cached_prefix_len
            ):
                rem = contents[0]["parts"][0]["text"][cached_prefix_len:]
                new_parts = list(contents[0]["parts"])
                if rem:
                    new_parts[0] = {"text": rem}
                else:
                    new_parts.pop(0)
                if new_parts:
                    contents = [{**contents[0], "parts": new_parts}, *contents[1:]]
                else:
                    contents = list(contents[1:]) or [{"role": "user", "parts": [{"text": "请继续。"}]}]
            payload: dict[str, object] = {
                "cachedContent": cached_name,
                "contents": contents,
                "generationConfig": gen_cfg,
            }
            return payload
        payload = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        if system_text:
            payload["systemInstruction"] = {"parts": [{"text": system_text}]}
        return payload

    def _response_usage(self, payload: object) -> dict[str, object]:
        meta = payload.get("usageMetadata") if isinstance(payload, dict) else None
        if not isinstance(meta, dict):
            return {}
        prompt_tokens = int(meta.get("promptTokenCount") or 0)
        cand_tokens = int(meta.get("candidatesTokenCount") or 0)
        thought_tokens = int(meta.get("thoughtsTokenCount") or 0)
        cached_tokens = int(meta.get("cachedContentTokenCount") or 0)
        total_tokens = int(
            meta.get("totalTokenCount") or (prompt_tokens + cand_tokens + thought_tokens)
        )
        usage: dict[str, object] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": cand_tokens + thought_tokens,
            "total_tokens": total_tokens,
        }
        if cached_tokens > 0:
            usage["prompt_tokens_details"] = {"cached_tokens": cached_tokens}
        if thought_tokens > 0:
            usage["completion_tokens_details"] = {"reasoning_tokens": thought_tokens}
        return usage

    def _response_message(self, payload: object) -> dict[str, object]:
        candidates = payload.get("candidates") if isinstance(payload, dict) else None
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("gemini response candidates must be a non-empty list")
        cand0 = candidates[0] if isinstance(candidates[0], dict) else {}
        content_obj = cand0.get("content") if isinstance(cand0.get("content"), dict) else {}
        parts = content_obj.get("parts") if isinstance(content_obj.get("parts"), list) else []
        text_chunks: list[str] = []
        for part in parts:
            if not isinstance(part, dict) or part.get("thought") is True:
                continue
            txt = part.get("text")
            if isinstance(txt, str):
                text_chunks.append(txt)
        raw_text = "".join(text_chunks).strip()
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text, flags=re.IGNORECASE)
            raw_text = re.sub(r"\s*```$", "", raw_text).strip()
        raw_finish = str(cand0.get("finishReason") or "").strip().upper()
        norm_finish = (
            "stop"
            if raw_finish == "STOP"
            else "length"
            if raw_finish == "MAX_TOKENS"
            else raw_finish.lower() or None
        )
        return {
            "role": "assistant",
            "content": raw_text,
            "native_stop_reason": norm_finish,
        }

    def _response_tool_content(self, message, *, tools, tool_choice, expected_tool_name):
        raw = super()._response_tool_content(
            message,
            tools=tools,
            tool_choice=tool_choice,
            expected_tool_name=expected_tool_name,
        )
        if (
            self._tool_result_carrier != "json_object"
            or tool_choice == "auto"
            or not tools
            or len(tools) != 1
        ):
            return raw
        tool0 = tools[0] if isinstance(tools[0], dict) else {}
        fn = tool0.get("function") if isinstance(tool0.get("function"), dict) else {}
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        if not ({"result_kind", "payload_json"} <= set(props)):
            return raw
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw
        if not isinstance(parsed, dict) or "result_kind" in parsed or "payload_json" in parsed:
            return raw
        has_messages = "messages" in parsed
        has_recall = "recall_request" in parsed and "private_turn_state" in parsed
        if has_messages and not has_recall:
            return json.dumps(
                {"result_kind": "decision", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if has_recall and not has_messages:
            return json.dumps(
                {"result_kind": "recall", "payload_json": raw},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        return raw

    async def _complete(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float,
        json_object: bool,
        include_usage: bool = False,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str | tuple[str, dict[str, object]]:
        rendered = self._prepare_rendered_messages(
            messages, tools=tools, tool_choice=tool_choice
        )
        system_text, contents = self._split_system_and_contents(rendered)
        stable_user_prefix = ""
        if (
            contents
            and contents[0].get("role") == "user"
            and isinstance(contents[0].get("parts"), list)
            and contents[0]["parts"]
            and isinstance(contents[0]["parts"][0], dict)
            and isinstance(contents[0]["parts"][0].get("text"), str)
        ):
            stable_user_prefix, _ = _split_gemini_user_cache_prefix(
                contents[0]["parts"][0]["text"]
            )
        cached_entry, cache_key = await self._ensure_cached_prefix(
            system_text, stable_user_prefix
        )
        token = _GEMINI_ACTIVE_CACHED_CONTENT.set(cached_entry)
        try:
            return await super()._complete(
                messages,
                temperature=temperature,
                json_object=json_object,
                include_usage=include_usage,
                tools=tools,
                tool_choice=tool_choice,
            )
        except httpx.HTTPStatusError as exc:
            err_body = str(exc).lower()
            if (
                cached_entry
                and exc.response is not None
                and exc.response.status_code in {400, 404}
                and ("cachedcontent" in err_body or "cached" in err_body or "not found" in err_body)
            ):
                if cache_key:
                    self._cached_systems.pop(cache_key, None)
                _GEMINI_ACTIVE_CACHED_CONTENT.reset(token)
                token = _GEMINI_ACTIVE_CACHED_CONTENT.set(None)
                return await super()._complete(
                    messages,
                    temperature=temperature,
                    json_object=json_object,
                    include_usage=include_usage,
                    tools=tools,
                    tool_choice=tool_choice,
                )
            raise
        finally:
            _GEMINI_ACTIVE_CACHED_CONTENT.reset(token)

    async def complete_json_stream_with_usage(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float = 0.8,
        on_text_delta: Callable[[str], object] | None = None,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> tuple[str, dict[str, object] | None]:
        content, provenance = await self.complete_json_with_usage(
            messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
        )
        if callable(on_text_delta) and content:
            maybe = on_text_delta(content)
            if inspect.isawaitable(maybe):
                await maybe
        return content, provenance


class FailoverChatModel:
    provider = "deepseek+openai"
    @property
    def reports_exact_request_emission(self) -> bool:
        return all(
            bool(getattr(model, "reports_exact_request_emission", False))
            for model in (self.primary, self.fallback)
        )
    def __init__(
        self,
        *,
        primary: ChatModel,
        fallback: ChatModel,
        implicit_failover: bool = True,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.implicit_failover = implicit_failover
        self.model = f"{getattr(primary, 'model', type(primary).__name__)}->{getattr(fallback, 'model', type(fallback).__name__)}"
        self.last_provider = str(getattr(primary, "provider", "primary"))
        self.last_model = str(getattr(primary, "model", type(primary).__name__))
        self.last_attempt_used_fallback = False
        self.last_fallback_used_at: float | None = None
    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
        return await self._complete(messages, temperature=temperature, json_object=False)
    async def complete_json(
        self, messages: list[dict[str, str]], *, temperature: float = 0.8
    ) -> str:
        return await self._complete(messages, temperature=temperature, json_object=True)
    @property
    def complete_with_usage(
        self,
    ) -> Callable[..., Awaitable[tuple[str, object]]]:
        if not all(
            callable(getattr(model, "complete_with_usage", None))
            for model in (self.primary, self.fallback)
        ):
            raise AttributeError("failover route does not have end-to-end metering")
        return self._complete_with_usage
    @property
    def complete_json_with_usage(
        self,
    ) -> Callable[..., Awaitable[tuple[str, object]]]:
        if not all(
            callable(getattr(model, "complete_json_with_usage", None))
            for model in (self.primary, self.fallback)
        ):
            raise AttributeError("failover JSON route does not have end-to-end metering")
        return self._complete_json_with_usage
    @property
    def complete_json_stream_with_usage(
        self,
    ) -> Callable[..., Awaitable[tuple[str, object]]]:
        primary_stream = getattr(self.primary, "complete_json_stream_with_usage", None)
        if not callable(primary_stream):
            raise AttributeError("primary route does not support JSON streaming")
        if self.implicit_failover and not callable(
            getattr(self.fallback, "complete_json_stream_with_usage", None)
        ):
            raise AttributeError("failover route does not have end-to-end JSON streaming")
        return self._complete_json_stream_with_usage
    async def _complete_json_stream_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        on_text_delta: Callable[[str], object] | None = None,
    ) -> tuple[str, object]:
        if self.implicit_failover:
            raise RuntimeError("streaming requires deliberation-owned failover")
        method = getattr(self.primary, "complete_json_stream_with_usage")
        result = await method(
            messages,
            temperature=temperature,
            on_text_delta=on_text_delta,
        )
        self.last_provider = str(getattr(self.primary, "provider", "primary"))
        self.last_model = str(getattr(self.primary, "model", type(self.primary).__name__))
        self.last_attempt_used_fallback = False
        return result
    async def _complete_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
    ) -> tuple[str, object]:
        return await self._complete_metered(
            messages,
            temperature=temperature,
            json_object=False,
        )
    async def _complete_json_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
    ) -> tuple[str, object]:
        return await self._complete_metered(
            messages,
            temperature=temperature,
            json_object=True,
        )
    async def _complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        json_object: bool,
    ) -> str:
        self.last_attempt_used_fallback = False
        try:
            result = await self._call(
                self.primary,
                messages,
                temperature=temperature,
                json_object=json_object,
            )
        except Exception as exc:
            if not self.implicit_failover or not _is_failover_eligible_provider_failure(exc):
                raise
            self.last_attempt_used_fallback = True
            self.last_fallback_used_at = monotonic()
            self.last_provider = str(getattr(self.fallback, "provider", "fallback"))
            self.last_model = str(getattr(self.fallback, "model", type(self.fallback).__name__))
            result = await self._call(
                self.fallback,
                messages,
                temperature=temperature,
                json_object=json_object,
            )
            return result
        self.last_provider = str(getattr(self.primary, "provider", "primary"))
        self.last_model = str(getattr(self.primary, "model", type(self.primary).__name__))
        return result
    async def _complete_metered(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        json_object: bool,
    ) -> tuple[str, object]:
        self.last_attempt_used_fallback = False
        try:
            result = await self._call_metered(
                self.primary,
                messages,
                temperature=temperature,
                json_object=json_object,
            )
        except Exception as exc:
            if not self.implicit_failover or not _is_failover_eligible_provider_failure(exc):
                raise
            self.last_attempt_used_fallback = True
            self.last_fallback_used_at = monotonic()
            self.last_provider = str(getattr(self.fallback, "provider", "fallback"))
            self.last_model = str(getattr(self.fallback, "model", type(self.fallback).__name__))
            return await self._call_metered(
                self.fallback,
                messages,
                temperature=temperature,
                json_object=json_object,
            )
        self.last_provider = str(getattr(self.primary, "provider", "primary"))
        self.last_model = str(getattr(self.primary, "model", type(self.primary).__name__))
        return result
    @staticmethod
    async def _call(
        model: ChatModel,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        json_object: bool,
    ) -> str:
        complete_json = getattr(model, "complete_json", None)
        if json_object and callable(complete_json):
            return await complete_json(messages, temperature=temperature)
        return await model.complete(messages, temperature=temperature)
    @staticmethod
    async def _call_metered(
        model: ChatModel,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        json_object: bool,
    ) -> tuple[str, object]:
        method_name = "complete_json_with_usage" if json_object else "complete_with_usage"
        complete = getattr(model, method_name, None)
        if not callable(complete):
            raise TypeError(f"{method_name} is unavailable")
        result = await complete(messages, temperature=temperature)
        if not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[0], str):
            raise ValueError("metered provider result must be (text, usage)")
        return result
    async def aclose(self) -> None:
        for model in (self.primary, self.fallback):
            close = getattr(model, "aclose", None)
            if callable(close):
                await close()
def _failed_call_billing_state(
    usage: dict[str, object], *, request_emitted: bool, error: BaseException,
) -> str:
    if _provider_usage_complete(usage):
        return "known"
    if not request_emitted:
        return "not_billed"
    if (
        isinstance(error, httpx.HTTPStatusError)
        and error.response.status_code not in {408, 429}
        and error.response.status_code < 500
    ):
        return "not_billed"
    return "unknown"
def _provider_usage_complete(usage: dict[str, object]) -> bool:
    return usage.get("_usage_final", True) is True and all(
        isinstance(usage.get(key), int)
        and not isinstance(usage.get(key), bool)
        and int(usage[key]) >= 0
        for key in ("prompt_tokens", "completion_tokens")
    )
def _model_usage_token_counts(usage: dict[str, object]) -> dict[str, int | None]:
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, dict) else {}
    prompt_details = usage.get("prompt_tokens_details")
    prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
    prompt_tokens = _usage_int(usage, "prompt_tokens")
    cache_hit_tokens = _usage_int(usage, "prompt_cache_hit_tokens")
    if cache_hit_tokens == 0:
        cache_hit_tokens = _usage_int(prompt_details, "cached_tokens")
    cache_miss_tokens = _usage_int(usage, "prompt_cache_miss_tokens")
    if cache_miss_tokens == 0 and cache_hit_tokens > 0 and prompt_tokens >= cache_hit_tokens:
        cache_miss_tokens = prompt_tokens - cache_hit_tokens
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": _usage_int(usage, "completion_tokens"),
        "reasoning_tokens": _usage_int(details, "reasoning_tokens"),
        "cache_hit_tokens": cache_hit_tokens,
        "cache_miss_tokens": cache_miss_tokens,
        "total_tokens": _usage_int(usage, "total_tokens"),
        "uncached_input_tokens": (
            usage["uncached_input_tokens"] if type(usage.get("uncached_input_tokens")) is int else None
        ),
        "cache_creation_tokens": (
            usage["cache_creation_tokens"] if type(usage.get("cache_creation_tokens")) is int else None
        ),
    }
def _usage_int(source: dict[str, object], key: str) -> int:
    value = source.get(key, 0)
    return max(0, int(value)) if isinstance(value, (int, float)) else 0
def _forced_tool_name(tool_choice: object | None) -> str | None:
    if not isinstance(tool_choice, dict):
        return None
    function = tool_choice.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    return name if isinstance(name, str) and name else None
def _expected_tool_name(
    tools: list[dict[str, object]] | None,
    tool_choice: object | None,
) -> str | None:
    forced_name = _forced_tool_name(tool_choice)
    if tool_choice != "auto":
        if forced_name is not None and tools and len(tools) == 1:
            function = tools[0].get("function")
            if not isinstance(function, dict) or function.get("name") != forced_name:
                raise ValueError("forced tool identity must match the declared function")
        return forced_name
    if not tools or len(tools) != 1:
        raise ValueError("single-tool auto requires exactly one declared function")
    tool = tools[0]
    function = tool.get("function") if isinstance(tool, dict) else None
    name = function.get("name") if isinstance(function, dict) else None
    if (
        not isinstance(tool, dict)
        or tool.get("type") != "function"
        or not isinstance(name, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) is None
    ):
        raise ValueError("single-tool auto requires a valid declared function name")
    return name
def _arguments_content(
    calls: object,
    *,
    expected_tool_name: str | None = None,
) -> str | None:
    if not isinstance(calls, list) or not calls:
        return None
    if len(calls) != 1:
        raise ValueError("model response must contain exactly one tool call")
    first = calls[0]
    if not isinstance(first, dict):
        return None
    function = first.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    if expected_tool_name is not None and name != expected_tool_name:
        raise ProviderToolIdentityError(expected_name=expected_tool_name, returned_name=name,
                                        arguments=function.get("arguments"))
    arguments = function.get("arguments")
    if not isinstance(arguments, str) or not arguments.strip():
        return None
    return arguments
def _provider_usage_int(source: dict[str, object], key: str) -> int:
    value = source.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"provider usage {key} must be a non-negative integer")
    return value
class ProviderToolIdentityError(ValueError):
    def __init__(self, *, expected_name, returned_name, arguments):
        super().__init__("model response used an unexpected tool identity")
        self.expected_name = expected_name
        self.returned_name = returned_name
        self.arguments = arguments if isinstance(arguments, str) and len(arguments.encode()) <= 131072 else None
def _optional_provider_usage_int(source: dict[str, object], key: str) -> int:
    if key not in source:
        return 0
    return _provider_usage_int(source, key)
def _canonical_digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
class FakeCompanionModel:
    supports_required_tool_choice = True
    def __init__(self):
        self.calls: list[list[dict[str, str]]] = []
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str:
        if tools is None and tool_choice is None:
            return await self.complete(messages, temperature=temperature)
        if not isinstance(tools, list) or len(tools) != 1:
            raise ValueError("fake provider requires exactly one supported named tool")
        function = tools[0].get("function")
        if not isinstance(function, dict):
            raise ValueError("fake provider tool function is missing")
        name = function.get("name")
        if tool_choice != {"type": "function", "function": {"name": name}}:
            raise ValueError("fake provider requires the exact named tool choice")
        if name in {
            "character_role_activity_lifecycle_choice_v1",
            "character_role_activity_lifecycle_choice_v2",
            "character_role_activity_lifecycle_choice_v3",
            "character_role_activity_lifecycle_choice_v4",
        }:
            self.calls.append(messages)
            material = json.loads(messages[-1]["content"])
            capability = material["capability_manifest"]
            refs = capability["source_refs"]
            return json.dumps(
                {
                    "status": "decision",
                    "summary": "Offline activity fixture chooses no_op.",
                    "attended_source_refs": refs,
                    "recall_query": None,
                    "proposals": [],
                    "decision": {"source_refs": refs, "payload": {"decision": "no_op"}},
                },
                ensure_ascii=False,
            )
        atomic_names = {
            "character_inbound_initial_v1",
            "character_inbound_after_recall_v1",
            "character_inbound_final_atomic_v1",
        }
        stream_names = {
            "character_inbound_initial_stream_v1",
            "character_inbound_after_recall_stream_v1",
            "character_inbound_final_stream_v1",
        }
        if name not in atomic_names | stream_names:
            raise ValueError(f"fake provider does not implement tool {name!r}")
        raw = await self.complete(messages, temperature=temperature)
        value = json.loads(raw)
        value["appraisal_draft"]["affect"] = "no_change"
        if name in atomic_names:
            return json.dumps({"result_kind": "decision", **value}, ensure_ascii=False)
        expression = value["expression_draft"]
        beats = expression.pop("beats")
        return json.dumps(
            {
                "result_kind": "decision",
                "protocol": "character-interior-events.1",
                "appraisal_draft": value["appraisal_draft"],
                "events": [
                    {"type": "head", **expression, "beat": beats[0]},
                    *[{"type": "beat", "beat": beat, "world_claims": []} for beat in beats[1:]],
                    {"type": "end"},
                ],
            },
            ensure_ascii=False,
        )
    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
        self.calls.append(messages)
        joined = "\n".join(message["content"] for message in messages)
        if messages and messages[0].get("role") == "system" and messages[0]["content"].startswith(
            "You maintain the long-term user-fact memory of a companion character"
        ):
            packet = json.loads(messages[1]["content"])
            if isinstance(packet.get("observations"), list):
                return json.dumps({"decisions": [
                    {"observation_id": item["observation_id"], "result": {"retain": False}}
                    for item in packet["observations"]
                ]})
            if "observation_id" in packet:
                return '{"retain":false}'
            raise ValueError("fake FactDraft input shape is unsupported")
        if (
            "one simultaneous cognition pass" in joined
            and "appraisal_draft" in joined
            and "expression_draft" in joined
        ):
            return json.dumps(
                {
                    "appraisal_draft": {
                        "appraise": False,
                        "brief_rationale": "Fake simulator leaves this as an ordinary interaction.",
                        "behavior_tendency": "observe",
                        "stance": "open",
                        "display_strategy": "natural",
                        "confidence": 3000,
                    },
                    "expression_draft": {
                        "private_turn_state": {
                            "inner_state_summary": (
                                "The current message feels like an ordinary invitation "
                                "to stay present."
                            ),
                            "attended_source_refs": [],
                        },
                        "timing_choice": "now",
                        "beats": [{"modality": "text", "text": "我在，刚刚这句我有接到。"}],
                        "cadence": "conversational",
                        "stance": "open",
                        "brief_rationale": "Fake World v2 expression for an end-to-end turn.",
                        "confidence": 6000,
                        "world_claims": [],
                    },
                },
                ensure_ascii=False,
            )
        if "AffectDraft" in joined:
            return json.dumps(
                {
                    "affect": "no_change",
                    "brief_rationale": "Fake simulator does not persist a new affect episode for this ordinary turn.",
                    "behavior_tendency": "observe",
                    "stance": "wait",
                    "display_strategy": "withhold",
                    "confidence": 3000,
                },
                ensure_ascii=False,
            )
        if "AppraisalDraft" in joined:
            return json.dumps(
                {
                    "appraise": False,
                    "brief_rationale": "Fake simulator leaves ordinary interaction without a durable appraisal.",
                    "behavior_tendency": "observe",
                    "stance": "wait",
                    "display_strategy": "withhold",
                    "confidence": 3000,
                },
                ensure_ascii=False,
            )
        if "Choose exactly one offered opaque candidate_result_ref" in joined:
            try:
                candidates = json.loads(messages[-1]["content"])["candidates"]
                candidate_ref = candidates[0]["candidate_result_ref"]
            except (IndexError, KeyError, TypeError, json.JSONDecodeError):
                return "{}"
            return json.dumps({"candidate_result_ref": candidate_ref}, ensure_ascii=False)
        if "Choose at most one offered opaque opening token" in joined:
            try:
                openings = json.loads(messages[-1]["content"])["openings"]
                opening_token = openings[0]["opening_token"]
            except (IndexError, KeyError, TypeError, json.JSONDecodeError):
                return '{"decision":"no_op"}'
            return json.dumps(
                {"decision": "select", "opening_token": opening_token}, ensure_ascii=False
            )
        if "Audit only factual source closure" in joined:
            return json.dumps(
                {
                    "ci": [],
                    "v": [],
                    "p": [],
                    "r": "Fake simulator accepts its source-free fixture reply.",
                },
                ensure_ascii=False,
            )
        if (
            "Return a ReplyDraft" in joined
            or "Return an ExpressionDraft" in joined
            or "raw JSON ExpressionDraft" in joined
        ):
            return json.dumps(
                {
                    "private_turn_state": {
                        "inner_state_summary": (
                            "The current message feels like an ordinary invitation to stay present."
                        ),
                        "attended_source_refs": [],
                    },
                    "timing_choice": "now",
                    "beats": [{"modality": "text", "text": "我在，刚刚这句我有接到。"}],
                    "cadence": "conversational",
                    "stance": "open",
                    "brief_rationale": "Fake World v2 draft for an end-to-end simulator turn.",
                    "confidence": 6000,
                    "world_claims": [],
                },
                ensure_ascii=False,
            )
        if "严格的虚拟世界事实审计器" in joined:
            return json.dumps(
                {"supported": True, "unsupported_spans": [], "reason": "fake audit pass"},
                ensure_ascii=False,
            )
        if "聊天余波" in joined and "WorldReplyJSON" in joined:
            return json.dumps(
                {
                    "reply_text": "想再补一句。",
                    "mentioned_event_ids": [],
                    "proposed_action_ids": [],
                },
                ensure_ascii=False,
            )
        if "WorldReplyJSON" in joined:
            return json.dumps(
                {
                    "reply_text": "刚看到，我在。",
                    "mentioned_event_ids": [],
                    "proposed_action_ids": [],
                },
                ensure_ascii=False,
            )
        if "Return strict JSON" in joined:
            return json.dumps(
                {
                    "private_thought": "他刚刚隔了一会儿才回来，我有点想贴近一点，但不想显得太黏。",
                    "should_send": True,
                    "platform": "qq",
                    "message_type": "text",
                    "message": "你回来了呀。我刚刚有一点点在等你。",
                    "sticker_category": None,
                    "cooldown_minutes": 45,
                },
                ensure_ascii=False,
            )
        return "刚刚是不是忙完了？我在呢。"
    async def complete_json_stream_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        on_text_delta: Callable[[str], None] | None = None,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> tuple[str, dict[str, object]]:
        raw = await self.complete_json(
            messages, temperature=temperature, tools=tools, tool_choice=tool_choice
        )
        if on_text_delta is not None:
            on_text_delta(raw)
        material: dict[str, object] = {
            "usage_contract": "model-usage.1",
            "route_class": "chat",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "token_provenance": "offline_estimated",
            "transport": "offline_fixture",
            "provider": "fake-companion",
            "provider_usage_ref": "usage:fake-companion:stream",
        }
        material["provider_usage_hash"] = hashlib.sha256(
            json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return raw, material
