from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import time
from typing import Awaitable, Callable, Literal, Mapping, Protocol
from .dashboard_home_snapshot import DashboardHomeSnapshot, DashboardRuntimeObservation
from .dashboard_projection_adapter import DashboardPublicProjectionDTO, DashboardRoomProjectionDTO
from .production_turn_application import WorldV2TurnApplication
from .production_latency_trace import ProductionLatencySample
from .replay_evidence import ReplayEvidence
from .schemas import ProjectionRequest
_LOG = logging.getLogger(__name__)
def _require_nonempty(**values: str) -> None:
    missing = tuple(name for name, value in values.items() if not value)
    if missing:
        raise ValueError(f"platform host fields must not be empty: {', '.join(missing)}")
def _require_aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
@dataclass(frozen=True, slots=True)
class PlatformInbound:
    platform: str
    platform_user_id: str
    platform_message_id: str
    text: str | None
    observed_at: datetime
    trace_id: str
    attachment_refs: tuple[str, ...] = ()
    coalescing_metadata: Mapping[str, object] | None = None
    def __post_init__(self) -> None:
        _require_nonempty(
            platform=self.platform,
            platform_user_id=self.platform_user_id,
            platform_message_id=self.platform_message_id,
            trace_id=self.trace_id,
        )
        if self.text == "":
            raise ValueError("text must not be empty when supplied")
        if any(not ref for ref in self.attachment_refs):
            raise ValueError("attachment_refs must not contain an empty ref")
        metadata = dict(self.coalescing_metadata or {})
        try:
            json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("coalescing_metadata must be JSON-serializable") from exc
        if self.text is None and not self.attachment_refs and not metadata:
            raise ValueError("inbound must carry text, an attachment, or coalescing metadata")
        object.__setattr__(self, "attachment_refs", tuple(self.attachment_refs))
        object.__setattr__(self, "coalescing_metadata", metadata)
        _require_aware("observed_at", self.observed_at)
@dataclass(frozen=True, slots=True)
class PlatformClockTick:
    tick_id: str
    logical_time_from: datetime
    logical_time_to: datetime
    observed_at: datetime
    trace_id: str
    causation_id: str
    correlation_id: str
    reason: str
    policy_version: str | None = None
    policy_digest: str | None = None
    run_life_ecology: bool = True
    def __post_init__(self) -> None:
        _require_nonempty(
            tick_id=self.tick_id,
            trace_id=self.trace_id,
            causation_id=self.causation_id,
            correlation_id=self.correlation_id,
            reason=self.reason,
        )
        for name, value in (
            ("logical_time_from", self.logical_time_from),
            ("logical_time_to", self.logical_time_to),
            ("observed_at", self.observed_at),
        ):
            _require_aware(name, value)
        if self.logical_time_to <= self.logical_time_from:
            raise ValueError("logical_time_to must be after logical_time_from")
        if (self.policy_version is None) != (self.policy_digest is None):
            raise ValueError("clock policy version and digest must be supplied together")
class PlatformInboundTransport(Protocol):
    async def receive(self) -> PlatformInbound | None: ...
class ProviderAcceptedReconciliationGate(Protocol):
    async def try_acquire_reconciliation(self) -> bool: ...
    async def release_reconciliation(self) -> None: ...
@dataclass(frozen=True, slots=True)
class PlatformReceipt:
    source: str
    source_event_id: str
    action_id: str
    idempotency_key: str
    status: Literal[
        "provider_accepted", "delivered", "failed", "cancelled", "expired", "unknown"
    ]
    provider_ref: str
    observed_at: datetime
    trace_id: str
    causation_id: str
    correlation_id: str
    raw_payload_hash: str
    kind: Literal[
        "provider_ack",
        "execution_receipt",
        "tool_result",
        "media_result",
        "reconciliation_result",
    ] = "execution_receipt"
    artifact_refs: tuple[str, ...] = ()
    cost_actual: int = 0
    error_class: str | None = None
    retryability: Literal["retryable", "not_retryable", "unknown"] | None = None
    def __post_init__(self) -> None:
        _require_nonempty(
            source=self.source,
            source_event_id=self.source_event_id,
            action_id=self.action_id,
            idempotency_key=self.idempotency_key,
            status=self.status,
            provider_ref=self.provider_ref,
            trace_id=self.trace_id,
            causation_id=self.causation_id,
            correlation_id=self.correlation_id,
            raw_payload_hash=self.raw_payload_hash,
        )
        _require_aware("observed_at", self.observed_at)
        if self.cost_actual < 0:
            raise ValueError("cost_actual must not be negative")
        if any(not ref for ref in self.artifact_refs):
            raise ValueError("artifact_refs must not contain an empty ref")
        object.__setattr__(self, "artifact_refs", tuple(self.artifact_refs))
class PlatformReceiptTransport(Protocol):
    async def receive_receipt(self) -> PlatformReceipt | None: ...
@dataclass(frozen=True, slots=True)
class PlatformScheduledDrainResult:
    action_statuses: tuple[str, ...] = ()
    background_statuses: tuple[str, ...] = ()
    action_units_used: int = 0
    background_units_used: int = 0
class DashboardProjectionCapture(Protocol):
    def capture(self, request: ProjectionRequest) -> DashboardRoomProjectionDTO: ...
class DashboardPublicProjectionCapture(Protocol):
    def capture(self, request: ProjectionRequest) -> DashboardPublicProjectionDTO: ...
_MEDIA_CANDIDATE_EXPIRY_INTERVAL_SECONDS = 300.0
_MEDIA_CANDIDATE_EXPIRY_RETRY_BACKOFF_SECONDS = 30.0
class WorldV2PlatformHost:
    def __init__(
        self,
        *,
        application: WorldV2TurnApplication,
        dashboard_capture: DashboardProjectionCapture | None = None,
        dashboard_public_capture: DashboardPublicProjectionCapture | None = None,
        media_expiry_min_interval_seconds: float = _MEDIA_CANDIDATE_EXPIRY_INTERVAL_SECONDS,
    ) -> None:
        self._application = application
        self._dashboard_capture = dashboard_capture
        self._dashboard_public_capture = dashboard_public_capture
        self._media_expiry_min_interval_seconds = max(0.0, float(media_expiry_min_interval_seconds))
        self._last_media_expiry_monotonic: float | None = None
    async def inbound(self, message: PlatformInbound):
        return await self.respond(message)
    def set_background_commit_priority_gate(self, gate) -> None:
        install = getattr(self._application, "set_background_commit_priority_gate", None)
        if callable(install):
            install(gate)
    async def respond(self, message: PlatformInbound):
        return await self._application.inbound(
            platform=message.platform,
            platform_user_id=message.platform_user_id,
            platform_message_id=message.platform_message_id,
            text=message.text,
            observed_at=message.observed_at,
            trace_id=message.trace_id,
            attachment_refs=message.attachment_refs,
            coalescing_metadata=message.coalescing_metadata,
        )
    async def cancel_superseded_expression_streams(
        self, current_trigger_ref: str
    ) -> None:
        await self._application.cancel_superseded_expression_streams(
            current_trigger_ref
        )
    def interrupt_inflight_expression_generation(
        self,
        *,
        reason_ref: str | None = None,
        exclude_trigger_ref: str | None = None,
    ) -> int:
        interrupt = getattr(
            self._application, "interrupt_inflight_expression_generation", None
        )
        if not callable(interrupt):
            return 0
        return int(
            interrupt(
                reason_ref=reason_ref,
                exclude_trigger_ref=exclude_trigger_ref,
            )
        )
    async def delivered_text_character_count(self, action_id: str) -> int | None:
        return await self._application.delivered_text_character_count(action_id)
    def memory_runtime_profile(self):
        return self._application.memory_runtime_profile()
    async def initialize_prehistory_once(self, *, allow_model_call: bool = False, batch_size: int = 1, mode: str | None = None):
        return await self._application.initialize_prehistory_once(
            allow_model_call=allow_model_call, batch_size=batch_size, mode=mode,
        )
    def dashboard_character_interior_health(self) -> dict[str, object]:
        return self._application.dashboard_character_interior_health()
    def dashboard_expression_episode_health(self) -> dict[str, object]:
        return self._application.dashboard_expression_episode_health()
    def dashboard_semantic_recall_health(self) -> dict[str, object]:
        return self._application.dashboard_semantic_recall_health()
    async def dashboard_home_snapshot(
        self,
        runtime_observation: DashboardRuntimeObservation | None = None,
        *, week=None, page=None,
    ) -> DashboardHomeSnapshot:
        return await self._application.dashboard_home_snapshot(runtime_observation, **({"week": week} if week is not None else {}), **({"page": page} if page is not None else {}))
    async def media_request_for_actions(self, action_ids: tuple[str, ...]) -> bool:
        return await self._application.media_request_for_actions(action_ids)
    async def tick(self, tick: PlatformClockTick):
        return await self._application.tick(
            tick_id=tick.tick_id,
            logical_time_from=tick.logical_time_from,
            logical_time_to=tick.logical_time_to,
            observed_at=tick.observed_at,
            trace_id=tick.trace_id,
            causation_id=tick.causation_id,
            correlation_id=tick.correlation_id,
            reason=tick.reason,
            policy_version=tick.policy_version,
            policy_digest=tick.policy_digest,
            run_life_ecology=tick.run_life_ecology,
        )
    async def advance_life_ecology_once(
        self,
        *,
        wake_event_ref: str,
        trace_id: str,
        correlation_id: str,
    ):
        return await self._application.advance_life_ecology_once(
            wake_event_ref=wake_event_ref,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
    async def receipt(self, receipt: PlatformReceipt):
        return await self._application.receipt(
            source=receipt.source,
            source_event_id=receipt.source_event_id,
            action_id=receipt.action_id,
            idempotency_key=receipt.idempotency_key,
            status=receipt.status,
            provider_ref=receipt.provider_ref,
            observed_at=receipt.observed_at,
            trace_id=receipt.trace_id,
            causation_id=receipt.causation_id,
            correlation_id=receipt.correlation_id,
            raw_payload_hash=receipt.raw_payload_hash,
            kind=receipt.kind,
            artifact_refs=receipt.artifact_refs,
            cost_actual=receipt.cost_actual,
            error_class=receipt.error_class,
            retryability=receipt.retryability,
        )
    async def drain_inbound_once(self, transport: PlatformInboundTransport):
        message = await transport.receive()
        if message is None:
            return None
        return await self.inbound(message)
    async def drain_receipts_once(self, transport: PlatformReceiptTransport):
        receipt = await transport.receive_receipt()
        if receipt is None:
            return None
        return await self.receipt(receipt)
    async def drain_actions_once(self):
        return await self._application.drain_actions_once()
    async def drain_actions_once_gated(
        self,
        *,
        provider_accepted_reconciliation_gate: ProviderAcceptedReconciliationGate,
    ):
        return await self._application.drain_actions_once(
            provider_accepted_reconciliation_gate=(
                provider_accepted_reconciliation_gate
            )
        )
    async def drain_action(self, action_id: str):
        return await self._application.drain_action(action_id)
    async def action_due_projection(self):
        return await self._application.action_due_projection()
    async def micro_followup_wake_dues(
        self, *, at_logical_time: datetime | None = None
    ):
        reader = getattr(self._application, "micro_followup_wake_dues", None)
        if not callable(reader):
            return ()
        return await reader(at_logical_time=at_logical_time)
    async def micro_followup_next_due(
        self, *, at_logical_time: datetime | None = None
    ) -> datetime | None:
        reader = getattr(self._application, "micro_followup_next_due", None)
        if not callable(reader):
            return None
        return await reader(at_logical_time=at_logical_time)
    async def life_ecology_next_due(self):
        reader = getattr(self._application, "life_ecology_next_due", None)
        if not callable(reader):
            return None
        return await reader()
    async def social_initiative_next_due(self):
        reader = getattr(self._application, "social_initiative_next_due", None)
        if not callable(reader):
            return None
        return await reader()
    async def world_stimulus_retry_next_due(self):
        reader = getattr(self._application, "world_stimulus_retry_next_due", None)
        return await reader() if callable(reader) else None
    async def memory_consolidation_next_due(self):
        reader = getattr(self._application, "memory_consolidation_next_due", None)
        return await reader() if callable(reader) else None
    async def private_impression_next_due(self):
        reader = getattr(self._application, "private_impression_next_due", None)
        if not callable(reader):
            return None
        return await reader()
    def export_replay_evidence(self) -> ReplayEvidence:
        return self._application.export_replay_evidence()
    async def drain_media_results_once(self, *, logical_time: datetime) -> str | None:
        return await self._application.drain_media_results_once(logical_time=logical_time)
    async def drain_media_continuation_once(
        self, *, logical_time: datetime, trace_id: str, correlation_id: str,
    ) -> str | None:
        drain = getattr(self._application, "drain_media_continuation_once", None)
        if drain is None:
            return None
        return await drain(
            logical_time=logical_time, trace_id=trace_id, correlation_id=correlation_id,
        )
    async def drain_media_planning_once(self):
        return await self._application.drain_media_planning_once()
    async def drain_media_preview_once(self, *, trace_id: str, correlation_id: str):
        return await self._application.drain_media_preview_once(
            trace_id=trace_id, correlation_id=correlation_id,
        )
    async def drain_background_once(self):
        return await self._application.drain_background_once()
    def media_preview_operator(self):
        return self._application.media_preview_operator()
    async def drain_media_auto_delivery_once(self, *, trace_id: str, correlation_id: str):
        drain = getattr(self._application, "drain_media_auto_delivery_once", None)
        if drain is None:
            return None
        return await drain(trace_id=trace_id, correlation_id=correlation_id)
    async def expire_media_candidates_once(
        self,
        *,
        logical_time: datetime,
        trace_id: str,
        correlation_id: str,
    ):
        expire = getattr(self._application, "expire_media_candidates_once", None)
        if not callable(expire):
            return None
        return await expire(
            logical_time=logical_time,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
    async def _maintain_media_candidates_once(
        self,
        *,
        trace_id: str,
        correlation_id: str,
        should_preempt: Callable[[], bool] | None = None,
    ) -> str | None:
        expire = getattr(self._application, "expire_media_candidates_once", None)
        if not callable(expire):
            return None
        now_mono = time.monotonic()
        if (
            self._last_media_expiry_monotonic is not None
            and (now_mono - self._last_media_expiry_monotonic)
            < self._media_expiry_min_interval_seconds
        ):
            return None
        if should_preempt is not None and bool(should_preempt()):
            return None
        try:
            logical_time = await self.current_logical_time()
            if logical_time is None:
                return None
            if should_preempt is not None and bool(should_preempt()):
                return None
            expiry = await expire(
                logical_time=logical_time,
                trace_id=trace_id,
                correlation_id=correlation_id,
            )
        except Exception:  # noqa: BLE001 - maintenance isolation boundary
            _LOG.exception("world v2 media candidate expiry maintenance failed")
            backoff = min(
                _MEDIA_CANDIDATE_EXPIRY_RETRY_BACKOFF_SECONDS,
                self._media_expiry_min_interval_seconds,
            )
            self._last_media_expiry_monotonic = now_mono - (
                self._media_expiry_min_interval_seconds - backoff
            )
            return None
        status = getattr(expiry, "status", None)
        if status == "expired":
            self._last_media_expiry_monotonic = now_mono
            _LOG.info(
                "world v2 media candidate expiry transitioned count=%d",
                len(getattr(expiry, "event_refs", ()) or ()),
            )
            return "media-candidate:expired"
        if status == "idle":
            self._last_media_expiry_monotonic = now_mono
            return None
        if status == "blocked":
            backoff = min(
                _MEDIA_CANDIDATE_EXPIRY_RETRY_BACKOFF_SECONDS,
                self._media_expiry_min_interval_seconds,
            )
            self._last_media_expiry_monotonic = now_mono - (
                self._media_expiry_min_interval_seconds - backoff
            )
            return None
        self._last_media_expiry_monotonic = now_mono
        return None
    async def maintain_wal_once(self):
        maintain = getattr(self._application, "maintain_wal_once", None)
        if maintain is None:
            return None
        return await maintain()
    async def maintain_storage_once(
        self,
        *,
        keep_replay_checkpoints: int = 2,
        keep_outlook_operations: int = 64,
        outlook_attempt_limit: int = 512,
    ) -> dict[str, int]:
        maintain = getattr(self._application, "maintain_storage_once", None)
        if maintain is None:
            return {
                "pruned_replay_checkpoints": 0,
                "pruned_outlook_attempts": 0,
            }
        return await maintain(
            keep_replay_checkpoints=keep_replay_checkpoints,
            keep_outlook_operations=keep_outlook_operations,
            outlook_attempt_limit=outlook_attempt_limit,
        )
    async def drain_scheduled_work(
        self,
        *,
        max_action_units: int,
        max_background_units: int,
        media_preview_trace_id: str,
        media_preview_correlation_id: str,
        should_preempt: Callable[[], bool] | None = None,
        action_pump_once: Callable[[], Awaitable[object]] | None = None,
    ) -> PlatformScheduledDrainResult:
        if not 0 <= max_action_units <= 64 or not 0 <= max_background_units <= 64:
            raise ValueError("platform scheduler limits must be between 0 and 64")
        _require_nonempty(
            media_preview_trace_id=media_preview_trace_id,
            media_preview_correlation_id=media_preview_correlation_id,
        )
        def preempted() -> bool:
            return should_preempt is not None and bool(should_preempt())
        async def drain_one_action() -> object:
            if action_pump_once is not None:
                return await action_pump_once()
            return await self.drain_actions_once()
        action_statuses: list[str] = []
        background_statuses: list[str] = []
        action_units_used = 0
        background_units_used = 0
        initial_action_limit = (
            max_action_units - 1
            if max_action_units > 0 and max_background_units > 0
            else max_action_units
        )
        initial_queue_saturated = False
        while action_units_used < initial_action_limit and not preempted():
            result = await drain_one_action()
            if result is None or getattr(result, "status", None) == "idle":
                break
            action_units_used += 1
            action_statuses.append(str(result.status))
        else:
            initial_queue_saturated = initial_action_limit < max_action_units
        pre_background_action_limit = (
            initial_action_limit if initial_queue_saturated else max_action_units
        )
        if (
            action_units_used < pre_background_action_limit
            and background_units_used < max_background_units
            and not preempted()
        ):
            preview = await self.drain_media_preview_once(
                trace_id=media_preview_trace_id,
                correlation_id=media_preview_correlation_id,
            )
            selection = getattr(preview, "selection", None)
            planning = getattr(preview, "planning", None)
            if selection is not None:
                background_units_used += 1
            if planning is not None or getattr(preview, "status", None) in {
                "planned",
                "not_renderable",
                "in_progress",
            }:
                action_units_used += 1
            if not (
                getattr(preview, "status", None) == "idle"
                or getattr(preview, "reason_code", None)
                == "media_preview.conductor_unavailable"
            ):
                background_statuses.append("media-preview:" + str(preview.status))
        while action_units_used < pre_background_action_limit and not preempted():
            result = await self.drain_media_planning_once()
            if result.status == "idle":
                break
            action_units_used += 1
            background_statuses.append("media-plan:" + result.status)
            if result.status in {"unavailable", "in_progress"}:
                break
        if action_units_used < pre_background_action_limit and not preempted():
            logical_time = await self.current_logical_time()
            if logical_time is not None:
                continuation = await self.drain_media_continuation_once(
                    logical_time=logical_time,
                    trace_id=media_preview_trace_id,
                    correlation_id=media_preview_correlation_id,
                )
                if continuation is not None:
                    action_units_used += 1
                    background_statuses.append("media-continuation:" + continuation)
        if action_units_used < pre_background_action_limit and not preempted():
            logical_time = await self.current_logical_time()
            if logical_time is not None:
                while action_units_used < pre_background_action_limit and not preempted():
                    result = await self.drain_media_results_once(logical_time=logical_time)
                    if result is None:
                        break
                    action_units_used += 1
                    background_statuses.append("media:" + result)
                    if action_units_used < pre_background_action_limit:
                        continuation = await self.drain_media_continuation_once(
                            logical_time=logical_time,
                            trace_id=media_preview_trace_id,
                            correlation_id=media_preview_correlation_id,
                        )
                        if continuation is not None:
                            action_units_used += 1
                            background_statuses.append(
                                "media-continuation:" + continuation
                            )
        if action_units_used < pre_background_action_limit and not preempted():
            auto_delivery = await self.drain_media_auto_delivery_once(
                trace_id=media_preview_trace_id,
                correlation_id=media_preview_correlation_id,
            )
            if auto_delivery is not None and auto_delivery.status not in {
                "idle", "unavailable",
            }:
                action_units_used += 1
                background_statuses.append("media-delivery:" + auto_delivery.status)
        empty_background_reads = 0
        background_reads = 0
        max_background_reads = max_background_units + 2
        while (
            background_units_used < max_background_units
            and background_reads < max_background_reads
            and not preempted()
        ):
            background_reads += 1
            try:
                result = await self.drain_background_once()
            except Exception as exc:  # noqa: BLE001 - scheduler isolation boundary
                _LOG.exception("world v2 background scheduler unit failed")
                background_units_used += 1
                background_statuses.append(
                    "technical_failure:" + type(exc).__name__.lower()
                )
                continue
            if result is None:
                empty_background_reads += 1
                if empty_background_reads >= 2:
                    break
                continue
            empty_background_reads = 0
            background_units_used += 1
            work_status = str(getattr(result, "work_status", "processed"))
            background_statuses.append(work_status)
            if work_status == "technical_failure":
                continue
        while action_units_used < max_action_units and not preempted():
            result = await drain_one_action()
            if result is None or getattr(result, "status", None) == "idle":
                break
            action_units_used += 1
            action_statuses.append(str(result.status))
        if max_action_units > 0 and max_background_units > 0 and not preempted():
            expiry_status = await self._maintain_media_candidates_once(
                trace_id=media_preview_trace_id,
                correlation_id=media_preview_correlation_id,
                should_preempt=should_preempt,
            )
            if expiry_status is not None:
                background_statuses.append(expiry_status)
        return PlatformScheduledDrainResult(
            action_statuses=tuple(action_statuses),
            background_statuses=tuple(background_statuses),
            action_units_used=action_units_used,
            background_units_used=background_units_used,
        )
    async def current_logical_time(self) -> datetime | None:
        return await self._application.current_logical_time()
    async def world_health_diagnostics(self) -> dict[str, object]:
        return await self._application.world_health_diagnostics()
    def latency_samples(self) -> tuple[ProductionLatencySample, ...]:
        return self._application.latency_samples()
    def visible_mood(self) -> str:
        return self._application.visible_mood()
    def capture_dashboard_room(self, request: ProjectionRequest) -> DashboardRoomProjectionDTO:
        if self._dashboard_capture is None:
            raise RuntimeError("dashboard capture is not configured for this platform host")
        return self._dashboard_capture.capture(request)
    def capture_dashboard_public(self, request: ProjectionRequest) -> DashboardPublicProjectionDTO:
        if self._dashboard_public_capture is None:
            raise RuntimeError("dashboard public capture is not configured for this platform host")
        return self._dashboard_public_capture.capture(request)
    def close(self) -> None:
        self._application.close()
    async def aclose(self) -> None:
        close = getattr(self._application, "aclose", None)
        if callable(close):
            await close()
            return
        self._application.close()
    @property
    def shutdown_pending_task_count(self) -> int:
        return int(getattr(self._application, "shutdown_pending_task_count", 0))
    async def wait_for_shutdown_quiescence(self) -> None:
        wait = getattr(self._application, "wait_for_shutdown_quiescence", None)
        if callable(wait):
            await wait()
__all__ = [
    "PlatformClockTick",
    "DashboardProjectionCapture",
    "DashboardPublicProjectionCapture",
    "PlatformInbound",
    "PlatformInboundTransport",
    "PlatformReceipt",
    "PlatformReceiptTransport",
    "PlatformScheduledDrainResult",
    "WorldV2PlatformHost",
]
