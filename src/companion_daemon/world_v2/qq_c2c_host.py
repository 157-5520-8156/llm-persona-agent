from __future__ import annotations
from companion_daemon.world_v2.visible_review_protocols import SUPPORTED_REVIEW_VERSIONS
import asyncio
from contextlib import asynccontextmanager
import logging
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Collection, Coroutine, Literal, Mapping, TypeVar, TYPE_CHECKING
if TYPE_CHECKING:
    from .character_interior.life_source_review import LifeSourceReviewer
    from .character_prehistory import CompiledPrehistoryArchive, ReviewedPrehistoryArchive
from companion_daemon.config import Settings
from companion_daemon.qq_delivery import QQDelivery
from .action_due_wake import ActionDueWake
from .dashboard_home_snapshot import DashboardHomeSnapshot, DashboardRuntimeObservation
from .dashboard_projection_adapter import (
    DashboardPublicProjectionDTO,
    DashboardRoomProjectionDTO,
)
from .dashboard_projection_composition import (
    CompositionDashboardRequestIssuer,
    bind_dashboard_projection_lane,
    plan_dashboard_projection_lane,
)
from .errors import ConcurrencyConflict
from .model_completion import ChatCompletionModel
from .model_usage_budget import WorldV2UsageStore, usage_store_for_settings
from .perception_executor import PerceptionTransport
from .perception_input_source import PerceptionInputSource
from .platform_host import PlatformClockTick, PlatformInbound, WorldV2PlatformHost
from .production_latency_trace import ProductionLatencySample
from .production_reliability_metrics import record_dispatch_ack, record_visible_reply
from .production_turn_application import (
    LifeEcologyComposition,
    MediaPreviewDeployment,
    WorldV2TurnApplicationConfig,
    build_sqlite_world_v2_turn_application,
)
from .platform_action_executor import (
    MediaProviderTransport,
    USER_VISIBLE_PLATFORM_ACTION_KINDS,
)
from .qq_c2c_transport import QQC2CDelivery, QQC2CPlatformTransport
from .qq_ingress_policy import (
    QQIngressBatch,
    QQIngressFragment,
    QQIngressPolicyCatalog,
    QQIngressStore,
    QQIngressSubmission,
    SQLiteQQIngressStore,
)
from .semantic_chat_composition import (
    SemanticChatComposition,
    build_semantic_chat_composition,
    configured_visible_review_version,
    unavailable_life_source_authority_health,
)
from .character_interior.turn_store import open_sqlite_character_interior_turn_store
from .text_turn_endpoint import (
    TextTurnEndpointController,
    TextTurnEndpointEvidence,
    TextTurnEndpointSchedule,
)
from .expression_draft import qq_expression_capabilities
from .beat_composition_pacing import composition_seconds
from .external_world_perception import SourceProfile, WorldPerceptionHub
from .external_world_perception.deployment import (
    build_external_world_perception_deployment,
)
from .external_world_perception.production_attention import (
    LiveAttentionChannelPort,
)
from .declared_due import SchedulerWakeSnapshot, collect_clock_wake_dues, select_clock_wake
from .expression_episode_lifecycle import (
    ExpressionTechnicalNoticeCandidate,
    expression_episode_technical_notice_candidates,
    next_expression_retry_due,
)
from .proactive_action import next_proactive_retry_due
from .interactive_turn_budget import InteractiveTurnBudgetPolicy
from .schemas import ProjectionCursor
from .system_notice import (
    SQLiteSystemNoticeDispatcher,
    SystemNoticeAuthority,
)
from .life_development_model_adapter import RoleBoundLifeDevelopmentModelAdapter
from .recall_embedding import configured_recall_embedding
from .recall_index import RecallEmbedding
from .replay_evidence import ReplayEvidence
from .social_initiative import SocialInitiativePolicy
_LOG = logging.getLogger(__name__)
_MAX_EXACT_DUE_ADVANCES = 64
_ACTION_PUMP_CONFLICT_BACKOFF_SECONDS = (0.0, 0.01)
_OWNED_ACTION_DRAIN_CANCEL_GRACE_SECONDS = 0.1
_SchedulerResult = TypeVar("_SchedulerResult")
def _utc_now() -> datetime:
    return datetime.now(UTC)
def _budget_disabled(settings: object) -> bool:
    return bool(getattr(settings, "world_v2_model_usage_budget_disabled", False))
class _VisibleTurnReconciliationGate:
    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._visible_turns = 0
        self._reconciliation_active = False
    @asynccontextmanager
    async def visible_turn(self):
        async with self._condition:
            while self._reconciliation_active:
                await self._condition.wait()
            self._visible_turns += 1
        try:
            yield
        finally:
            async with self._condition:
                self._visible_turns -= 1
                if self._visible_turns == 0:
                    self._condition.notify_all()
    async def try_acquire_reconciliation(self) -> bool:
        async with self._condition:
            if self._visible_turns or self._reconciliation_active:
                return False
            self._reconciliation_active = True
            return True
    async def acquire_reconciliation(self) -> None:
        async with self._condition:
            while self._visible_turns or self._reconciliation_active:
                await self._condition.wait()
            self._reconciliation_active = True
    async def release_reconciliation(self) -> None:
        async with self._condition:
            if not self._reconciliation_active:
                raise RuntimeError("provider reconciliation gate is not held")
            self._reconciliation_active = False
            self._condition.notify_all()
    async def wait_for_visible_turns(self) -> None:
        async with self._condition:
            while self._visible_turns:
                await self._condition.wait()
class QQC2CIdentityResolver:
    def __init__(self, *, recipient_id: str, canonical_user_id: str) -> None:
        if not recipient_id or not canonical_user_id:
            raise ValueError("QQ C2C identity requires recipient and canonical user ids")
        self._recipient_id = recipient_id
        self._canonical_user_id = canonical_user_id
    def resolve(self, *, platform: str, platform_user_id: str) -> tuple[str, str]:
        if platform != "qq" or platform_user_id != self._recipient_id:
            raise ValueError("QQ C2C ingress is not configured for this World v2 host")
        return (
            f"user:{self._canonical_user_id}",
            qq_c2c_target(self._recipient_id),
        )
def qq_c2c_target(recipient_id: str) -> str:
    if not recipient_id:
        raise ValueError("QQ C2C recipient id is required")
    return f"conversation:qq:c2c:{recipient_id}"
def qq_c2c_world_id(primary_user_id: str) -> str:
    if not primary_user_id:
        raise ValueError("QQ C2C world identity requires the primary user id")
    return f"world:companion-v2:qq-c2c:{primary_user_id}"
def _parse_metadata_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)
@dataclass(frozen=True, slots=True)
class QQC2CIngressResult:
    status: str
    action_id: str | None
    canonical_user_id: str
@dataclass(frozen=True, slots=True)
class _PreparedInboundFragment:
    fragment: QQIngressFragment
    received_at: datetime
    burst_continuation: bool
    submitted: QQIngressSubmission
    final_result: QQC2CIngressResult | None
def _system_notice_failure_code(outcome: object) -> str | None:
    status = getattr(outcome, "status", None)
    terminal_errors = tuple(getattr(outcome, "terminal_errors", ()) or ())
    if status == "failed_safe" or terminal_errors:
        return "turn_failed_safe"
    if status != "deferred":
        return None
    deferred_refs = tuple(str(item) for item in (getattr(outcome, "deferred_refs", ()) or ()))
    if "expression_episode.technical_retry_pending" in deferred_refs:
        return None
    technical_markers = (
        "technical_failure",
        "primary_timeout",
        "source_review_timeout",
        "provider_unavailable",
        "budget_account_unavailable",
    )
    if any(any(marker in ref for marker in technical_markers) for ref in deferred_refs):
        return "turn_technical_failure"
    return None
@dataclass(frozen=True, slots=True)
class QQC2CDrainResult:
    action_statuses: tuple[str, ...]
    background_statuses: tuple[str, ...]
@dataclass(frozen=True, slots=True)
class _TechnicalNoticeDueMarker:
    not_before: datetime
    state: Literal["scheduled"] = "scheduled"
    claim_lease: None = None
@dataclass(frozen=True, slots=True)
class _QQDueWakeProjection:
    actions: tuple[object, ...]
class QQC2CHost:
    def __init__(
        self,
        *,
        host: WorldV2PlatformHost,
        recipient_id: str,
        canonical_user_id: str,
        semantic_chat: SemanticChatComposition | None = None,
        usage_store: WorldV2UsageStore | None = None,
        monthly_budget_cny: float | None = None,
        daily_budget_cny: float | None = None,
        soft_daily_budget_cny: float | None = None,
        ingress_store: QQIngressStore | None = None,
        ingress_now: Callable[[], datetime] | None = None,
        ingress_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        observation_clock_ns: Callable[[], int] = time.perf_counter_ns,
        action_due_now: Callable[[], datetime] | None = None,
        action_due_sleep: Callable[[float], Awaitable[None]] | None = None,
        interactive_turn_budget_policy: InteractiveTurnBudgetPolicy | None = None,
        endpoint_controller: TextTurnEndpointController | None = None,
        endpoint_inline_wait_seconds: float | None = None,
        attention_presence_pacing_enabled: bool = False,
        recorded_cadence_mode: str = "off",
        idle_heartbeat_seconds: float = 0.0,
        barge_in_enabled: bool = True,
        barge_in_probe_seconds: float = 0.24,
        owned_action_close_grace_seconds: float = 1.0,
        external_world_perception_hub: WorldPerceptionHub | None = None,
        external_world_perception_disabled_reason: str = "not_configured",
        external_world_perception_registry_health: Mapping[str, object] | None = None,
        system_notice_dispatcher: SQLiteSystemNoticeDispatcher | None = None,
        dashboard_request_issuer: CompositionDashboardRequestIssuer | None = None,
        dashboard_public_request_issuer: CompositionDashboardRequestIssuer | None = None,
        followup_composition_pacing: bool = False,
        typing_hard_hold_enabled: bool = True,
    ) -> None:
        if not recipient_id or not canonical_user_id:
            raise ValueError("QQ C2C host requires recipient and canonical user ids")
        if not 0 <= owned_action_close_grace_seconds <= 30:
            raise ValueError("owned Action close grace must be between zero and 30 seconds")
        if barge_in_probe_seconds < 0.1 or barge_in_probe_seconds > 1.0:
            raise ValueError("barge-in probe seconds must be between 0.1 and 1.0")
        self._host = host
        self._recipient_id = recipient_id
        self._canonical_user_id = canonical_user_id
        self._semantic_chat = semantic_chat
        self._usage_store = usage_store
        self._monthly_budget_cny = monthly_budget_cny
        self._daily_budget_cny = daily_budget_cny
        self._soft_daily_budget_cny = soft_daily_budget_cny
        self._external_world_perception_hub = external_world_perception_hub
        self._external_world_perception_disabled_reason = external_world_perception_disabled_reason
        self._external_world_perception_registry_health = (
            dict(external_world_perception_registry_health)
            if external_world_perception_registry_health is not None
            else None
        )
        self._system_notice_dispatcher = system_notice_dispatcher
        self._dashboard_request_issuer = dashboard_request_issuer
        self._dashboard_public_request_issuer = dashboard_public_request_issuer
        self._ingress_store = ingress_store
        self._ingress_now = ingress_now or _utc_now
        self._ingress_sleep = ingress_sleep
        self._observation_clock_ns = observation_clock_ns
        self._last_turn_store_prune_monotonic: float | None = None
        self._last_storage_maintenance_monotonic: float | None = None
        self._arrival_ns_by_source_event_id: dict[str, int] = {}
        self._action_due_now = action_due_now or self._ingress_now
        self._action_due_sleep = action_due_sleep or asyncio.sleep
        self._interactive_turn_budget_policy = interactive_turn_budget_policy
        self._endpoint_controller = endpoint_controller
        self._endpoint_inline_wait_seconds = (
            endpoint_inline_wait_seconds
            if endpoint_inline_wait_seconds is not None
            else self._ENDPOINT_INLINE_WAIT_SECONDS
        )
        self._attention_presence_pacing_enabled = attention_presence_pacing_enabled
        self._last_character_delivery_at: datetime | None = None
        self._barge_in_enabled = barge_in_enabled
        self._barge_in_probe_seconds = barge_in_probe_seconds
        self._endpoint_task: asyncio.Task[TextTurnEndpointSchedule] | None = None
        self._endpoint_source_ids_by_task: dict[
            asyncio.Task[TextTurnEndpointSchedule], tuple[str, ...]
        ] = {}
        self._endpoint_schedule_by_source_event_id: dict[str, TextTurnEndpointSchedule] = {}
        self._endpoint_fragments: deque[tuple[str, str]] = deque(maxlen=8)
        self._recent_message_character_counts: deque[int] = deque(maxlen=16)
        self._recent_character_message_character_counts: deque[int] = deque(maxlen=16)
        self._recent_exchange_shapes: deque[tuple[str, int, int]] = deque(maxlen=16)
        self._exchange_id_by_action_id: dict[str, str] = {}
        self._recorded_delivered_text_action_ids: deque[str] = deque(maxlen=64)
        self._recorded_delivered_text_action_id_set: set[str] = set()
        self._followup_composition_pacing = followup_composition_pacing
        self._typing_hard_hold_enabled = typing_hard_hold_enabled
        self._recent_beat_dispatches: deque[tuple[str, datetime]] = deque(maxlen=16)
        if idle_heartbeat_seconds < 0:
            raise ValueError("idle heartbeat seconds must not be negative")
        self._idle_heartbeat_seconds = idle_heartbeat_seconds
        self._ingress_lock = asyncio.Lock()
        self._ingress_batch_tasks: dict[str, asyncio.Task[QQC2CIngressResult]] = {}
        self._ingress_fragment_tasks: dict[str, asyncio.Task[QQC2CIngressResult]] = {}
        self._lock = asyncio.Lock()
        self._scheduled_work_lock = asyncio.Lock()
        self._owned_scheduler_lane_tasks: set[asyncio.Task[object]] = set()
        self._action_pump_lock = asyncio.Lock()
        self._owned_action_drains: set[asyncio.Task[object]] = set()
        self._owned_action_close_grace_seconds = owned_action_close_grace_seconds
        self._scheduled_action_drain_task: asyncio.Task[object] | None = None
        self._visible_turn_depth = 0
        self._provider_reconciliation_gate = _VisibleTurnReconciliationGate()
        install_priority_gate = getattr(self._host, "set_background_commit_priority_gate", None)
        if callable(install_priority_gate):
            install_priority_gate(self._provider_reconciliation_gate)
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._deferred_semantic_close_task: asyncio.Task[None] | None = None
        self._last_content_received_at: datetime | None = None
        self._last_content_text: str | None = None
        self._last_typing_started_at: datetime | None = None
        self._typing_signal_event = asyncio.Event()
        self._recent_gap_seconds: deque[float] = deque(maxlen=8)
        self._personal_bubble_gap_seconds: deque[float] = deque(maxlen=16)
        self._rhythm_holds = 0
        self._coalescing_waits = 0
        action_due_projection = getattr(self._host, "action_due_projection", None)
        self._action_due_projection_reader = (
            action_due_projection if callable(action_due_projection) else None
        )
        self._technical_notice_attempted_keys: set[str] = set()
        self._action_due_wake = (
            ActionDueWake(
                project=self._action_due_wake_projection,
                wake=self._wake_due_actions,
                now=self._action_due_now,
                sleep=self._action_due_sleep,
            )
            if callable(action_due_projection)
            else None
        )
        if self._action_due_wake is not None:
            try:
                asyncio.get_running_loop().create_task(
                    self._action_due_wake.refresh(),
                    name="qq-c2c-action-due-wake:restart-rebuild",
                )
            except RuntimeError:
                pass
    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("QQ C2C host is closing")
    def _start_owned_scheduler_lane_task(
        self,
        operation: Coroutine[Any, Any, _SchedulerResult],
        *,
        name: str,
    ) -> asyncio.Task[_SchedulerResult]:
        task = asyncio.create_task(operation, name=name)
        self._owned_scheduler_lane_tasks.add(task)
        def finished(completed: asyncio.Task[_SchedulerResult]) -> None:
            self._owned_scheduler_lane_tasks.discard(completed)
            if not completed.cancelled():
                completed.exception()
        task.add_done_callback(finished)
        return task
    async def _join_owned_scheduler_lane_tasks(self) -> None:
        pending = tuple(self._owned_scheduler_lane_tasks)
        if not pending:
            return
        _done, still_pending = await asyncio.wait(
            pending,
            timeout=self._owned_action_close_grace_seconds,
        )
        if not still_pending:
            return
        _LOG.warning(
            "world v2 close grace elapsed; cancelling %d owned "
            "scheduler-lane task(s) for durable recovery",
            len(still_pending),
        )
        for task in still_pending:
            task.cancel()
        _cancelled, ignored_cancellation = await asyncio.wait(
            still_pending,
            timeout=_OWNED_ACTION_DRAIN_CANCEL_GRACE_SECONDS,
        )
        if ignored_cancellation:
            _LOG.error(
                "world v2 owned scheduler-lane tasks ignored cancellation during close count=%d",
                len(ignored_cancellation),
            )
    def _start_owned_action_drain(self, action_id: str) -> asyncio.Task[object]:
        task = asyncio.create_task(
            self._drain_owned_action(action_id),
            name=f"qq-c2c-owned-action-drain:{action_id}",
        )
        return self._track_owned_action_drain(task, action_ref=action_id)
    def _start_owned_scheduled_action_drain(self) -> asyncio.Task[object]:
        current = self._scheduled_action_drain_task
        if current is not None and not current.done():
            return current
        task = asyncio.create_task(
            self._drain_scheduled_action_once_unowned(),
            name="qq-c2c-owned-action-drain:scheduled",
        )
        self._scheduled_action_drain_task = task
        tracked = self._track_owned_action_drain(task, action_ref="<scheduled>")
        def clear_single_flight(completed: asyncio.Task[object]) -> None:
            if self._scheduled_action_drain_task is completed:
                self._scheduled_action_drain_task = None
        tracked.add_done_callback(clear_single_flight)
        return tracked
    def _track_owned_action_drain(
        self,
        task: asyncio.Task[object],
        *,
        action_ref: str,
    ) -> asyncio.Task[object]:
        self._owned_action_drains.add(task)
        def finished(completed: asyncio.Task[object]) -> None:
            self._owned_action_drains.discard(completed)
            if completed.cancelled():
                _LOG.error(
                    "world v2 owned Action drain was cancelled action_id=%s",
                    action_ref,
                )
                return
            error = completed.exception()
            if error is not None:
                _LOG.error(
                    "world v2 owned Action drain failed action_id=%s error=%s",
                    action_ref,
                    type(error).__name__,
                    exc_info=(type(error), error, error.__traceback__),
                )
        task.add_done_callback(finished)
        return task
    async def _drain_owned_action(self, action_id: str) -> object:
        async with self._action_pump_lock:
            result = await self._host.drain_action(action_id)
        self._note_beat_dispatch(result)
        await self._record_delivered_text_unit(result)
        return result
    def _note_beat_dispatch(self, result: object) -> None:
        if not self._followup_composition_pacing:
            return
        action_id = getattr(result, "action_id", None)
        if (
            getattr(result, "status", None) == "settled"
            and getattr(result, "action_kind", None) in USER_VISIBLE_PLATFORM_ACTION_KINDS
            and getattr(result, "provider_status", None) in {"provider_accepted", "delivered"}
            and isinstance(action_id, str)
        ):
            self._recent_beat_dispatches.append((action_id, self._ingress_now()))
    async def _pace_followup_beat(
        self,
        *,
        target_action_id: str | None = None,
        excluding_source_event_ids: Collection[str] = (),
    ) -> None:
        """Wait out the typing gap before an authored follow-up beat.
        Runs before the scheduled drain takes the provider mutex, so a
        targeted visible reply can still overtake it and a new user bubble
        that lands meanwhile is durably pending when ``ActionDispatchStarted``
        re-checks ingress.  Selection, authority and dispatch remain entirely
        ActionPump's; this only delays when it is asked to look.
        """
        if not self._followup_composition_pacing or not self._recent_beat_dispatches:
            return
        if (
            excluding_source_event_ids
            and self._ingress_store is not None
            and self._ingress_store.has_uncommitted_content(
                excluding_source_event_ids=excluding_source_event_ids,
            )
        ):
            return
        dispatched_at = dict(self._recent_beat_dispatches)
        try:
            projection = await self._read_action_due_projection()
        except Exception:
            return
        actions = tuple(getattr(projection, "actions", ()) or ())
        by_id = {getattr(item, "action_id", None): item for item in actions}
        pause = 0.0
        for action in actions:
            if (
                target_action_id is not None
                and getattr(action, "action_id", None) != target_action_id
            ):
                continue
            if getattr(action, "state", None) not in {"authorized", "scheduled"}:
                continue
            plan_id = getattr(action, "expression_plan_id", None)
            if plan_id is None:
                continue
            for dependency_id in getattr(action, "dependencies", ()) or ():
                previous_at = dispatched_at.get(dependency_id)
                previous = by_id.get(dependency_id)
                if previous_at is None or getattr(previous, "expression_plan_id", None) != plan_id:
                    continue
                character_count: int | None = None
                if getattr(action, "kind", None) in {"reply", "followup", "proactive_message"}:
                    resolve_length = getattr(self._host, "delivered_text_character_count", None)
                    if callable(resolve_length):
                        try:
                            character_count = await resolve_length(action.action_id)
                        except (TypeError, ValueError, LookupError):
                            character_count = None
                needed = composition_seconds(
                    character_count=character_count,
                    jitter_key=action.action_id,
                )
                elapsed = (self._ingress_now() - previous_at).total_seconds()
                pause = max(pause, needed - max(0.0, elapsed))
        if pause > 0.0:
            if excluding_source_event_ids:
                await self._sleep_for_rhythm_or_typing(pause)
            else:
                await self._ingress_sleep(pause)
    async def _hold_before_send_while_peer_typing(
        self,
        *,
        excluding_source_event_ids: Collection[str] = (),
    ) -> None:
        """Pause thumb over Send while the peer's live 'typing…' indicator is active.
        If the peer is not typing, this returns immediately (0ms delay).
        If the peer is actively composing a follow-up bubble in the chat box,
        hold up to the typing signal TTL or until their new bubble lands in the
        ingress store (at which point ActionDispatchStarted fences the stale
        draft behind the new observation for reconsideration).
        """
        if not self._followup_composition_pacing or not self._typing_hard_hold_enabled:
            return
        while True:
            if (
                self._ingress_store is not None
                and self._ingress_store.has_uncommitted_content(
                    excluding_source_event_ids=excluding_source_event_ids,
                )
            ):
                return
            now = self._ingress_now()
            started = self._last_typing_started_at
            if started is None or not self._typing_is_active(now=now):
                return
            remaining = self._TYPING_SIGNAL_TTL_SECONDS - max(
                0.0, (now - started).total_seconds()
            )
            if remaining <= 0.005:
                return
            self._typing_signal_event.clear()
            await self._sleep_for_rhythm_or_typing(remaining)
    async def _drain_scheduled_action_once(self) -> object:
        task = self._start_owned_scheduled_action_drain()
        result = await asyncio.shield(task)
        settled_visible_dispatch = (
            getattr(result, "status", None) == "settled"
            and getattr(result, "action_kind", None) in USER_VISIBLE_PLATFORM_ACTION_KINDS
        )
        if (
            settled_visible_dispatch
            and getattr(result, "provider_status", None) == "provider_accepted"
        ):
            record_dispatch_ack()
        if settled_visible_dispatch and getattr(result, "provider_status", None) == "delivered":
            record_visible_reply()
            await self._record_delivered_text_unit(result)
        return result
    async def _record_delivered_text_unit(self, result: object) -> None:
        action_id = getattr(result, "action_id", None)
        if (
            getattr(result, "status", None) != "settled"
            or getattr(result, "provider_status", None) != "delivered"
            or not isinstance(action_id, str)
            or action_id in self._recorded_delivered_text_action_id_set
        ):
            return
        resolve_length = getattr(self._host, "delivered_text_character_count", None)
        if not callable(resolve_length):
            return
        try:
            character_count = await resolve_length(action_id)
        except (TypeError, ValueError):
            return
        if (
            not isinstance(character_count, int)
            or isinstance(character_count, bool)
            or not 1 <= character_count <= 12_000
        ):
            return
        if len(self._recorded_delivered_text_action_ids) == 64:
            evicted = self._recorded_delivered_text_action_ids.popleft()
            self._recorded_delivered_text_action_id_set.discard(evicted)
        self._recorded_delivered_text_action_ids.append(action_id)
        self._recorded_delivered_text_action_id_set.add(action_id)
        self._last_character_delivery_at = self._ingress_now()
        self._recent_character_message_character_counts.append(character_count)
        exchange_id = self._exchange_id_by_action_id.get(action_id)
        if exchange_id is not None:
            for index, (candidate_id, user_bubbles, character_bubbles) in enumerate(
                self._recent_exchange_shapes
            ):
                if candidate_id == exchange_id:
                    self._recent_exchange_shapes[index] = (
                        candidate_id,
                        user_bubbles,
                        min(16, character_bubbles + 1),
                    )
                    break
    async def _drain_scheduled_action_once_unowned(self) -> object:
        await self._pace_followup_beat()
        await self._hold_before_send_while_peer_typing()
        result = await self._drain_scheduled_action_once_locked()
        self._note_beat_dispatch(result)
        return result
    async def _drain_scheduled_action_once_locked(self) -> object:
        async with self._action_pump_lock:
            for retry_ordinal in range(len(_ACTION_PUMP_CONFLICT_BACKOFF_SECONDS) + 1):
                try:
                    gated = getattr(
                        self._host,
                        "drain_actions_once_gated",
                        None,
                    )
                    if callable(gated):
                        return await gated(
                            provider_accepted_reconciliation_gate=(
                                self._provider_reconciliation_gate
                            )
                        )
                    return await self._host.drain_actions_once()
                except ConcurrencyConflict:
                    if retry_ordinal == len(_ACTION_PUMP_CONFLICT_BACKOFF_SECONDS):
                        raise
                    await asyncio.sleep(_ACTION_PUMP_CONFLICT_BACKOFF_SECONDS[retry_ordinal])
            raise AssertionError("scheduled ActionPump CAS retry did not terminate")
    async def inbound_text(
        self,
        *,
        message_id: str,
        recipient_id: str,
        text: str,
        observed_at: datetime,
    ) -> QQC2CIngressResult:
        if not message_id or not text.strip():
            raise ValueError("QQ C2C v2 ingress requires a message id and non-empty text")
        return await self.inbound_fragment(
            QQIngressFragment(
                source_event_id=message_id,
                recipient_id=recipient_id,
                observed_at=observed_at,
                content_shape="text",
                text=text.strip(),
            )
        )
    async def accept_inbound_fragment(self, fragment: QQIngressFragment) -> QQC2CIngressResult:
        prepared = await self._prepare_inbound_fragment(fragment)
        if prepared.final_result is not None:
            return prepared.final_result
        self._start_owned_ingress_fragment_task(prepared)
        return QQC2CIngressResult(
            status="accepted",
            action_id=None,
            canonical_user_id=self._canonical_user_id,
        )
    async def inbound_fragment(self, fragment: QQIngressFragment) -> QQC2CIngressResult:
        prepared = await self._prepare_inbound_fragment(fragment)
        if prepared.final_result is not None:
            return prepared.final_result
        return await self._process_prepared_inbound_fragment(prepared)
    async def _prepare_inbound_fragment(
        self,
        fragment: QQIngressFragment,
    ) -> _PreparedInboundFragment:
        if self._closed:
            raise RuntimeError("QQ C2C host is closing")
        if fragment.recipient_id != self._recipient_id:
            raise ValueError("QQ C2C recipient is not configured for this World v2 host")
        if self._ingress_store is None:
            raise RuntimeError("QQ C2C ingress store is not configured")
        arrival_ns = self._observation_clock_ns()
        received_at = self._ingress_now()
        burst_continuation = self._visible_turn_in_flight()
        previous_received_at = self._last_content_received_at
        if fragment.source_event_id.startswith("qq-friend-recall:"):
            recalled_id = fragment.source_event_id.removeprefix("qq-friend-recall:")
            existing_recall = self._ingress_store.fragment(fragment.source_event_id)
            if existing_recall is not None:
                fragment = existing_recall
            else:
                retract_fn = getattr(self._ingress_store, "retract_uncommitted_fragment", None)
                retracted_unread = bool(callable(retract_fn) and retract_fn(recalled_id))
                if retracted_unread:
                    self._forget_endpoint_fragments((recalled_id,))
                    fragment = replace(
                        fragment,
                        text="[对方撤回了一条消息（撤回前未读）]",
                        reply_ref=None,
                    )
        submitted = self._ingress_store.submit(fragment, received_at=received_at)
        if submitted.state == "committed":
            return _PreparedInboundFragment(
                fragment=fragment,
                received_at=received_at,
                burst_continuation=burst_continuation,
                submitted=submitted,
                final_result=QQC2CIngressResult(
                    status=submitted.outcome_status or "observed_only",
                    action_id=submitted.action_id,
                    canonical_user_id=self._canonical_user_id,
                ),
            )
        if fragment.content_shape == "control":
            if fragment.control_kind == "typing_started":
                self._last_typing_started_at = received_at
                self._typing_signal_event.set()
                cancel_streams = getattr(
                    self._host,
                    "cancel_superseded_expression_streams",
                    None,
                )
                if callable(cancel_streams):
                    await cancel_streams(f"qq-barge-in:{fragment.source_event_id}")
            elif fragment.control_kind == "typing_stopped":
                self._last_typing_started_at = None
                self._typing_signal_event.set()
            self._restart_endpoint_prediction(received_at=received_at)
            return _PreparedInboundFragment(
                fragment=fragment,
                received_at=received_at,
                burst_continuation=burst_continuation,
                submitted=submitted,
                final_result=QQC2CIngressResult(
                    status="deferred",
                    action_id=None,
                    canonical_user_id=self._canonical_user_id,
                ),
            )
        cancel_streams = getattr(
            self._host,
            "cancel_superseded_expression_streams",
            None,
        )
        if callable(cancel_streams):
            await cancel_streams(f"qq-inbound-attention:{fragment.source_event_id}")
        if submitted.state == "pending":
            interrupt_inflight = getattr(
                self._host,
                "interrupt_inflight_expression_generation",
                None,
            )
            if callable(interrupt_inflight):
                interrupt_inflight(
                    reason_ref=f"qq-inbound-attention:{fragment.source_event_id}"
                )
        self._arrival_ns_by_source_event_id.setdefault(
            fragment.source_event_id,
            arrival_ns,
        )
        continuation_observed = (
            burst_continuation or self._rhythm_holds > 0 or self._coalescing_waits > 0
        )
        self._register_content_gap(
            received_at=received_at,
            previous_received_at=previous_received_at,
            continuation_observed=continuation_observed,
        )
        if not continuation_observed:
            self._forget_endpoint_fragments(
                tuple(source_event_id for source_event_id, _ in self._endpoint_fragments)
            )
        self._last_typing_started_at = None
        self._typing_signal_event.set()
        self._last_content_received_at = received_at
        self._last_content_text = fragment.text
        if fragment.text:
            self._endpoint_fragments.append((fragment.source_event_id, fragment.text))
            self._recent_message_character_counts.append(len(fragment.text))
            self._restart_endpoint_prediction(received_at=received_at)
        return _PreparedInboundFragment(
            fragment=fragment,
            received_at=received_at,
            burst_continuation=burst_continuation,
            submitted=submitted,
            final_result=None,
        )
    async def _process_prepared_inbound_fragment(
        self,
        prepared: _PreparedInboundFragment,
    ) -> QQC2CIngressResult:
        fragment = prepared.fragment
        delay = max(
            0.0,
            (prepared.submitted.due_at - self._ingress_now()).total_seconds(),
        )
        if delay:
            self._coalescing_waits += 1
            try:
                await self._ingress_sleep(delay)
            finally:
                self._coalescing_waits -= 1
        await asyncio.sleep(0)
        await self._hold_for_sender_rhythm(
            fragment=fragment,
            received_at=prepared.received_at,
            burst_continuation=prepared.burst_continuation,
        )
        for _ in range(8):
            batch = None
            already = self._ingress_store.submission(fragment.source_event_id)
            if already is None or already.state != "committed":
                async with self._ingress_lock:
                    batch = self._ingress_store.claim_due(
                        now=self._ingress_now(),
                        source_event_id=fragment.source_event_id,
                    )
                if batch is not None:
                    await self._run_visible_ingress_batch_once(batch)
            current = self._ingress_store.submission(fragment.source_event_id)
            if current is not None and current.state == "committed":
                return QQC2CIngressResult(
                    status=current.outcome_status or "observed_only",
                    action_id=current.action_id,
                    canonical_user_id=self._canonical_user_id,
                )
            if batch is None:
                await self._ingress_sleep(0)
        return QQC2CIngressResult(
            status="deferred",
            action_id=None,
            canonical_user_id=self._canonical_user_id,
        )
    def _start_owned_ingress_fragment_task(
        self,
        prepared: _PreparedInboundFragment,
    ) -> None:
        source_event_id = prepared.fragment.source_event_id
        existing = self._ingress_fragment_tasks.get(source_event_id)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(
            self._run_owned_ingress_fragment(prepared),
            name=f"qq-c2c-ingress-fragment:{source_event_id}",
        )
        self._ingress_fragment_tasks[source_event_id] = task
        task.add_done_callback(
            lambda completed, source_id=source_event_id: self._finish_ingress_fragment_task(
                source_id,
                completed,
            )
        )
    async def _run_owned_ingress_fragment(
        self,
        prepared: _PreparedInboundFragment,
    ) -> QQC2CIngressResult:
        return await self._process_prepared_inbound_fragment(prepared)
    def _finish_ingress_fragment_task(
        self,
        source_event_id: str,
        task: asyncio.Task[QQC2CIngressResult],
    ) -> None:
        if self._ingress_fragment_tasks.get(source_event_id) is task:
            self._ingress_fragment_tasks.pop(source_event_id, None)
        if not task.cancelled():
            task.exception()
    _TEMPO_WINDOW_SECONDS = 600.0
    _TEMPO_SAMPLE_CEILING_SECONDS = 12.0
    _VOLLEY_CADENCE_MAX_HOLD_SECONDS = 8.0
    _VOLLEY_CADENCE_SCALE = 1.3
    _DEFAULT_QUIET_GAP_SECONDS = 0.10
    _MIN_QUIET_GAP_SECONDS = 0.08
    _MAX_QUIET_GAP_SECONDS = 0.30
    _ENDPOINT_INLINE_WAIT_SECONDS = 0.10
    _BURST_MAX_QUIET_GAP_SECONDS = 0.6
    _BURST_CONTINUATION_QUIET_GAP_SECONDS = 0.5
    _BURST_HOLD_CAP_SECONDS = 30.0
    _TYPING_SIGNAL_TTL_SECONDS = 8.0
    def _typing_is_active(self, *, now: datetime) -> bool:
        started = self._last_typing_started_at
        if started is None:
            return False
        age = (now - started).total_seconds()
        if age < 0 or age > self._TYPING_SIGNAL_TTL_SECONDS:
            self._last_typing_started_at = None
            return False
        return True
    def _restart_endpoint_prediction(self, *, received_at: datetime) -> None:
        controller = self._endpoint_controller
        if controller is None or not self._endpoint_fragments:
            return
        previous = self._endpoint_task
        if previous is not None and not previous.done():
            previous.cancel()
        evidence = TextTurnEndpointEvidence(
            batch_texts=tuple(text for _, text in self._endpoint_fragments),
            recent_gap_seconds=tuple(self._personal_bubble_gap_seconds),
            typing_active=self._typing_is_active(now=received_at),
            burst_fragment_count=len(self._endpoint_fragments),
            recent_message_character_counts=tuple(self._recent_message_character_counts),
            recent_character_message_character_counts=tuple(
                self._recent_character_message_character_counts
            ),
            recent_exchange_user_bubble_counts=tuple(
                user_count for _, user_count, _ in self._recent_exchange_shapes
            ),
            recent_exchange_character_bubble_counts=tuple(
                character_count for _, _, character_count in self._recent_exchange_shapes
            ),
        )
        task = asyncio.create_task(
            controller.schedule(evidence),
            name=f"qq-text-endpoint:{self._endpoint_fragments[-1][0]}",
        )
        self._endpoint_source_ids_by_task[task] = tuple(
            source_event_id for source_event_id, _ in self._endpoint_fragments
        )
        self._endpoint_task = task
        def observe(completed: asyncio.Task[TextTurnEndpointSchedule]) -> None:
            if not completed.cancelled():
                completed.exception()
        task.add_done_callback(observe)
    async def _endpoint_wait_seconds(
        self,
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[float | None, object | None]:
        task = self._endpoint_task
        if task is None:
            return None, None
        if timeout_seconds is not None and not task.done():
            await asyncio.wait((task,), timeout=max(0.0, timeout_seconds))
        if not task.done():
            return None, task
        try:
            schedule = task.result()
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return None, task
        except Exception:
            return None, task
        source_ids = self._endpoint_source_ids_by_task.get(task, ())
        self._record_endpoint_schedule(task, schedule, source_ids)
        return schedule.wait_ms / 1_000, task
    def _record_endpoint_schedule(
        self,
        task: asyncio.Task[TextTurnEndpointSchedule],
        schedule: TextTurnEndpointSchedule,
        source_ids: tuple[str, ...] | None = None,
    ) -> None:
        for source_event_id in (
            source_ids
            if source_ids is not None
            else self._endpoint_source_ids_by_task.get(task, ())
        ):
            self._endpoint_schedule_by_source_event_id[source_event_id] = schedule
    def _capture_ready_endpoint_schedule(self) -> None:
        task = self._endpoint_task
        if task is None or not task.done() or task.cancelled():
            return
        try:
            schedule = task.result()
        except (asyncio.CancelledError, Exception):
            return
        self._record_endpoint_schedule(task, schedule)
    def _endpoint_attention_advisory(
        self, source_event_ids: tuple[str, ...]
    ) -> dict[str, object] | None:
        schedules = tuple(
            self._endpoint_schedule_by_source_event_id[source_event_id]
            for source_event_id in source_event_ids
            if source_event_id in self._endpoint_schedule_by_source_event_id
        )
        if not schedules:
            if self._typing_is_active(now=self._ingress_now()):
                return {
                    "continuation_probability_bp": 0,
                    "confidence_bp": 0,
                    "typing_active": True,
                    "status": "fallback",
                    "model_id": None,
                    "evidence_summary": "typing_active; endpoint prediction pending",
                    "reason_codes": ["typing_active", "endpoint_prediction_pending"],
                    "authority": "advisory_only",
                }
            return None
        schedule = schedules[-1]
        probability = schedule.semantic_continuation_probability_bp
        confidence = schedule.semantic_confidence_bp
        compact_hint = schedule.semantic_compact_reply_hint_bp
        return {
            "continuation_probability_bp": (probability if probability is not None else 0),
            "confidence_bp": confidence if confidence is not None else 0,
            "compact_reply_hint_bp": compact_hint if compact_hint is not None else 5_000,
            "typing_active": "typing_active" in schedule.reason_codes,
            "status": "predicted" if schedule.status == "predicted" else "fallback",
            "model_id": schedule.model_id,
            "evidence_summary": (
                schedule.semantic_evidence_summary
                or " ; ".join(schedule.reason_codes)
                or "endpoint evidence unavailable"
            )[:512],
            "reason_codes": list(schedule.reason_codes),
            "authority": "advisory_only",
        }
    def _forget_endpoint_fragments(self, source_event_ids: tuple[str, ...]) -> None:
        consumed = set(source_event_ids)
        self._endpoint_fragments = deque(
            (item for item in self._endpoint_fragments if item[0] not in consumed),
            maxlen=8,
        )
        for source_event_id in consumed:
            self._endpoint_schedule_by_source_event_id.pop(source_event_id, None)
        for task, task_source_ids in tuple(self._endpoint_source_ids_by_task.items()):
            if not consumed.intersection(task_source_ids):
                continue
            if not task.done():
                task.cancel()
            self._endpoint_source_ids_by_task.pop(task, None)
            if self._endpoint_task is task:
                self._endpoint_task = None
    def _register_content_gap(
        self,
        *,
        received_at: datetime,
        previous_received_at: datetime | None,
        continuation_observed: bool,
    ) -> None:
        if previous_received_at is None:
            return
        if not continuation_observed:
            self._recent_gap_seconds.clear()
            return
        gap = (received_at - previous_received_at).total_seconds()
        if gap > self._TEMPO_WINDOW_SECONDS:
            self._recent_gap_seconds.clear()
        elif 0 < gap <= self._TEMPO_SAMPLE_CEILING_SECONDS:
            self._recent_gap_seconds.append(gap)
            self._personal_bubble_gap_seconds.append(gap)
    def _quiet_gap_seconds(self, text: str | None, *, burst: bool = False) -> float:
        del text
        if self._recent_gap_seconds:
            ordered = sorted(self._recent_gap_seconds)
            median = ordered[len(ordered) // 2]
            base = min(max(median * 1.3, self._MIN_QUIET_GAP_SECONDS), 0.7)
        else:
            base = self._DEFAULT_QUIET_GAP_SECONDS
        gap = min(max(base, self._MIN_QUIET_GAP_SECONDS), self._MAX_QUIET_GAP_SECONDS)
        if burst and self._recent_gap_seconds:
            cadence = self._recent_gap_seconds[-1]
            if cadence <= self._BURST_MAX_QUIET_GAP_SECONDS:
                gap = max(
                    gap,
                    min(cadence * 1.2, self._BURST_MAX_QUIET_GAP_SECONDS),
                )
        return gap
    def _volley_cadence_hold_seconds(self) -> float | None:
        if not self._recent_gap_seconds:
            return None
        ordered = sorted(self._recent_gap_seconds)
        median = ordered[len(ordered) // 2]
        cadence = max(median, self._recent_gap_seconds[-1])
        return min(
            self._VOLLEY_CADENCE_MAX_HOLD_SECONDS,
            max(self._BURST_CONTINUATION_QUIET_GAP_SECONDS, cadence * self._VOLLEY_CADENCE_SCALE),
        )
    @staticmethod
    def _derive_companion_attention_mode(projection: object) -> str | None:
        attention_map = getattr(projection, "v2_attention", None)
        companion_attention = (
            attention_map.get("agent:companion")
            if isinstance(attention_map, Mapping)
            else None
        )
        mode = getattr(companion_attention, "mode", None)
        if isinstance(mode, str) and mode:
            return mode
        plans = getattr(projection, "plans", None) or ()
        active_kinds = {
            str(getattr(plan, "activity_kind", "") or "").strip().lower()
            for plan in plans
            if getattr(plan, "status", None) == "active"
            and getattr(plan, "actor_ref", "agent:companion") in {None, "agent:companion"}
        }
        active_kinds.discard("")
        if not active_kinds:
            return None
        if active_kinds & {"sleep", "class", "exam"}:
            return "do_not_disturb"
        if active_kinds & {"study", "work", "exercise", "errand", "social"}:
            return "occupied"
        if active_kinds & {"meal", "creative", "chore", "hygiene"}:
            return "glancing"
        return "available"
    async def _attention_presence_hold_seconds(
        self,
        *,
        now: datetime,
        burst_fragment_count: int,
    ) -> float:
        if not self._attention_presence_pacing_enabled:
            return 0.0
        if (
            self._last_character_delivery_at is not None
            and 0.0 <= (now - self._last_character_delivery_at).total_seconds() <= 180.0
        ):
            return 0.0
        reader = self._action_due_projection_reader
        if reader is None:
            return 0.0
        try:
            projection = await reader()
        except Exception:
            return 0.0
        mode = self._derive_companion_attention_mode(projection)
        if burst_fragment_count >= 3:
            return 0.0 if mode == "available" else 0.6
        if mode in {"glancing", "recovering_attention"}:
            return 1.2
        if mode == "occupied":
            return 2.5
        if mode in {"deep_focus", "do_not_disturb"}:
            return 3.8
        return 0.0
    async def _hold_for_sender_rhythm(
        self,
        *,
        fragment: QQIngressFragment,
        received_at: datetime,
        burst_continuation: bool = False,
    ) -> None:
        self._rhythm_holds += 1
        try:
            quiet_gap = self._quiet_gap_seconds(fragment.text, burst=burst_continuation)
            presence_gap = await self._attention_presence_hold_seconds(
                now=received_at,
                burst_fragment_count=len(self._endpoint_fragments),
            )
            phone_in_hand = (
                self._last_character_delivery_at is not None
                and 0.0 <= (received_at - self._last_character_delivery_at).total_seconds() <= 180.0
            )
            if self._endpoint_inline_wait_seconds > self._ENDPOINT_INLINE_WAIT_SECONDS:
                inline_wait = (
                    min(self._endpoint_inline_wait_seconds, 0.35)
                    if (
                        phone_in_hand
                        and not burst_continuation
                        and len(self._endpoint_fragments) <= 1
                        and not self._typing_is_active(now=received_at)
                    )
                    else self._endpoint_inline_wait_seconds
                )
            else:
                inline_wait = min(self._ENDPOINT_INLINE_WAIT_SECONDS, quiet_gap)
            endpoint_gap, observed_endpoint_task = await self._endpoint_wait_seconds(
                timeout_seconds=inline_wait
            )
            if endpoint_gap is not None:
                if (
                    self._attention_presence_pacing_enabled
                    and not phone_in_hand
                    and endpoint_gap >= 1.2
                ):
                    endpoint_gap = min(endpoint_gap * 1.35, 3.2)
                quiet_gap = max(quiet_gap, endpoint_gap)
            if presence_gap > 0.0:
                quiet_gap = max(quiet_gap, presence_gap)
            if burst_continuation:
                quiet_gap = max(quiet_gap, self._BURST_CONTINUATION_QUIET_GAP_SECONDS)
                volley_hold = self._volley_cadence_hold_seconds()
                if volley_hold is not None:
                    quiet_gap = max(quiet_gap, volley_hold)
            hard_cap = received_at + timedelta(seconds=self._BURST_HOLD_CAP_SECONDS)
            yielded_at_quiet_edge = False
            while True:
                now = self._ingress_now()
                latest = self._last_content_received_at or received_at
                if self._endpoint_task is not observed_endpoint_task:
                    remaining_gap = max(
                        0.0,
                        quiet_gap - max(0.0, (now - latest).total_seconds()),
                    )
                    next_inline_wait = (
                        self._endpoint_inline_wait_seconds
                        if self._endpoint_inline_wait_seconds > self._ENDPOINT_INLINE_WAIT_SECONDS
                        else min(self._ENDPOINT_INLINE_WAIT_SECONDS, remaining_gap)
                    )
                    endpoint_gap, observed_endpoint_task = await self._endpoint_wait_seconds(
                        timeout_seconds=next_inline_wait
                    )
                    if endpoint_gap is not None:
                        if self._attention_presence_pacing_enabled and endpoint_gap >= 1.2:
                            endpoint_gap = min(endpoint_gap * 1.35, 3.2)
                        quiet_gap = max(
                            self._quiet_gap_seconds(
                                self._last_content_text,
                                burst=(latest > received_at),
                            ),
                            endpoint_gap,
                        )
                elif (
                    endpoint_gap is None
                    and observed_endpoint_task is not None
                    and observed_endpoint_task.done()
                ):
                    endpoint_gap, observed_endpoint_task = await self._endpoint_wait_seconds(
                        timeout_seconds=0.0
                    )
                    if endpoint_gap is not None:
                        if self._attention_presence_pacing_enabled and endpoint_gap >= 1.2:
                            endpoint_gap = min(endpoint_gap * 1.35, 3.2)
                        quiet_gap = max(
                            self._quiet_gap_seconds(
                                self._last_content_text,
                                burst=(latest > received_at),
                            ),
                            endpoint_gap,
                        )
                if latest > received_at or (
                    self._attention_presence_pacing_enabled
                    and len(self._endpoint_fragments) > 1
                ):
                    cadence_gap = self._quiet_gap_seconds(self._last_content_text, burst=True)
                    multi_bubble_floor = 1.6 if self._attention_presence_pacing_enabled else 0.0
                    quiet_gap = max(cadence_gap, endpoint_gap or 0.0, multi_bubble_floor)
                    volley_hold = self._volley_cadence_hold_seconds()
                    if (
                        self._attention_presence_pacing_enabled
                        and len(self._endpoint_fragments) >= 3
                        and (endpoint_gap is None or endpoint_gap < 1.2)
                        and volley_hold is None
                    ):
                        quiet_gap = min(quiet_gap, 0.9)
                    if volley_hold is not None:
                        quiet_gap = max(quiet_gap, volley_hold)
                elif burst_continuation:
                    volley_hold = self._volley_cadence_hold_seconds()
                    if volley_hold is not None:
                        quiet_gap = max(quiet_gap, volley_hold)
                typing_at = self._last_typing_started_at
                typing_active = (
                    self._typing_hard_hold_enabled
                    and typing_at is not None
                    and self._typing_is_active(now=now)
                )
                if (
                    self._barge_in_enabled
                    and typing_at is not None
                    and typing_active
                    and (now - typing_at).total_seconds() >= self._barge_in_probe_seconds
                ):
                    self._capture_ready_endpoint_schedule()
                    return
                if typing_at is not None and typing_at > latest and typing_active:
                    latest = typing_at
                quiet_for = (now - latest).total_seconds()
                if quiet_for >= quiet_gap or now >= hard_cap:
                    if not yielded_at_quiet_edge and now < hard_cap:
                        yielded_at_quiet_edge = True
                        await asyncio.sleep(0)
                        continue
                    return
                sleep_seconds = min(
                    max(quiet_gap - quiet_for, 0.005),
                    max((hard_cap - now).total_seconds(), 0.005),
                )
                if self._last_typing_started_at is None and not self._typing_signal_event.is_set():
                    await self._ingress_sleep(sleep_seconds)
                else:
                    await self._sleep_for_rhythm_or_typing(sleep_seconds)
        finally:
            self._rhythm_holds -= 1
    async def _sleep_for_rhythm_or_typing(self, delay: float) -> None:
        sleeper = asyncio.create_task(self._ingress_sleep(delay))
        typing_signal = asyncio.create_task(self._typing_signal_event.wait())
        try:
            done, _pending = await asyncio.wait(
                (sleeper, typing_signal),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if sleeper in done:
                await sleeper
            if typing_signal in done:
                await typing_signal
                self._typing_signal_event.clear()
        finally:
            for task in (sleeper, typing_signal):
                if not task.done():
                    task.cancel()
            await asyncio.gather(sleeper, typing_signal, return_exceptions=True)
    def submission_state(self, source_event_id: str) -> str | None:
        if self._ingress_store is None or not source_event_id:
            return None
        submitted = self._ingress_store.submission(source_event_id)
        return submitted.state if submitted is not None else None
    def stored_fragment(self, source_event_id: str) -> QQIngressFragment | None:
        if self._ingress_store is None or not source_event_id:
            return None
        getter = getattr(self._ingress_store, "fragment", None)
        return getter(source_event_id) if callable(getter) else None
    def _visible_turn_in_flight(self) -> bool:
        return self._visible_turn_depth > 0
    async def drain_ingress_once(self) -> QQC2CIngressResult | None:
        self._require_open()
        task = self._start_owned_scheduler_lane_task(
            self._drain_ingress_once_admitted(),
            name="qq-c2c-owned-scheduler-lane:drain-ingress",
        )
        return await asyncio.shield(task)
    async def _drain_ingress_once_admitted(self) -> QQC2CIngressResult | None:
        if self._ingress_store is None:
            return None
        if self._rhythm_holds > 0:
            return None
        async with self._ingress_lock:
            batch = self._ingress_store.claim_due(now=self._ingress_now())
        if batch is None:
            return None
        return await self._run_visible_ingress_batch_once(batch)
    async def _run_visible_ingress_batch_once(
        self,
        batch: QQIngressBatch,
    ) -> QQC2CIngressResult:
        async with self._ingress_lock:
            task = self._ingress_batch_tasks.get(batch.batch_id)
            if task is None:
                task = asyncio.create_task(
                    self._run_visible_ingress_batch(batch),
                    name=f"qq-c2c-ingress-batch:{batch.batch_id}",
                )
                self._ingress_batch_tasks[batch.batch_id] = task
                task.add_done_callback(
                    lambda completed, batch_id=batch.batch_id: self._finish_ingress_batch_task(
                        batch_id, completed
                    )
                )
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                async with self._ingress_lock:
                    if self._ingress_batch_tasks.get(batch.batch_id) is task:
                        self._ingress_batch_tasks.pop(batch.batch_id, None)
    def _finish_ingress_batch_task(
        self,
        batch_id: str,
        task: asyncio.Task[QQC2CIngressResult],
    ) -> None:
        if self._ingress_batch_tasks.get(batch_id) is task:
            self._ingress_batch_tasks.pop(batch_id, None)
        if not task.cancelled():
            task.exception()
    async def _run_visible_ingress_batch(self, batch: QQIngressBatch) -> QQC2CIngressResult:
        try:
            async with self._provider_reconciliation_gate.visible_turn():
                self._visible_turn_depth += 1
                try:
                    return await self._process_ingress_batch(batch)
                finally:
                    self._visible_turn_depth -= 1
        finally:
            if self._action_due_wake is not None and not self._closed:
                await self._action_due_wake.refresh()
    async def _latest_inbound_projection_for_outcome(
        self,
        outcome: object,
    ) -> object | None:
        observation_ref = getattr(outcome, "observation_ref", None)
        if not isinstance(observation_ref, str) or not observation_ref:
            return None
        if self._action_due_projection_reader is None:
            return None
        projection: object | None = None
        for attempt_ordinal in range(2):
            try:
                projection = await self._read_action_due_projection()
                break
            except Exception as exc:
                if attempt_ordinal == 0:
                    await asyncio.sleep(0)
                    continue
                _LOG.warning(
                    "world v2 system notice latest-inbound reads exhausted "
                    "error_type=%s",
                    type(exc).__name__,
                )
                return None
        if projection is None:
            return None
        observations = tuple(getattr(projection, "message_observations", ()) or ())
        if not observations:
            return None
        latest = max(
            observations,
            key=lambda item: (
                int(getattr(item, "world_revision", 0) or 0),
                str(getattr(item, "observation_id", "")),
            ),
        )
        return projection if getattr(latest, "observation_id", None) == observation_ref else None
    async def _outcome_owns_latest_inbound(self, outcome: object) -> bool:
        return await self._latest_inbound_projection_for_outcome(outcome) is not None
    def _system_notice_authority(
        self,
        projection: object,
        *,
        excluding_source_event_ids: tuple[str, ...] = (),
    ) -> bool | SystemNoticeAuthority:
        if not isinstance(self._ingress_store, SQLiteQQIngressStore):
            return True
        coordinates = tuple(
            getattr(projection, name, None)
            for name in (
                "world_revision",
                "deliberation_revision",
                "ledger_sequence",
            )
        )
        if any(type(value) is not int or value < 0 for value in coordinates):
            return True
        world_revision, deliberation_revision, ledger_sequence = coordinates
        return SystemNoticeAuthority(
            expected_cursor=ProjectionCursor(
                world_revision=world_revision,
                deliberation_revision=deliberation_revision,
                ledger_sequence=ledger_sequence,
            ),
            excluding_source_event_ids=excluding_source_event_ids,
        )
    async def _process_ingress_batch(self, batch: QQIngressBatch) -> QQC2CIngressResult:
        observed_started_ns = min(
            (
                started_ns
                for source_event_id in batch.source_event_ids
                if (started_ns := self._arrival_ns_by_source_event_id.get(source_event_id))
                is not None
            ),
            default=None,
        )
        if self._idle_heartbeat_seconds > 0:
            logical_from = await self._host.current_logical_time()
            if logical_from is not None and batch.observed_at > logical_from:
                tick_id = "tick:qq-c2c-inbound:" + batch.batch_id
                tick_outcome = await self._host.tick(
                    PlatformClockTick(
                        tick_id=tick_id,
                        logical_time_from=logical_from,
                        logical_time_to=batch.observed_at,
                        observed_at=batch.observed_at,
                        trace_id=f"trace:qq-c2c-v2:{tick_id}",
                        causation_id=f"ingress:qq-c2c-v2:{batch.batch_id}",
                        correlation_id=f"clock:qq-c2c-v2:{self._recipient_id}",
                        reason="qq_c2c_inbound",
                        run_life_ecology=False,
                    )
                )
                if tick_outcome.status not in {"observed_only", "deferred"}:
                    raise RuntimeError("QQ C2C inbound clock was not accepted")
        metadata = dict(batch.metadata)
        metadata.setdefault("processing_started_at", metadata.get("window_closed_at"))
        attention_advisory = self._endpoint_attention_advisory(batch.source_event_ids)
        if attention_advisory is not None:
            metadata["turn_attention_advisory"] = attention_advisory
        self._forget_endpoint_fragments(batch.source_event_ids)
        processing_started_at = _parse_metadata_time(metadata.get("processing_started_at"))
        turn_budget = (
            self._interactive_turn_budget_policy.start(
                processing_started_at=processing_started_at,
                ingress_started_at=_parse_metadata_time(metadata.get("window_opened_at")),
            )
            if self._interactive_turn_budget_policy is not None
            else None
        )
        inbound = PlatformInbound(
            platform="qq",
            platform_user_id=batch.recipient_id,
            platform_message_id=batch.platform_message_id,
            text=batch.text,
            observed_at=batch.observed_at,
            trace_id=f"trace:qq-c2c-v2:{batch.recipient_id}:{batch.batch_id}",
            attachment_refs=batch.attachment_refs,
            coalescing_metadata=metadata,
        )
        outcome = await self._host.inbound(inbound)
        system_notice_failure = _system_notice_failure_code(outcome)
        dispatch_terminal_failure = False
        action_ids = tuple(
            dict.fromkeys((*outcome.authorized_action_ids, *outcome.scheduled_action_ids))
        )
        self._recent_exchange_shapes.append((batch.batch_id, len(batch.source_event_ids), 0))
        retained_exchange_ids = {exchange_id for exchange_id, _, _ in self._recent_exchange_shapes}
        self._exchange_id_by_action_id = {
            existing_action_id: exchange_id
            for existing_action_id, exchange_id in self._exchange_id_by_action_id.items()
            if exchange_id in retained_exchange_ids
        }
        self._exchange_id_by_action_id.update(
            {candidate_action_id: batch.batch_id for candidate_action_id in action_ids}
        )
        action_id = next(iter(action_ids), None)
        if action_id is not None:
            dispatch_ack_recorded = False
            visible_reply_recorded = False
            first_visible_reply_ns: int | None = None
            for candidate_action_id in action_ids:
                await self._pace_followup_beat(
                    target_action_id=candidate_action_id,
                    excluding_source_event_ids=batch.source_event_ids,
                )
                await self._hold_before_send_while_peer_typing(
                    excluding_source_event_ids=batch.source_event_ids,
                )
                drain_task = self._start_owned_action_drain(candidate_action_id)
                dispatch_seconds = (
                    turn_budget.remaining(include_reserve=True) if turn_budget is not None else None
                )
                min_dispatch_seconds = (
                    max(turn_budget.acceptance_dispatch_reserve_seconds, 5.0)
                    if turn_budget is not None
                    and turn_budget.acceptance_dispatch_reserve_seconds >= 1.0
                    else (
                        turn_budget.acceptance_dispatch_reserve_seconds
                        if turn_budget is not None
                        else None
                    )
                )
                if (
                    dispatch_seconds is not None
                    and min_dispatch_seconds is not None
                    and dispatch_seconds < min_dispatch_seconds
                ):
                    dispatch_seconds = min_dispatch_seconds
                    _LOG.warning(
                        "world v2 dispatch grace trace=%s "
                        "reason=turn_budget_exhausted grace_seconds=%.3f",
                        inbound.trace_id,
                        dispatch_seconds,
                    )
                if dispatch_seconds is None:
                    result = await asyncio.shield(drain_task)
                else:
                    try:
                        async with asyncio.timeout(dispatch_seconds):
                            result = await asyncio.shield(drain_task)
                    except TimeoutError:
                        result = None
                        _LOG.warning(
                            "world v2 dispatch deferred trace=%s "
                            "reason=turn_budget_exhausted action_id=%s",
                            inbound.trace_id,
                            candidate_action_id,
                        )
                if result is not None and result.action_id not in {None, candidate_action_id}:
                    raise RuntimeError("targeted QQ C2C drain returned a different Action")
                if result is not None and getattr(result, "status", None) in {
                    "deferred_ingress",
                    "not_due",
                }:
                    break
                settled_user_visible_dispatch = (
                    outcome.status == "action_authorized"
                    and result is not None
                    and result.status == "settled"
                    and result.action_kind in USER_VISIBLE_PLATFORM_ACTION_KINDS
                    and result.provider_status
                    in {
                        "provider_accepted",
                        "delivered",
                    }
                )
                if (
                    result is not None
                    and result.action_kind in USER_VISIBLE_PLATFORM_ACTION_KINDS
                    and result.provider_status
                    in {"failed", "unknown", "cancelled", "expired"}
                ):
                    dispatch_terminal_failure = True
                if (
                    not dispatch_ack_recorded
                    and settled_user_visible_dispatch
                    and result.provider_status == "provider_accepted"
                ):
                    record_dispatch_ack()
                    dispatch_ack_recorded = True
                if (
                    not visible_reply_recorded
                    and settled_user_visible_dispatch
                    and result.provider_status == "delivered"
                ):
                    record_visible_reply()
                    visible_reply_recorded = True
                    self._last_character_delivery_at = self._ingress_now()
                    first_visible_reply_ns = self._observation_clock_ns()
            if first_visible_reply_ns is not None and observed_started_ns is not None:
                _LOG.warning(
                    "world v2 user_perceived trace=%s "
                    "user_perceived_reply_ms=%.1f status=%s "
                    "measurement_clock=monotonic",
                    inbound.trace_id,
                    max(
                        0.0,
                        (first_visible_reply_ns - observed_started_ns) / 1_000_000,
                    ),
                    outcome.status,
                )
            media_request_lookup = getattr(self._host, "media_request_for_actions", None)
            media_advance = getattr(self._host, "drain_media_preview_once", None)
            if (
                (dispatch_ack_recorded or visible_reply_recorded)
                and callable(media_request_lookup)
                and callable(media_advance)
                and await media_request_lookup(action_ids)
            ):
                try:
                    media_result = await media_advance(
                        trace_id=inbound.trace_id + ":media-request",
                        correlation_id=batch.batch_id,
                    )
                    _LOG.info(
                        "world v2 role-owned media wake batch=%s status=%s reason=%s",
                        batch.batch_id,
                        getattr(media_result, "status", "unknown"),
                        getattr(media_result, "reason_code", None),
                    )
                except Exception as exc:
                    _LOG.error(
                        "world v2 role-owned media wake failed batch=%s error=%s",
                        batch.batch_id,
                        type(exc).__name__,
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )
        notice_failure_code = (
            "reply_dispatch_terminal_failure"
            if dispatch_terminal_failure
            else system_notice_failure
        )
        if notice_failure_code is not None and not await self._outcome_owns_latest_inbound(outcome):
            notice_failure_code = None
        if notice_failure_code is not None and self._system_notice_dispatcher is not None:
            async def notice_still_owns_latest_inbound() -> bool | SystemNoticeAuthority:
                if self._ingress_store is None or self._ingress_store.has_uncommitted_content(
                    excluding_source_event_ids=batch.source_event_ids,
                ):
                    return False
                projection = await self._latest_inbound_projection_for_outcome(outcome)
                if (
                    projection is None
                    or self._ingress_store is None
                    or self._ingress_store.has_uncommitted_content(
                        excluding_source_event_ids=batch.source_event_ids,
                    )
                ):
                    return False
                return self._system_notice_authority(
                    projection,
                    excluding_source_event_ids=batch.source_event_ids,
                )
            try:
                await self._system_notice_dispatcher.notify(
                    notice_key=f"system-notice:qq-ingress:{batch.batch_id}",
                    recipient_id=self._recipient_id,
                    failure_code=notice_failure_code,
                    still_current=notice_still_owns_latest_inbound,
                )
            except Exception as exc:
                _LOG.error(
                    "world v2 system notice failed batch=%s error=%s",
                    batch.batch_id,
                    type(exc).__name__,
                )
        self._ingress_store.complete(
            batch_id=batch.batch_id,
            outcome_status=outcome.status,
            action_id=action_id,
        )
        for source_event_id in batch.source_event_ids:
            self._arrival_ns_by_source_event_id.pop(source_event_id, None)
        return QQC2CIngressResult(
            status=outcome.status,
            action_id=action_id,
            canonical_user_id=self._canonical_user_id,
        )
    async def _read_action_due_projection(self) -> object:
        reader = self._action_due_projection_reader
        if reader is None:
            raise RuntimeError("QQ due wake requires its configured projection reader")
        projection = reader()
        if isinstance(projection, Awaitable):
            projection = await projection
        return projection
    async def _action_due_wake_projection(self) -> object:
        projection = await self._read_action_due_projection()
        actions = tuple(getattr(projection, "actions", ()) or ())
        if getattr(projection, "trigger_processes", None) is not None:
            from .expression_reconsideration import expression_beat_is_gated
            def is_blocked_unsent_expression(action: object) -> bool:
                if getattr(action, "state", None) not in {"authorized", "scheduled", "claimed"}:
                    return False
                plan_id = getattr(action, "expression_plan_id", None)
                beat_id = getattr(action, "expression_beat_id", None)
                if plan_id is None or beat_id is None:
                    return False
                return expression_beat_is_gated(projection=projection, plan_id=plan_id, beat_id=beat_id)
            actions = tuple(
                action for action in actions
                if not is_blocked_unsent_expression(action)
            )
        if self._system_notice_dispatcher is None:
            return _QQDueWakeProjection(actions=actions)
        notice_markers = tuple(
            _TechnicalNoticeDueMarker(not_before=candidate.due_at)
            for candidate in expression_episode_technical_notice_candidates(projection)
            if candidate.notice_key not in self._technical_notice_attempted_keys
        )
        return _QQDueWakeProjection(actions=(*actions, *notice_markers))
    async def _notify_due_expression_technical_failures(
        self,
        *,
        through: datetime,
        projection: object,
    ) -> None:
        dispatcher = self._system_notice_dispatcher
        if dispatcher is None:
            return
        for candidate in expression_episode_technical_notice_candidates(projection):
            if (
                candidate.due_at > through
                or candidate.notice_key in self._technical_notice_attempted_keys
            ):
                continue
            result = await dispatcher.notify(
                notice_key=candidate.notice_key,
                recipient_id=self._recipient_id,
                failure_code=(
                    "expression_technical_retry_pending_after_grace:"
                    + candidate.policy_id
                ),
                still_current=(
                    lambda candidate=candidate: self._technical_notice_still_current(
                        candidate,
                        through=through,
                    )
                ),
            )
            if result.durable_terminal:
                self._technical_notice_attempted_keys.add(candidate.notice_key)
            _LOG.info(
                "world v2 delayed system notice trigger=%s policy=%s status=%s",
                candidate.trigger_id,
                candidate.policy_id,
                result.status,
            )
    async def _technical_notice_still_current(
        self,
        candidate: ExpressionTechnicalNoticeCandidate,
        *,
        through: datetime,
    ) -> bool | SystemNoticeAuthority:
        if self._ingress_store is None or self._ingress_store.has_uncommitted_content():
            return False
        try:
            projection = await self._read_action_due_projection()
        except Exception as exc:
            _LOG.warning(
                "world v2 delayed system notice authority read failed "
                "error_type=%s",
                type(exc).__name__,
            )
            return False
        still_current = any(
            current.notice_key == candidate.notice_key
            and current.observation_id == candidate.observation_id
            and current.trigger_id == candidate.trigger_id
            and current.policy_id == candidate.policy_id
            and current.due_at == candidate.due_at
            and current.due_at <= through
            for current in expression_episode_technical_notice_candidates(projection)
        )
        if (
            not still_current
            or self._ingress_store is None
            or self._ingress_store.has_uncommitted_content()
        ):
            return False
        return self._system_notice_authority(projection)
    async def _wake_due_actions(self) -> object | None:
        if self._closed:
            return
        projection = await self._read_action_due_projection()
        due_at = ActionDueWake.nearest_due(projection)
        wall_now = self._action_due_now()
        if due_at is None or due_at > wall_now:
            await self._notify_due_expression_technical_failures_after_recovery(
                through=wall_now,
            )
            return
        provider_only_clock = self._provider_accepted_only_due(
            projection,
            through=wall_now,
        )
        if provider_only_clock:
            await self._provider_reconciliation_gate.acquire_reconciliation()
            if self._closed:
                await self._provider_reconciliation_gate.release_reconciliation()
                return
        observed_at = due_at
        tick_id = "tick:qq-c2c-action-due:" + observed_at.isoformat()
        try:
            async with self._lock:
                logical_from = await self._host.current_logical_time()
                if logical_from is not None and observed_at > logical_from:
                    await self._host.tick(
                        PlatformClockTick(
                            tick_id=tick_id,
                            logical_time_from=logical_from,
                            logical_time_to=observed_at,
                            observed_at=observed_at,
                            trace_id=f"trace:qq-c2c-v2:tick:{tick_id}",
                            causation_id=f"scheduler:qq-c2c-v2:{tick_id}",
                            correlation_id=f"clock:qq-c2c-v2:{self._recipient_id}",
                            reason="qq_c2c_action_due_wake",
                            run_life_ecology=False,
                        )
                    )
        finally:
            if provider_only_clock:
                await self._provider_reconciliation_gate.release_reconciliation()
        for _ in range(8):
            result = await self._drain_scheduled_action_once()
            if getattr(result, "status", None) == "deferred_ingress":
                return result
            if getattr(result, "status", None) == "deferred_visible_turn":
                await self._provider_reconciliation_gate.wait_for_visible_turns()
                continue
            if result is None or getattr(result, "status", None) in {
                "idle",
                "not_due",
            }:
                break
        await self._notify_due_expression_technical_failures_after_recovery(
            through=wall_now,
        )
    async def _notify_due_expression_technical_failures_after_recovery(
        self,
        *,
        through: datetime,
    ) -> None:
        if self._system_notice_dispatcher is None:
            return
        async with self._scheduled_work_lock:
            projection = await self._read_action_due_projection()
            await self._notify_due_expression_technical_failures(
                through=through,
                projection=projection,
            )
    @staticmethod
    def _provider_accepted_only_due(projection: object, *, through: datetime) -> bool:
        saw_provider_accepted = False
        for action in getattr(projection, "actions", ()):
            state = getattr(action, "state", None)
            due = None
            if state in {"authorized", "scheduled"}:
                due = getattr(action, "not_before", None)
            elif state in {"claimed", "dispatch_started", "provider_accepted"}:
                lease = getattr(action, "claim_lease", None)
                due = getattr(lease, "expires_at", None)
            if not isinstance(due, datetime) or due > through:
                continue
            if state != "provider_accepted":
                return False
            saw_provider_accepted = True
        return saw_provider_accepted
    async def tick(
        self,
        *,
        tick_id: str,
        logical_time_from: datetime,
        logical_time_to: datetime,
        observed_at: datetime,
        reason: str,
        run_life_ecology: bool = True,
    ) -> str:
        self._require_open()
        task = self._start_owned_scheduler_lane_task(
            self._tick_admitted(
                tick_id=tick_id,
                logical_time_from=logical_time_from,
                logical_time_to=logical_time_to,
                observed_at=observed_at,
                reason=reason,
                run_life_ecology=run_life_ecology,
            ),
            name=f"qq-c2c-owned-scheduler-lane:tick:{tick_id}",
        )
        return await asyncio.shield(task)
    async def _tick_admitted(
        self,
        *,
        tick_id: str,
        logical_time_from: datetime,
        logical_time_to: datetime,
        observed_at: datetime,
        reason: str,
        run_life_ecology: bool,
    ) -> str:
        trace_id = f"trace:qq-c2c-v2:tick:{tick_id}"
        correlation_id = f"clock:qq-c2c-v2:{self._recipient_id}"
        async with self._lock:
            outcome = await self._host.tick(
                PlatformClockTick(
                    tick_id=tick_id,
                    logical_time_from=logical_time_from,
                    logical_time_to=logical_time_to,
                    observed_at=observed_at,
                    trace_id=trace_id,
                    causation_id=f"scheduler:qq-c2c-v2:{tick_id}",
                    correlation_id=correlation_id,
                    reason=reason,
                    run_life_ecology=False,
                )
            )
        if run_life_ecology and not self._visible_turn_in_flight():
            async with self._scheduled_work_lock:
                await self._advance_life_ecology_for_committed_tick(
                    tick_id=tick_id,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                )
        return outcome.status
    async def _advance_life_ecology_for_committed_tick(
        self,
        *,
        tick_id: str,
        trace_id: str,
        correlation_id: str,
    ) -> object | None:
        advance = getattr(self._host, "advance_life_ecology_once", None)
        if not callable(advance):
            return None
        return await advance(
            wake_event_ref=f"event:trigger:clock:{tick_id}",
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
    async def drain(
        self, *, max_action_units: int = 8, max_background_units: int = 8
    ) -> QQC2CDrainResult:
        self._require_open()
        if not 0 <= max_action_units <= 64 or not 0 <= max_background_units <= 64:
            raise ValueError("QQ C2C drain limits must be between 0 and 64")
        task = self._start_owned_scheduler_lane_task(
            self._drain_admitted(
                max_action_units=max_action_units,
                max_background_units=max_background_units,
            ),
            name="qq-c2c-owned-scheduler-lane:drain",
        )
        return await asyncio.shield(task)
    def memory_runtime_profile(self):
        return self._host.memory_runtime_profile()
    async def initialize_prehistory_once(self, *, allow_model_call: bool = False, batch_size: int = 1, mode: str | None = None):
        self._require_open()
        task = self._start_owned_scheduler_lane_task(
            self._initialize_prehistory_admitted(allow_model_call=allow_model_call, batch_size=batch_size, mode=mode),
            name="qq-c2c-owned-scheduler-lane:prehistory-initialization",
        )
        return await asyncio.shield(task)
    async def _initialize_prehistory_admitted(self, *, allow_model_call: bool, batch_size: int = 1, mode: str | None = None):
        async with self._scheduled_work_lock:
            return await self._host.initialize_prehistory_once(
                allow_model_call=allow_model_call, batch_size=batch_size, mode=mode,
            )
    async def _drain_admitted(
        self,
        *,
        max_action_units: int,
        max_background_units: int,
    ) -> QQC2CDrainResult:
        async with self._scheduled_work_lock:
            result = await self._drain_serialized(
                max_action_units=max_action_units,
                max_background_units=max_background_units,
            )
        if self._action_due_wake is not None:
            await self._action_due_wake.refresh()
        return result
    async def _drain_serialized(
        self, *, max_action_units: int, max_background_units: int
    ) -> QQC2CDrainResult:
        drained = await self._host.drain_scheduled_work(
            max_action_units=max_action_units,
            max_background_units=max_background_units,
            media_preview_trace_id="trace:qq-c2c-v2:media-preview",
            media_preview_correlation_id=(
                f"correlation:qq-c2c-v2:media-preview:{self._recipient_id}"
            ),
            action_pump_once=self._drain_scheduled_action_once,
        )
        return QQC2CDrainResult(
            action_statuses=drained.action_statuses,
            background_statuses=drained.background_statuses,
        )
    def latency_samples(self) -> tuple[ProductionLatencySample, ...]:
        return self._host.latency_samples()
    def action_due_wake_diagnostics(self) -> dict[str, float | int | None]:
        if self._action_due_wake is None:
            return {
                "wake_count": 0,
                "wake_latency_ms_p50": None,
                "wake_latency_ms_p95": None,
                "failure_count": 0,
                "permanent_failure_count": 0,
            }
        return self._action_due_wake.diagnostics()
    async def scheduler_once(
        self,
        *,
        observed_at: datetime,
        max_action_units: int = 8,
        max_background_units: int = 8,
    ) -> QQC2CDrainResult:
        self._require_open()
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("QQ C2C scheduler time must be timezone-aware")
        if not 0 <= max_action_units <= 64 or not 0 <= max_background_units <= 64:
            raise ValueError("QQ C2C scheduler drain limits must be between 0 and 64")
        task = self._start_owned_scheduler_lane_task(
            self._scheduler_once_admitted(
                observed_at=observed_at,
                max_action_units=max_action_units,
                max_background_units=max_background_units,
            ),
            name="qq-c2c-owned-scheduler-lane:scheduler",
        )
        return await asyncio.shield(task)
    async def _drain_direct_background_once(self) -> tuple[object | None, str | None]:
        try:
            return await self._host.drain_background_once(), None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - scheduler isolation boundary
            _LOG.exception("world v2 direct background scheduler unit failed")
            return None, "technical_failure:" + type(exc).__name__.lower()
    async def _scheduler_once_admitted(
        self,
        *,
        observed_at: datetime,
        max_action_units: int,
        max_background_units: int,
    ) -> QQC2CDrainResult:
        scheduler_started_at = self._ingress_now()
        for _ in range(8):
            if await self._drain_ingress_once_admitted() is None:
                break
        result = await self._scheduler_once_serialized(
            observed_at=observed_at,
            max_action_units=max_action_units,
            max_background_units=max_background_units,
            scheduler_started_at=scheduler_started_at,
        )
        if self._action_due_wake is not None:
            await self._action_due_wake.refresh()
        return result
    async def scheduler_wake_snapshot(self) -> SchedulerWakeSnapshot:
        self._require_open()
        async with self._lock:
            self._require_open()
            logical_time = await self._host.current_logical_time()
            return await self._read_scheduler_wake_snapshot(logical_time=logical_time)
    async def _read_scheduler_wake_snapshot(
        self, *, logical_time: datetime | None
    ) -> SchedulerWakeSnapshot:
        due_projection_reader = getattr(self._host, "action_due_projection", None)
        initiative_due_reader = getattr(self._host, "social_initiative_next_due", None)
        private_impression_due_reader = getattr(self._host, "private_impression_next_due", None)
        life_due_reader = getattr(self._host, "life_ecology_next_due", None)
        memory_due_reader = getattr(self._host, "memory_consolidation_next_due", None)
        world_stimulus_due_reader = getattr(self._host, "world_stimulus_retry_next_due", None)
        due_projection = (
            await due_projection_reader() if callable(due_projection_reader) else None
        )
        dues = collect_clock_wake_dues(
            due_projection,
            computed={
                "world_stimulus.technical_retry": (await world_stimulus_due_reader() if callable(world_stimulus_due_reader) else None),
                "memory.candidate_consolidation": (await memory_due_reader() if callable(memory_due_reader) else None),
                "social.initiative.cadence": (
                    await initiative_due_reader() if callable(initiative_due_reader) else None
                ),
                "private_impression.interval": (
                    await private_impression_due_reader()
                    if callable(private_impression_due_reader)
                    else None
                ),
                "life.ecology": (
                    await life_due_reader() if callable(life_due_reader) else None
                ),
            },
        )
        return SchedulerWakeSnapshot(logical_time=logical_time, dues=dues)
    async def _scheduler_once_serialized(
        self,
        *,
        observed_at: datetime,
        max_action_units: int = 8,
        max_background_units: int = 8,
        scheduler_started_at: datetime,
    ) -> QQC2CDrainResult:
        pre_background: list[str] = []
        background_remaining = max_background_units
        priority_action_ids: list[str] = []
        heartbeat_life_wake: tuple[str, str, str] | None = None
        from .delayed_trigger_owner_registry import life_ecology_clock_wake_kinds
        life_wake_kinds = life_ecology_clock_wake_kinds()
        def remember_priority_actions(result: object) -> bool:
            candidates: list[str] = []
            action_id = getattr(result, "action_id", None)
            if isinstance(action_id, str) and action_id:
                candidates.append(action_id)
            authorized = getattr(result, "authorized_action_ids", ())
            if isinstance(authorized, (tuple, list)):
                candidates.extend(item for item in authorized if isinstance(item, str) and item)
            for candidate in candidates:
                if candidate not in priority_action_ids:
                    priority_action_ids.append(candidate)
            return bool(candidates)
        due_projection_reader = getattr(self._host, "action_due_projection", None)
        initiative_due_reader = getattr(self._host, "social_initiative_next_due", None)
        retry_due_before_tick = None
        retry_logical_from = None
        async with self._scheduled_work_lock:
            if callable(due_projection_reader):
                due_projection = await due_projection_reader()
                def _safe_retry_due(reader: object) -> datetime | None:
                    if not callable(reader):
                        return None
                    try:
                        value = reader(due_projection)
                    except AttributeError:
                        return None
                    return value if isinstance(value, datetime) else None
                retry_due_before_tick = min(
                    (
                        value
                        for value in (
                            _safe_retry_due(next_expression_retry_due),
                            _safe_retry_due(next_proactive_retry_due),
                        )
                        if value is not None
                    ),
                    default=None,
                )
                retry_logical_from = getattr(due_projection, "logical_time", None)
            post_tick_retry_reserve = int(
                retry_logical_from is not None
                and retry_due_before_tick is not None
                and retry_logical_from < retry_due_before_tick
                and background_remaining > 0
            )
            retry_due_now = (
                retry_logical_from is not None
                and retry_due_before_tick is not None
                and retry_due_before_tick <= retry_logical_from
            )
            if (
                self._external_world_perception_hub is not None
                and not retry_due_now
                and (background_remaining - post_tick_retry_reserve) > 0
                and not self._visible_turn_in_flight()
            ):
                try:
                    perception_result = await self._external_world_perception_hub.advance_once(
                        observed_at=observed_at
                    )
                except Exception:
                    _LOG.exception("external world perception scheduler unit failed")
                    background_remaining -= 1
                    pre_background.append("external-perception:technical-failure")
                else:
                    units = min(
                        background_remaining - post_tick_retry_reserve,
                        perception_result.progressed_units,
                    )
                    background_remaining -= units
                    if perception_result.status != "idle":
                        pre_background.append("external-perception:" + perception_result.status)
            for _ in range(background_remaining - post_tick_retry_reserve):
                if self._visible_turn_in_flight():
                    break
                result, failure_status = await self._drain_direct_background_once()
                if failure_status is not None:
                    pre_background.append(failure_status)
                    background_remaining -= 1
                    continue
                await asyncio.sleep(0)
                if self._visible_turn_in_flight():
                    break
                if result is None:
                    break
                work_status = getattr(result, "work_status", None)
                if getattr(result, "status", None) == "idle" and work_status is None:
                    break
                pre_background.append(str(work_status or "processed"))
                background_remaining -= 1
                if remember_priority_actions(result):
                    break
        scheduler_finished_work_at = self._ingress_now()
        elapsed = scheduler_finished_work_at - scheduler_started_at
        if elapsed.total_seconds() < 0:
            elapsed = timedelta(0)
        tick_boundary = observed_at + elapsed
        async with self._lock:
            logical_from = await self._host.current_logical_time()
            reached_technical_retry = False
            for _ in range(_MAX_EXACT_DUE_ADVANCES):
                if logical_from is None:
                    break
                wake_snapshot = await self._read_scheduler_wake_snapshot(logical_time=logical_from)
                wake_dues = wake_snapshot.dues
                selected_due = select_clock_wake(
                    after=logical_from,
                    through=tick_boundary,
                    dues=wake_dues,
                )
                if selected_due is None:
                    if heartbeat_life_wake is None and callable(due_projection_reader):
                        recovery_projection = await due_projection_reader()
                        for transition in reversed(getattr(
                            recovery_projection, "clock_transition_history", ()
                        )):
                            if (
                                transition.logical_time_to <= logical_from
                                and transition.clock_event_ref.startswith("event:trigger:clock:")
                                and any(
                                    item.kind in life_wake_kinds
                                    and item.wake_policy == "exact_future"
                                    and transition.logical_time_from < item.due_at
                                    <= transition.logical_time_to
                                    for item in wake_dues
                                )
                            ):
                                recovered_tick_id = transition.clock_event_ref.removeprefix(
                                    "event:trigger:clock:"
                                )
                                heartbeat_life_wake = (
                                    recovered_tick_id,
                                    f"trace:qq-c2c-v2:{recovered_tick_id}",
                                    f"clock:qq-c2c-v2:{self._recipient_id}",
                                )
                                break
                    break
                tick_target = selected_due.due_at
                tick_reason = selected_due.reason
                expression_retry_target = next(
                    (
                        item.due_at
                        for item in wake_dues
                        if item.kind == "expression.technical_retry"
                    ),
                    None,
                )
                proactive_retry_target = next(
                    (
                        item.due_at
                        for item in wake_dues
                        if item.kind == "proactive.technical_retry"
                    ),
                    None,
                )
                life_due_reached = any(
                    item.kind in life_wake_kinds
                    and item.due_at <= tick_target
                    and (
                        item.wake_policy == "wall_catchup"
                        or item.due_at > logical_from
                    )
                    for item in wake_dues
                )
                initiative_due_target = next(
                    (
                        item.due_at
                        for item in wake_dues
                        if item.kind == "social.initiative.cadence"
                    ),
                    None,
                )
                tick_id = "tick:qq-c2c-v2:" + tick_target.isoformat()
                outcome = await self._host.tick(
                    PlatformClockTick(
                        tick_id=tick_id,
                        logical_time_from=logical_from,
                        logical_time_to=tick_target,
                        observed_at=tick_boundary,
                        trace_id=f"trace:qq-c2c-v2:{tick_id}",
                        causation_id=f"scheduler:qq-c2c-v2:{tick_id}",
                        correlation_id=f"clock:qq-c2c-v2:{self._recipient_id}",
                        reason=tick_reason,
                        run_life_ecology=False,
                    )
                )
                if outcome.status not in {"observed_only", "deferred"}:
                    raise RuntimeError("QQ C2C scheduler clock was not accepted")
                remember_priority_actions(outcome)
                logical_from = tick_target
                if life_due_reached:
                    heartbeat_life_wake = (
                        tick_id,
                        f"trace:qq-c2c-v2:{tick_id}",
                        f"clock:qq-c2c-v2:{self._recipient_id}",
                    )
                if tick_target in {
                    expression_retry_target,
                    proactive_retry_target,
                    initiative_due_target,
                }:
                    reached_technical_retry = True
                    break
                if life_due_reached:
                    break
        async with self._scheduled_work_lock:
            held_retry_reserve = int(
                post_tick_retry_reserve
                and retry_due_before_tick is not None
                and retry_due_before_tick <= tick_boundary
                and not reached_technical_retry
            )
            post_tick_background: list[str] = []
            post_tick_background_budget = max(0, background_remaining - held_retry_reserve)
            initiative_due_at = (
                await initiative_due_reader() if callable(initiative_due_reader) else None
            )
            initiative_overdue = (
                isinstance(logical_from, datetime)
                and isinstance(initiative_due_at, datetime)
                and initiative_due_at <= logical_from
            )
            if post_tick_background_budget > 0 and (
                not priority_action_ids or initiative_overdue
            ):
                overdue_drain_units = 0
                for _ in range(post_tick_background_budget):
                    if self._visible_turn_in_flight():
                        break
                    result, failure_status = await self._drain_direct_background_once()
                    overdue_drain_units += 1
                    if failure_status is not None:
                        post_tick_background.append(failure_status)
                        background_remaining -= 1
                        continue
                    await asyncio.sleep(0)
                    work_status = getattr(result, "work_status", None)
                    if result is None or (
                        getattr(result, "status", None) == "idle" and work_status is None
                    ):
                        if initiative_overdue:
                            _LOG.info(
                                "initiative overdue drain idle: due_at=%s logical_from=%s "
                                "priority_actions=%s units=%s",
                                initiative_due_at.isoformat()
                                if isinstance(initiative_due_at, datetime)
                                else None,
                                logical_from.isoformat()
                                if isinstance(logical_from, datetime)
                                else None,
                                len(priority_action_ids),
                                overdue_drain_units,
                            )
                        break
                    post_tick_background.append(str(work_status or "processed"))
                    background_remaining -= 1
                    if remember_priority_actions(result):
                        break
            post_tick_actions: list[str] = []
            for priority_action_id in priority_action_ids[:max_action_units]:
                await self._pace_followup_beat(target_action_id=priority_action_id)
                await self._hold_before_send_while_peer_typing()
                targeted = await asyncio.shield(self._start_owned_action_drain(priority_action_id))
                if targeted is not None:
                    post_tick_actions.append(str(getattr(targeted, "status", "processed")))
            if heartbeat_life_wake is not None and not self._visible_turn_in_flight():
                await self._advance_life_ecology_for_committed_tick(
                    tick_id=heartbeat_life_wake[0],
                    trace_id=heartbeat_life_wake[1],
                    correlation_id=heartbeat_life_wake[2],
                )
            drained = await self._host.drain_scheduled_work(
                max_action_units=max(0, max_action_units - len(post_tick_actions)),
                max_background_units=max(0, background_remaining - held_retry_reserve),
                media_preview_trace_id="trace:qq-c2c-v2:media-preview",
                media_preview_correlation_id=(
                    f"correlation:qq-c2c-v2:media-preview:{self._recipient_id}"
                ),
                should_preempt=self._visible_turn_in_flight,
                action_pump_once=self._drain_scheduled_action_once,
            )
        return QQC2CDrainResult(
            action_statuses=(*post_tick_actions, *drained.action_statuses),
            background_statuses=(
                *pre_background,
                *post_tick_background,
                *drained.background_statuses,
            ),
        )
    async def world_health_diagnostics(self) -> dict[str, object]:
        return await self._host.world_health_diagnostics()
    def dashboard_character_interior_health(self) -> dict[str, object]:
        value = self._host.dashboard_character_interior_health()
        observer = getattr(self._semantic_chat, "text_shadow_observer", None)
        if observer is not None:
            value = {**value, "ordinary_text_review": observer.health_snapshot()}
        return value
    def dashboard_expression_episode_health(self) -> dict[str, object]:
        return self._host.dashboard_expression_episode_health()
    def dashboard_semantic_recall_health(self) -> dict[str, object]:
        return self._host.dashboard_semantic_recall_health()
    async def dashboard_home_snapshot(
        self,
        runtime_observation: DashboardRuntimeObservation | None = None,
        *, week=None, page=None,
    ) -> DashboardHomeSnapshot:
        return await self._host.dashboard_home_snapshot(runtime_observation, **({"week": week} if week is not None else {}), **({"page": page} if page is not None else {}))
    def dashboard_room(self) -> DashboardRoomProjectionDTO:
        if self._dashboard_request_issuer is None:
            raise RuntimeError("dashboard capture is not configured for this platform host")
        return self._host.capture_dashboard_room(self._dashboard_request_issuer.issue())
    def dashboard_public(self) -> DashboardPublicProjectionDTO:
        if self._dashboard_public_request_issuer is None:
            raise RuntimeError("dashboard public capture is not configured for this platform host")
        return self._host.capture_dashboard_public(self._dashboard_public_request_issuer.issue())
    def external_world_perception_health(self) -> dict[str, object]:
        hub = self._external_world_perception_hub
        if hub is None:
            payload: dict[str, object] = {
                "enabled": False,
                "state": "disabled",
                "reason": self._external_world_perception_disabled_reason,
            }
            if self._external_world_perception_registry_health is not None:
                payload["registry"] = self._external_world_perception_registry_health
            return payload
        try:
            snapshot = hub.health_snapshot()
        except Exception:
            _LOG.exception("external world perception health read failed")
            payload = {
                "enabled": True,
                "state": "degraded",
                "warning_reasons": ["health_read_failed"],
            }
            if self._external_world_perception_registry_health is not None:
                payload["registry"] = self._external_world_perception_registry_health
            return payload
        if hasattr(snapshot, "model_dump"):
            payload = snapshot.model_dump(mode="json")
        elif isinstance(snapshot, dict):
            payload = dict(snapshot)
        else:
            raise TypeError("external world perception health is not serializable")
        result = {"enabled": True, **payload}
        if self._external_world_perception_registry_health is not None:
            result["registry"] = self._external_world_perception_registry_health
        return result
    def local_provider_capacity_health(self) -> dict[str, object]:
        capacity = (
            self._semantic_chat.local_provider_capacity if self._semantic_chat is not None else None
        )
        if capacity is None:
            return {"enabled": False, "status": "disabled"}
        return {"enabled": True, **capacity.health_snapshot()}
    def usage_budget_health(self) -> dict[str, object]:
        if self._usage_store is None:
            return {"status": "disabled"}
        return self._usage_store.budget_state(
            monthly_budget_cny=self._monthly_budget_cny,
            daily_budget_cny=self._daily_budget_cny,
            soft_daily_budget_cny=self._soft_daily_budget_cny,
        )
    def text_endpoint_health(self) -> dict[str, object]:
        if self._endpoint_controller is None:
            return {"enabled": False, "status": "disabled"}
        return self._endpoint_controller.health_snapshot()
    def proactive_source_authority_health(self) -> dict[str, object]:
        if self._semantic_chat is None:
            return {
                "status": "unavailable",
                "warning": True,
                "warning_reasons": ["proactive_source_authority.composition_unavailable"],
                "independent_reviewer": False,
                "fact_effects_available": False,
                "subjective_expression_available": False,
                "candidate_inventory_model": None,
                "requested_candidate_inventory_model": None,
                "inventory_capability_evidence": None,
                "inventory_runtime": {
                    "status": "unavailable",
                    "successful_calls": 0,
                    "failed_calls": 0,
                    "last_checked_at": None,
                    "last_failure_code": None,
                },
                "inventory_call_timeout_seconds": None,
                "visible_review_strategy": "unavailable",
                "candidate_review_capabilities": {
                    lane: {
                        "inventory_v5": False,
                        "coverage_v5": False,
                        "roles_independent": False,
                    }
                    for lane in ("ordinary", "recovery", "reselection")
                },
                "inventory_transport": {
                    "route_count": 0,
                    "routes": (),
                    "single_transport": False,
                    "provider_count": 0,
                    "single_provider": False,
                    "capability_evidence": [],
                    "attempt_timeout_seconds": None,
                    "secondary_reserved_seconds": None,
                },
            }
        return self._semantic_chat.proactive_source_authority_health()
    def life_source_authority_health(self) -> dict[str, object]:
        if self._semantic_chat is None:
            return unavailable_life_source_authority_health()
        return self._semantic_chat.life_source_authority_health()
    def export_replay_evidence(self) -> ReplayEvidence:
        return self._host.export_replay_evidence()
    def media_preview_operator(self):
        return self._host.media_preview_operator()
    async def maintain_wal_once(self):
        self._require_open()
        task = self._start_owned_scheduler_lane_task(
            self._host.maintain_wal_once(),
            name="qq-c2c-owned-scheduler-lane:wal-maintenance",
        )
        return await asyncio.shield(task)
    async def prune_terminal_turns_once(
        self,
        *,
        retention_days: int = 3,
        expired_claim_retention_days: int = 7,
        limit: int = 256,
        min_interval_seconds: float = 3600.0,
        force: bool = False,
    ) -> int:
        self._require_open()
        interior = getattr(self._semantic_chat, "character_interior", None)
        prune_fn = getattr(interior, "prune_terminal_turns", None)
        if not callable(prune_fn):
            return 0
        now_mono = time.monotonic()
        if (
            not force
            and self._last_turn_store_prune_monotonic is not None
            and (now_mono - self._last_turn_store_prune_monotonic) < min_interval_seconds
        ):
            return 0
        now_utc = self._ingress_now()
        cutoff = now_utc - timedelta(days=max(1, int(retention_days)))
        expired_claim_cutoff = now_utc - timedelta(days=max(1, int(expired_claim_retention_days)))
        world_id = qq_c2c_world_id(self._canonical_user_id)
        prune_claims_fn = getattr(interior, "prune_expired_claims", None)
        async def _run_prune() -> int:
            pruned_terminal = int(
                await asyncio.to_thread(
                    prune_fn,
                    world_id=world_id,
                    before=cutoff,
                    limit=limit,
                )
            )
            pruned_claims = 0
            if callable(prune_claims_fn):
                pruned_claims = int(
                    await asyncio.to_thread(
                        prune_claims_fn,
                        world_id=world_id,
                        before=expired_claim_cutoff,
                        limit=limit,
                    )
                )
            return pruned_terminal + pruned_claims
        task = self._start_owned_scheduler_lane_task(
            _run_prune(),
            name="qq-c2c-owned-scheduler-lane:turn-store-prune",
        )
        pruned = await asyncio.shield(task)
        self._last_turn_store_prune_monotonic = now_mono
        return pruned
    async def maintain_storage_once(
        self,
        *,
        keep_replay_checkpoints: int = 2,
        keep_outlook_operations: int = 64,
        outlook_attempt_limit: int = 512,
        min_interval_seconds: float = 21600.0,
        force: bool = False,
    ) -> dict[str, int]:
        self._require_open()
        now_mono = time.monotonic()
        if (
            not force
            and self._last_storage_maintenance_monotonic is not None
            and (now_mono - self._last_storage_maintenance_monotonic) < min_interval_seconds
        ):
            return {
                "pruned_replay_checkpoints": 0,
                "pruned_outlook_attempts": 0,
            }
        maintain_fn = getattr(self._host, "maintain_storage_once", None)
        if not callable(maintain_fn):
            return {
                "pruned_replay_checkpoints": 0,
                "pruned_outlook_attempts": 0,
            }
        task = self._start_owned_scheduler_lane_task(
            maintain_fn(
                keep_replay_checkpoints=keep_replay_checkpoints,
                keep_outlook_operations=keep_outlook_operations,
                outlook_attempt_limit=outlook_attempt_limit,
            ),
            name="qq-c2c-owned-scheduler-lane:storage-maintenance",
        )
        result = await asyncio.shield(task)
        self._last_storage_maintenance_monotonic = now_mono
        return dict(result)
    async def aclose(self) -> None:
        close_task = self._close_task
        if close_task is None:
            self._closed = True
            close_task = asyncio.create_task(
                self._aclose_owned(),
                name="qq-c2c-host-close",
            )
            self._close_task = close_task
        await asyncio.shield(close_task)
    async def _aclose_owned(self) -> None:
        if self._action_due_wake is not None:
            await self._action_due_wake.aclose()
        endpoint_task = self._endpoint_task
        if endpoint_task is not None and not endpoint_task.done():
            endpoint_task.cancel()
            await asyncio.gather(endpoint_task, return_exceptions=True)
        if self._endpoint_controller is not None:
            await self._endpoint_controller.aclose()
        await self._join_owned_scheduler_lane_tasks()
        fragment_tasks = tuple(self._ingress_fragment_tasks.values())
        if fragment_tasks:
            _done, pending_fragments = await asyncio.wait(
                fragment_tasks,
                timeout=self._owned_action_close_grace_seconds,
            )
            if pending_fragments:
                _LOG.warning(
                    "world v2 close grace elapsed; cancelling %d owned "
                    "ingress fragment task(s) for durable recovery",
                    len(pending_fragments),
                )
                for task in pending_fragments:
                    task.cancel()
                _cancelled, still_pending_fragments = await asyncio.wait(
                    pending_fragments,
                    timeout=_OWNED_ACTION_DRAIN_CANCEL_GRACE_SECONDS,
                )
                if still_pending_fragments:
                    _LOG.error(
                        "world v2 owned ingress fragment tasks ignored cancellation "
                        "during close count=%d",
                        len(still_pending_fragments),
                    )
        ingress = tuple(self._ingress_batch_tasks.values())
        if ingress:
            _done, pending_ingress = await asyncio.wait(
                ingress,
                timeout=self._owned_action_close_grace_seconds,
            )
            if pending_ingress:
                _LOG.warning(
                    "world v2 close grace elapsed; cancelling %d owned "
                    "ingress batch(es) for durable recovery",
                    len(pending_ingress),
                )
                for task in pending_ingress:
                    task.cancel()
                _cancelled, still_pending_ingress = await asyncio.wait(
                    pending_ingress,
                    timeout=_OWNED_ACTION_DRAIN_CANCEL_GRACE_SECONDS,
                )
                if still_pending_ingress:
                    _LOG.error(
                        "world v2 owned ingress batches ignored cancellation during close count=%d",
                        len(still_pending_ingress),
                    )
        owned = tuple(self._owned_action_drains)
        if owned:
            _done, pending = await asyncio.wait(
                owned,
                timeout=self._owned_action_close_grace_seconds,
            )
            if pending:
                _LOG.warning(
                    "world v2 close grace elapsed; cancelling %d owned "
                    "Action drain(s) for durable recovery",
                    len(pending),
                )
                for task in pending:
                    task.cancel()
                _cancelled, still_pending = await asyncio.wait(
                    pending,
                    timeout=_OWNED_ACTION_DRAIN_CANCEL_GRACE_SECONDS,
                )
                if still_pending:
                    _LOG.error(
                        "world v2 owned Action drains ignored cancellation during close count=%d",
                        len(still_pending),
                    )
        if self._external_world_perception_hub is not None:
            await self._external_world_perception_hub.aclose()
        close_world = getattr(self._host, "aclose", None)
        if callable(close_world):
            await close_world()
        else:
            self._host.close()
        if self._ingress_store is not None:
            self._ingress_store.close()
        if self._system_notice_dispatcher is not None:
            self._system_notice_dispatcher.close()
        if self._semantic_chat is not None:
            world_quiescence = getattr(
                self._host,
                "wait_for_shutdown_quiescence",
                None,
            )
            if getattr(self._host, "shutdown_pending_task_count", 0) > 0 and callable(
                world_quiescence
            ):
                deferred = asyncio.create_task(
                    self._close_semantic_after_world_quiescence(world_quiescence),
                    name="qq-c2c-deferred-semantic-close",
                )
                self._deferred_semantic_close_task = deferred
                deferred.add_done_callback(self._observe_deferred_semantic_close)
            else:
                await self._semantic_chat.aclose()
    async def _close_semantic_after_world_quiescence(
        self,
        wait_for_world: Callable[[], Awaitable[None]],
    ) -> None:
        await wait_for_world()
        assert self._semantic_chat is not None
        await self._semantic_chat.aclose()
    @staticmethod
    def _observe_deferred_semantic_close(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()
    @property
    def shutdown_pending_task_count(self) -> int:
        deferred = self._deferred_semantic_close_task
        if deferred is not None and not deferred.done():
            return 1
        return int(
            getattr(self._host, "shutdown_pending_task_count", 0) > 0
            or bool(self._ingress_fragment_tasks)
            or bool(self._ingress_batch_tasks)
            or (
                self._semantic_chat is not None
                and getattr(
                    self._semantic_chat,
                    "shutdown_pending_task_count",
                    0,
                )
                > 0
            )
        )
    async def wait_for_shutdown_quiescence(self) -> None:
        deferred = self._deferred_semantic_close_task
        if deferred is not None:
            await asyncio.shield(deferred)
        else:
            world_quiescence = getattr(
                self._host,
                "wait_for_shutdown_quiescence",
                None,
            )
            if getattr(self._host, "shutdown_pending_task_count", 0) > 0 and callable(
                world_quiescence
            ):
                await world_quiescence()
        semantic = self._semantic_chat
        semantic_quiescence = getattr(
            semantic,
            "wait_for_shutdown_quiescence",
            None,
        )
        if (
            semantic is not None
            and getattr(semantic, "shutdown_pending_task_count", 0) > 0
            and callable(semantic_quiescence)
        ):
            await semantic_quiescence()
def _background_budget_paused(store: WorldV2UsageStore) -> Callable[[], bool]:
    def paused() -> bool:
        budget = getattr(store, "background_daily_budget_cny", None)
        if budget is None:
            return False
        probe = getattr(store, "background_daily_committed_cny", None)
        if not callable(probe):
            return False
        try:
            return float(probe()) >= float(budget)
        except Exception:
            return False
    return paused
def build_qq_c2c_host(
    *,
    settings: Settings,
    recipient_id: str,
    bootstrap_at: datetime | None = None,
    model: ChatCompletionModel | None = None,
    thinking_model: ChatCompletionModel | None = None,
    world_support_model: ChatCompletionModel | None = None,
    world_author_transport: Literal["auto", "json_object"] = "auto",
    world_author_cache_stable_prefix: bool = True,
    recall_parent_context: bool | None = None,
    recall_story_context: bool | None = None,
    recall_situational_resonance: bool | None = None,
    source_closure_model: ChatCompletionModel | None = None,
    visible_source_review_required: bool = False,
    visible_source_review_model: ChatCompletionModel | None = None,
    visible_author_tool_version: str = "1",
    visible_author_schema_references: bool = False,
    visible_author_evidence_first_schema: bool = False,
    visible_source_review_version: str = "1",
    life_source_closure_model: ChatCompletionModel | None = None,
    life_source_reviewer: LifeSourceReviewer | None = None,
    reviewed_prehistory: ReviewedPrehistoryArchive | CompiledPrehistoryArchive | None = None,
    candidate_external_proposition_inventory_model: ChatCompletionModel | None = None,
    delivery: QQC2CDelivery | None = None,
    media_transport: MediaProviderTransport | None = None,
    media_preview: MediaPreviewDeployment | None = None,
    perception_input_source: PerceptionInputSource | None = None,
    perception_transport: PerceptionTransport | None = None,
    perception_budget_limit: int = 0,
    ingress_now: Callable[[], datetime] | None = None,
    ingress_sleep: Callable[[float], Awaitable[None]] | None = None,
    observation_clock_ns: Callable[[], int] = time.perf_counter_ns,
    action_due_now: Callable[[], datetime] | None = None,
    action_due_sleep: Callable[[float], Awaitable[None]] | None = None,
    semantic_recall_embedding: RecallEmbedding | None = None,
    use_configured_recall_embedding: bool = True,
    interactive_turn_budget_policy: InteractiveTurnBudgetPolicy | None = None,
    external_world_perception_hub: WorldPerceptionHub | None = None,
    external_perception_channel_port: LiveAttentionChannelPort | None = None,
    external_perception_authorized_search_profile: SourceProfile | None = None,
    scheduler_interval_seconds: float | None = None,
    test_only_provider_capture_authority_id: str | None = None,
) -> QQC2CHost:
    if not recipient_id:
        raise ValueError("QQ C2C v2 requires one configured private recipient")
    from .prehistory_deployment import configured_prehistory
    reviewed_prehistory = configured_prehistory(
        path=settings.world_v2_prehistory_package_path, supplied=reviewed_prehistory,
        world_id=qq_c2c_world_id(settings.primary_user_id), actor_ref="agent:companion",
    )
    configured_review_version = configured_visible_review_version(settings)
    configured_whole_review = configured_review_version is not None
    if configured_whole_review:
        if visible_author_tool_version not in {"1", "3", "slim", "slim2", "slim3", "slim4"} or visible_source_review_version not in {"1", configured_review_version}:
            raise ValueError("explicit wire versions conflict with configured visible expression profile")
        visible_source_review_required = True
        if visible_author_tool_version == "1":
            visible_author_tool_version = (
                ("slim" if settings.world_v2_native_slim_core else "slim4")
                if settings.world_v2_visible_expression_profile == "grounded_review_v25"
                else "3"
            )
        visible_source_review_version = configured_review_version
    auto_whole_reviewer = (
        configured_whole_review and model is None
        and visible_source_review_model is None and source_closure_model is None
    )
    configured_expression_episode_mode = settings.world_v2_expression_episode_mode
    if configured_expression_episode_mode not in {"off", "shadow", "stream"}:
        raise ValueError("production QQ expression episode mode must be off, shadow, or stream")
    expression_episode_mode: Literal["off", "shadow", "stream"] = (
        configured_expression_episode_mode
    )
    if type(visible_source_review_required) is not bool:
        raise TypeError("visible source review deployment flag must be a bool")
    if type(visible_source_review_version) is not str or visible_source_review_version not in SUPPORTED_REVIEW_VERSIONS:
        raise ValueError("unsupported visible source review version")
    from .visible_independent_review_configuration import validate_independent_reviewer_configuration
    if not auto_whole_reviewer:
        validate_independent_reviewer_configuration(visible_source_review_model, visible_source_review_version)
    if visible_source_review_version != "1" and not visible_source_review_required:
        raise ValueError("versioned source reviewer requires explicit visible source review")
    if type(visible_author_evidence_first_schema) is not bool:
        raise TypeError("evidence first schema flag must be a boolean")
    if visible_author_evidence_first_schema and visible_author_tool_version != "3":
        raise ValueError("evidence first schema requires strict atomic v3")
    if type(visible_author_schema_references) is not bool:
        raise TypeError("schema references flag must be a boolean")
    if visible_author_schema_references and visible_author_tool_version != "3":
        raise ValueError("schema references require strict atomic v3")
    if visible_author_tool_version not in {"1", "2", "3", "slim", "slim2", "slim3", "slim4"}:
        raise ValueError("unsupported visible author tool version")
    if visible_author_tool_version != "1" and not visible_source_review_required:
        raise ValueError("versioned whole author requires explicit visible source review")
    if visible_source_review_required:
        if expression_episode_mode != "off":
            raise ValueError("required whole visible review requires explicit atomic expression mode")
        if not auto_whole_reviewer and not callable(getattr(visible_source_review_model, "complete_json_with_usage", None)):
            raise ValueError("required visible review requires the injected metered provider")
        if source_closure_model is not None and source_closure_model is not visible_source_review_model:
            raise ValueError("required visible review cannot install a second source reviewer")
    elif visible_source_review_model is not None:
        raise ValueError("visible review provider supplied without required deployment")
    if settings.world_v2_life_candidate_review_enabled and life_source_reviewer is None and model is not None:
        raise ValueError("caller-supplied character requires an explicit Life candidate reviewer")
    expression_capabilities = qq_expression_capabilities(
        settings.qq_adapter,
        recorded_cadence_mode=getattr(settings, "world_v2_recorded_cadence_mode", "off"),
        media_request_available=media_preview is not None,
        include_sticker_vault=True,
    )
    interactive_turn_budget_policy = interactive_turn_budget_policy or InteractiveTurnBudgetPolicy(
        total_seconds=float(
            getattr(settings, "world_v2_interactive_turn_budget_seconds", 12.0)
        ),
        hedge_after_seconds=float(
            getattr(settings, "world_v2_interactive_hedge_after_seconds", 6.5)
        ),
    )
    usage_store = usage_store_for_settings(settings)
    world_id = qq_c2c_world_id(settings.primary_user_id)
    character_turn_store = open_sqlite_character_interior_turn_store(
        path=settings.database_path,
        world_id=world_id,
    )
    try:
        semantic_chat = build_semantic_chat_composition(
            settings=settings,
            flash_model=model,
            thinking_model=thinking_model,
            world_support_model=world_support_model,
            source_closure_model=(visible_source_review_model if visible_source_review_required else source_closure_model),
            visible_source_review_required=visible_source_review_required,
            visible_author_tool_version=visible_author_tool_version,
            visible_author_schema_references=visible_author_schema_references,
            visible_author_evidence_first_schema=visible_author_evidence_first_schema,
            visible_source_review_version=visible_source_review_version,
            life_source_closure_model=life_source_closure_model,
            life_source_reviewer=life_source_reviewer,
            life_review_world_id=world_id,
            model_id_prefix="qq-c2c-v2",
            expression_capabilities=expression_capabilities,
            usage_observer=usage_store.record,
            character_interior_turn_store=character_turn_store,
            character_interior_turn_owner_id=f"qq-c2c:{recipient_id}",
            test_only_provider_capture_authority_id=(
                test_only_provider_capture_authority_id
            ),
        )
    except BaseException:
        character_turn_store.close()
        raise
    background_model = semantic_chat.world_support_model
    life_world_author = RoleBoundLifeDevelopmentModelAdapter(
        model=background_model,
        role="world_author",
    )
    life_world_author_source_rewriter = RoleBoundLifeDevelopmentModelAdapter(
        model=background_model,
        role="world_author",
    )
    life_source_closure_reviewer = (
        RoleBoundLifeDevelopmentModelAdapter(
            model=semantic_chat.life_source_closure_model,
            role="world_author_source_reviewer",
        )
        if semantic_chat.life_source_closure_model is not None
        else None
    )
    delivery = delivery or QQDelivery(settings)
    scheduler_now = action_due_now or _utc_now
    transport = QQC2CPlatformTransport(
        delivery=delivery,
        recipients_by_target={qq_c2c_target(recipient_id): recipient_id},
        now=scheduler_now,
    )
    resolved_recall_embedding = semantic_recall_embedding
    if resolved_recall_embedding is None and use_configured_recall_embedding:
        resolved_recall_embedding = configured_recall_embedding(settings)
    dashboard_plan = plan_dashboard_projection_lane(
        world_id=world_id,
        lane="qq-c2c-v2",
    )
    application = build_sqlite_world_v2_turn_application(
        path=Path(settings.database_path),
        config=WorldV2TurnApplicationConfig(
            world_outlook_enabled=settings.world_v2_life_outlook_enabled,
            world_id=world_id,
            companion_actor_ref="agent:companion",
            reply_target=qq_c2c_target(recipient_id),
            action_pump_owner="pump:qq-c2c-v2",
            counterpart_actor_ref=f"user:{settings.primary_user_id}",
            reviewed_prehistory=reviewed_prehistory,
            local_timezone=settings.local_timezone,
            trace_environment="real_transport",
            expression_action_kinds=expression_capabilities.action_kinds,
            expression_capabilities=expression_capabilities,
            memory_consolidation_enabled=True,
            life_ecology=LifeEcologyComposition.production_v1(),
            media_selection_acceptance=(
                media_preview.acceptance if media_preview is not None else None
            ),
            media_continuation=(media_preview.continuation if media_preview is not None else None),
            media_auto_delivery=(
                media_preview.auto_delivery if media_preview is not None else None
            ),
            adult_media_enabled=settings.world_v2_adult_media_enabled,
            perception_budget_limit=perception_budget_limit,
            perception_before_expression=(
                model is None
                and perception_input_source is not None
                and perception_transport is not None
            ),
            interactive_turn_budget_policy=interactive_turn_budget_policy,
            background_budget_paused=_background_budget_paused(usage_store),
            expression_episode_mode=expression_episode_mode,
            speculative_hedge_enabled=bool(
                getattr(settings, "world_v2_interactive_hedge_enabled", False)
            ),
            visible_source_review_required=visible_source_review_required,
            world_author_transport=world_author_transport,
            world_author_cache_stable_prefix=world_author_cache_stable_prefix,
            recall_story_context=(settings.world_v2_recall_story_context if recall_story_context is None else recall_story_context),
            prehistory_initialization_mode=settings.world_v2_prehistory_initialization_mode,
            recall_parent_context=(settings.world_v2_recall_parent_context
                                   if recall_parent_context is None else recall_parent_context),
            recall_situational_resonance=(
                settings.world_v2_recall_situational_resonance
                if recall_situational_resonance is None
                else recall_situational_resonance
            ),
            recorded_cadence_mode=getattr(settings, "world_v2_recorded_cadence_mode", "off"),
            private_impression_daily_model_call_limit=(
                settings.world_v2_private_impression_daily_model_call_limit
            ),
            private_impression_min_interval_seconds=(
                settings.world_v2_private_impression_min_interval_seconds
            ),
            private_impression_idle_after_user_seconds=(
                settings.world_v2_private_impression_idle_after_user_seconds
            ),
            social_initiative_policy=(
                SocialInitiativePolicy(hot_chat_continuation_seconds=(120, 240))
                if model is None
                else SocialInitiativePolicy()
            ),
        ),
        identities=QQC2CIdentityResolver(
            recipient_id=recipient_id, canonical_user_id=settings.primary_user_id
        ),
        router=semantic_chat.router,
        character_interior=semantic_chat.character_interior,
        world_author_background_constraints=semantic_chat.identity_frame.stable_identity_facts,
        world_author_identity_frame=semantic_chat.identity_frame,
        transport=transport,
        media_transport=media_transport,
        media_planner=(media_preview.planner if media_preview is not None else None),
        perception_input_source=perception_input_source,
        perception_transport=perception_transport,
        fact_model=background_model,
        proactive_source_closure_model=semantic_chat.proactive_source_closure_model,
        proactive_candidate_external_proposition_inventory_model=None,
        npc_actor_model=background_model,
        life_world_author_model=life_world_author,
        life_world_author_source_rewriter=life_world_author_source_rewriter,
        life_source_closure_reviewer=life_source_closure_reviewer,
        semantic_recall_embedding=resolved_recall_embedding,
        warm_semantic_recall=True,
        now=bootstrap_at or datetime.now(UTC),
        projection_authority=dashboard_plan.authority,
    )
    def _ledger_owned_recent_message_ids() -> set[str]:
        from .character_interior.contracts import compile_chat_disclosure_ledger
        try:
            proj = application.ledger.project()
            compiled = compile_chat_disclosure_ledger(proj)
            return {
                str(item["message_id"])
                for item in compiled.recallable_own_messages
                if isinstance(item, Mapping) and item.get("message_id")
            }
        except Exception:
            return set()
    transport.bind_owned_recent_message_ids(_ledger_owned_recent_message_ids)
    external_world_perception_disabled_reason = "not_configured"
    external_world_perception_registry_health: dict[str, object] | None = None
    if external_world_perception_hub is None:
        perception_deployment = build_external_world_perception_deployment(
            settings=settings,
            world_id=qq_c2c_world_id(settings.primary_user_id),
            actor_ref="agent:companion",
            character_interior=semantic_chat.character_interior,
            life=application,
            channel_port=external_perception_channel_port,
            authorized_search_profile=external_perception_authorized_search_profile,
            scheduler_interval_seconds=scheduler_interval_seconds,
        )
        external_world_perception_hub = perception_deployment.hub
        external_world_perception_disabled_reason = perception_deployment.reason
        external_world_perception_registry_health = perception_deployment.registry_health
    system_notice_dispatcher = SQLiteSystemNoticeDispatcher(
        path=str(settings.database_path),
        world_id=world_id,
        delivery=delivery,
        now=scheduler_now,
    )
    dashboard = bind_dashboard_projection_lane(
        plan=dashboard_plan,
        source=application,
    )
    return QQC2CHost(
        host=WorldV2PlatformHost(
            application=application,
            dashboard_capture=dashboard.capture,
            dashboard_public_capture=dashboard.public_capture,
        ),
        recipient_id=recipient_id,
        canonical_user_id=settings.primary_user_id,
        semantic_chat=semantic_chat,
        usage_store=usage_store,
        monthly_budget_cny=(
            None if _budget_disabled(settings) else settings.monthly_budget_cny
        ),
        daily_budget_cny=(None if _budget_disabled(settings) else settings.daily_budget_cny),
        soft_daily_budget_cny=(
            None if _budget_disabled(settings) else settings.soft_daily_budget_cny
        ),
        ingress_store=SQLiteQQIngressStore(
            Path(settings.database_path),
            catalog=QQIngressPolicyCatalog(default_window_ms=settings.qq_c2c_transport_coalesce_ms),
        ),
        ingress_now=ingress_now,
        ingress_sleep=ingress_sleep if ingress_sleep is not None else asyncio.sleep,
        observation_clock_ns=observation_clock_ns,
        action_due_now=scheduler_now,
        action_due_sleep=action_due_sleep,
        interactive_turn_budget_policy=interactive_turn_budget_policy,
        external_world_perception_hub=external_world_perception_hub,
        external_world_perception_disabled_reason=(external_world_perception_disabled_reason),
        external_world_perception_registry_health=(external_world_perception_registry_health),
        endpoint_controller=semantic_chat.text_endpoint_controller,
        endpoint_inline_wait_seconds=(
            settings.world_v2_text_endpoint_timeout_seconds
            if semantic_chat.text_endpoint_controller is not None and model is None
            else None
        ),
        attention_presence_pacing_enabled=(model is None and ingress_sleep is None),
        recorded_cadence_mode=getattr(settings, "world_v2_recorded_cadence_mode", "off"),
        idle_heartbeat_seconds=settings.qq_c2c_idle_heartbeat_seconds,
        barge_in_enabled=settings.qq_c2c_barge_in_enabled,
        barge_in_probe_seconds=settings.qq_c2c_barge_in_probe_ms / 1_000,
        system_notice_dispatcher=system_notice_dispatcher,
        dashboard_request_issuer=dashboard.room_issuer,
        dashboard_public_request_issuer=dashboard.public_issuer,
        followup_composition_pacing=(
            getattr(settings, "qq_c2c_followup_composition_pacing_enabled", False)
            and model is None
            and ingress_sleep is None
        ),
        typing_hard_hold_enabled=getattr(settings, "qq_c2c_typing_hard_hold_enabled", True),
    )
__all__ = [
    "QQC2CDrainResult",
    "QQC2CDelivery",
    "QQC2CHost",
    "QQC2CIdentityResolver",
    "QQC2CIngressResult",
    "QQC2CPlatformTransport",
    "build_qq_c2c_host",
    "qq_c2c_target",
    "qq_c2c_world_id",
]
