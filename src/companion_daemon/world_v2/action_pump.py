from __future__ import annotations
from collections.abc import Awaitable, Callable
from datetime import timedelta
import hashlib
import inspect
import json
import logging
from typing import Literal, Protocol
from .errors import ConcurrencyConflict, QQIngressAwaitingObservation
from .event_identity import domain_idempotency_key
from .expression_reconsideration import expression_beat_is_gated
from .later_expression_freshness import later_dispatch_allowed
from .ledger import LedgerPort
from .schema_core import FrozenModel
from .schemas import (
    Action,
    ClaimLease,
    DispatchPending,
    ExternalObservation,
    ProviderReceipt,
    WorldEvent,
)
_LOG = logging.getLogger(__name__)
def _digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()
class ActionExecutor(Protocol):
    async def dispatch(self, action: Action) -> ProviderReceipt | DispatchPending | None: ...
    async def lookup_result(self, action: Action) -> ProviderReceipt | DispatchPending | None: ...
class ProviderAcceptedReconciliationGate(Protocol):
    async def try_acquire_reconciliation(self) -> bool: ...
    async def release_reconciliation(self) -> None: ...
PreDispatchFailureCode = Literal[
    "local_preflight_action_unsupported",
    "local_preflight_authorization_rejected",
    "local_preflight_payload_unavailable",
    "local_preflight_payload_binding_mismatch",
    "local_preflight_payload_content_type_rejected",
    "local_preflight_payload_hash_mismatch",
    "local_preflight_payload_semantics_rejected",
]
_PRE_DISPATCH_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "local_preflight_action_unsupported",
        "local_preflight_authorization_rejected",
        "local_preflight_payload_unavailable",
        "local_preflight_payload_binding_mismatch",
        "local_preflight_payload_content_type_rejected",
        "local_preflight_payload_hash_mismatch",
        "local_preflight_payload_semantics_rejected",
    }
)
class TerminalPreDispatchFailure(ValueError):
    def __init__(
        self,
        *,
        provider: str,
        error_class: PreDispatchFailureCode,
        message: str,
    ) -> None:
        if not provider:
            raise ValueError("pre-dispatch failure provider is required")
        if error_class not in _PRE_DISPATCH_FAILURE_CODES:
            raise ValueError("pre-dispatch failure code is not registered")
        super().__init__(message)
        self.provider = provider
        self.error_class = error_class
class ActionPumpResult(FrozenModel):
    action_id: str | None = None
    action_kind: str | None = None
    status: Literal[
        "idle",
        "not_due",
        "owned_elsewhere",
        "dispatched",
        "pending",
        "settled",
        "marked_unknown",
        "expired",
        "deferred_visible_turn",
        "deferred_ingress",
    ]
    provider_status: Literal[
        "provider_accepted", "delivered", "failed", "unknown"
    ] | None = None
class ActionPump:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        executor: ActionExecutor,
        settle: Callable[[ExternalObservation], Awaitable[object]],
        owner_id: str,
        lease_seconds: int = 120,
        source: str = "world-v2:action-pump",
        excluded_action_kinds: frozenset[str] = frozenset(),
    ) -> None:
        if not owner_id or lease_seconds <= 0:
            raise ValueError("action pump needs owner and positive lease")
        self._ledger = ledger
        self._executor = executor
        self._settle = settle
        self._owner_id = owner_id
        self._lease_seconds = lease_seconds
        self._source = source
        self._excluded_action_kinds = excluded_action_kinds
    async def drain_once(
        self,
        *,
        provider_accepted_reconciliation_gate: (
            ProviderAcceptedReconciliationGate | None
        ) = None,
    ) -> ActionPumpResult:
        """Advance one eligible Action or recover one started dispatch.
        ``ActionDispatchStarted`` records the durable hand-off to an executor,
        not proof that the provider RPC began.  A crash after that boundary is
        therefore intentionally ambiguous: ``none`` becomes ``unknown``
        without re-dispatch; idempotent policies first query then reuse the
        same provider key.
        """
        deferred: ActionPumpResult | None = None
        excluded: set[str] = set()
        while True:
            for _attempt in range(3):
                try:
                    result = await self._drain_once(
                        provider_accepted_reconciliation_gate=(
                            provider_accepted_reconciliation_gate
                        ),
                        excluded_action_ids=excluded,
                    )
                    break
                except ConcurrencyConflict:
                    continue
            else:
                raise ConcurrencyConflict("action pump did not converge after ledger contention")
            if result.status == "deferred_ingress" and result.action_id is not None:
                if result.action_id in excluded:
                    raise RuntimeError("ingress-deferred action was selected twice")
                deferred = deferred or result
                excluded.add(result.action_id)
                continue
            if deferred is not None and result.status in {"idle", "not_due", "owned_elsewhere"}:
                return deferred
            return result
    async def drain_action(self, action_id: str) -> ActionPumpResult:
        if not action_id:
            raise ValueError("targeted Action drain requires an action id")
        for _attempt in range(3):
            try:
                return await self._drain_once(target_action_id=action_id)
            except ConcurrencyConflict:
                continue
        raise ConcurrencyConflict("targeted action pump did not converge after ledger contention")
    async def _drain_once(
        self,
        *,
        target_action_id: str | None = None,
        excluded_action_ids: set[str] | None = None,
        provider_accepted_reconciliation_gate: (
            ProviderAcceptedReconciliationGate | None
        ) = None,
    ) -> ActionPumpResult:
        projection = await self._project()
        expired = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids)
                if item.state in {"authorized", "scheduled", "claimed"}
                and item.expires_at is not None
                and (projection.logical_time or item.logical_time) >= item.expires_at
            ),
            None,
        )
        if expired is not None:
            await self._settle_checked(
                action=expired, result=await self._expired_observation(expired)
            )
            return ActionPumpResult(action_id=expired.action_id, status="expired")
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids)
                if item.state == "authorized"
                and self._is_due(action=item, logical_time=projection.logical_time)
                and self._dependencies_satisfied(action=item, actions=projection.actions)
                and self._expression_dispatch_allowed(item, projection)
            ),
            None,
        )
        if action is None:
            has_ready_scheduled = any(
                self._is_eligible(item, target_action_id, excluded_action_ids)
                and item.state == "scheduled"
                and self._is_due(action=item, logical_time=projection.logical_time)
                and self._dependencies_satisfied(action=item, actions=projection.actions)
                and self._expression_dispatch_allowed(item, projection)
                for item in projection.actions
            )
            if not has_ready_scheduled:
                action = next(
                    (
                        item
                        for item in projection.actions
                        if self._is_eligible(item, target_action_id, excluded_action_ids)
                        if item.state == "authorized"
                        and self._expression_dispatch_allowed(item, projection)
                    ),
                    None,
                )
        if action is not None:
            if (
                (target_action_id is not None or self._is_qq_expression(action))
                and self._is_due(action=action, logical_time=projection.logical_time)
                and self._dependencies_satisfied(action=action, actions=projection.actions)
            ):
                return await self._fast_start_and_dispatch(action=action, projection=projection)
            await self._schedule(action=action, projection=projection)
            projection = await self._project()
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids)
                if item.state == "scheduled"
                and self._is_due(action=item, logical_time=projection.logical_time)
                and self._dependencies_satisfied(action=item, actions=projection.actions)
                and self._expression_dispatch_allowed(item, projection)
            ),
            None,
        )
        if action is not None:
            if self._is_qq_expression(action):
                return await self._fast_start_and_dispatch(action=action, projection=projection)
            claimed = await self._claim_or_reclaim(action=action, projection=projection)
            if claimed is None:
                return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
            return await self._start_and_dispatch(claimed)
        blocked = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids)
                and item.state == "scheduled"
                and self._expression_dispatch_allowed(item, projection)
            ),
            None,
        )
        if blocked is not None:
            return ActionPumpResult(action_id=blocked.action_id, status="not_due")
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids)
                if item.state == "claimed" and self._expression_dispatch_allowed(item, projection)
            ),
            None,
        )
        if action is not None:
            at = projection.logical_time or action.logical_time
            if (self._is_qq_expression(action) and action.claim_lease is not None
                and at >= action.claim_lease.expires_at):
                return await self._fast_start_and_dispatch(action=action, projection=projection)
            claimed = await self._claim_or_reclaim(action=action, projection=projection)
            if claimed is None:
                return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
            return await self._start_and_dispatch(claimed)
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids) and item.state == "dispatch_started"
            ),
            None,
        )
        if action is not None:
            return await self._recover_dispatch(action)
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids) and item.state == "provider_accepted"
            ),
            None,
        )
        if action is not None:
            return await self._recover_provider_accepted(
                action,
                reconciliation_gate=provider_accepted_reconciliation_gate,
            )
        action = next(
            (
                item
                for item in projection.actions
                if self._is_eligible(item, target_action_id, excluded_action_ids) and item.state == "unknown"
            ),
            None,
        )
        if action is not None:
            return await self._reconcile_unknown(
                action,
                reconciliation_gate=provider_accepted_reconciliation_gate,
            )
        return ActionPumpResult(status="idle")
    async def _fast_start_and_dispatch(self, *, action: Action, projection) -> ActionPumpResult:
        at = projection.logical_time or action.logical_time
        previous_lease = action.claim_lease
        attempt_id = "attempt:action-pump:" + _digest(
            [action.action_id, "initial" if previous_lease is None else previous_lease.attempt_id]
        )
        lease = ClaimLease(
            owner_id=self._owner_id,
            attempt_id=attempt_id,
            acquired_at=at,
            expires_at=at + timedelta(seconds=self._lease_seconds),
        )
        scheduled_payload = {"action_id": action.action_id}
        claimed_payload = {
            "action_id": action.action_id,
            "claim_lease": lease.model_dump(mode="json"),
        }
        dispatch_payload = {
            "action_id": action.action_id,
            "owner_id": lease.owner_id,
            "attempt_id": lease.attempt_id,
            "started_at": at.isoformat(),
        }
        events = []
        if action.state == "authorized":
            events.append(self._lifecycle_event(
                action=action,
                event_type="ActionScheduled",
                payload=scheduled_payload,
                suffix="scheduled",
                at=at,
            ))
        events.extend([
            self._lifecycle_event(
                action=action,
                event_type=("ActionReclaimed" if action.state == "claimed" else "ActionClaimed"),
                payload=claimed_payload,
                suffix=attempt_id,
                at=at,
            ),
            self._lifecycle_event(
                action=action,
                event_type="ActionDispatchStarted",
                payload=dispatch_payload,
                suffix=f"dispatch:{attempt_id}",
                at=at,
            ),
        ])
        commit_id = "commit:action-pump:dispatch-fast:" + _digest(
            [action.action_id, attempt_id]
        )
        try:
            if self._ledger.blocks_event_loop:
                import asyncio
                await asyncio.to_thread(
                    self._ledger.commit,
                    events,
                    expected_world_revision=projection.world_revision,
                    expected_deliberation_revision=projection.deliberation_revision,
                    commit_id=commit_id,
                )
            else:
                self._ledger.commit(
                    events,
                    expected_world_revision=projection.world_revision,
                    expected_deliberation_revision=projection.deliberation_revision,
                    commit_id=commit_id,
                )
        except QQIngressAwaitingObservation:
            return ActionPumpResult(action_id=action.action_id, action_kind=action.kind, status="deferred_ingress")
        latest = await self._project()
        current = next(
            (item for item in latest.actions if item.action_id == action.action_id),
            None,
        )
        if (
            current is None
            or current.state != "dispatch_started"
            or current.claim_lease is None
            or current.claim_lease.attempt_id != attempt_id
        ):
            return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
        if current.not_before is not None:
            observed_at = latest.logical_time or current.logical_time
            _LOG.info(
                "action due dispatch action_id=%s plan_id=%s due_drift_ms=%.1f",
                current.action_id,
                current.expression_plan_id or "none",
                max(0.0, (observed_at - current.not_before).total_seconds() * 1_000),
            )
        result = await self._call_executor(
            action=current,
            operation="dispatch",
            projection=latest,
            prior_dispatch_may_have_started=False,
        )
        if isinstance(result, ActionPumpResult):
            return result
        return await self._settle_or_pending(action=current, result=result, dispatched=True)
    def _is_eligible(self, action: Action, target_action_id: str | None, excluded_action_ids: set[str] | None = None) -> bool:
        return (
            action.kind not in self._excluded_action_kinds
            and action.action_id not in (excluded_action_ids or set())
            and (target_action_id is None or action.action_id == target_action_id)
        )
    @staticmethod
    def _is_qq_expression(action: Action) -> bool:
        return action.expression_plan_id is not None and action.target.startswith("conversation:qq:c2c:")
    async def _schedule(self, *, action: Action, projection) -> None:
        await self._commit_event(
            action=action,
            event_type="ActionScheduled",
            payload={"action_id": action.action_id},
            projection=projection,
            suffix="scheduled",
            at=projection.logical_time or action.logical_time,
        )
    async def _claim_or_reclaim(self, *, action: Action, projection) -> Action | None:
        at = projection.logical_time or action.logical_time
        lease = action.claim_lease
        if action.state == "claimed" and lease is not None:
            if at < lease.expires_at:
                return None
        attempt_id = "attempt:action-pump:" + _digest(
            [action.action_id, "initial" if lease is None else lease.attempt_id]
        )
        new_lease = ClaimLease(
            owner_id=self._owner_id,
            attempt_id=attempt_id,
            acquired_at=at,
            expires_at=at + timedelta(seconds=self._lease_seconds),
        )
        event_type = "ActionClaimed" if action.state == "scheduled" else "ActionReclaimed"
        await self._commit_event(
            action=action,
            event_type=event_type,
            payload={"action_id": action.action_id, "claim_lease": new_lease.model_dump(mode="json")},
            projection=projection,
            suffix=attempt_id,
            at=at,
        )
        return action.model_copy(update={"state": "claimed", "claim_lease": new_lease})
    async def _start_and_dispatch(self, action: Action) -> ActionPumpResult:
        assert action.claim_lease is not None
        claim = action.claim_lease
        for attempt in range(3):
            projection = await self._project()
            current = next(
                (item for item in projection.actions if item.action_id == action.action_id), None
            )
            if current is None or current.state != "claimed" or current.claim_lease != claim:
                return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
            if not self._expression_dispatch_allowed(current, projection):
                return ActionPumpResult(action_id=action.action_id, status="not_due")
            action = current
            at = projection.logical_time or action.logical_time
            if at >= claim.expires_at:
                return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
            try:
                await self._commit_event(
                    action=action,
                    event_type="ActionDispatchStarted",
                    payload={
                        "action_id": action.action_id,
                        "owner_id": claim.owner_id,
                        "attempt_id": claim.attempt_id,
                        "started_at": at.isoformat(),
                    },
                    projection=projection,
                    suffix=f"dispatch:{claim.attempt_id}",
                    at=at,
                )
                break
            except QQIngressAwaitingObservation:
                return ActionPumpResult(action_id=action.action_id, action_kind=action.kind, status="deferred_ingress")
            except ConcurrencyConflict:
                if attempt == 2:
                    raise
        if action.not_before is not None:
            _LOG.info(
                "action due dispatch action_id=%s plan_id=%s due_drift_ms=%.1f",
                action.action_id,
                action.expression_plan_id or "none",
                max(0.0, (at - action.not_before).total_seconds() * 1_000),
            )
        result = await self._call_executor(
            action=action,
            operation="dispatch",
            projection=await self._project(),
            prior_dispatch_may_have_started=False,
        )
        if isinstance(result, ActionPumpResult):
            return result
        return await self._settle_or_pending(action=action, result=result, dispatched=True)
    async def _enforce_executor_authority(self, *, action: Action, projection) -> None:
        checker = getattr(self._executor, "assert_dispatch_authorized", None)
        if checker is None:
            return
        result = checker(action=action, projection=projection)
        if inspect.isawaitable(result):
            await result
    @staticmethod
    def _expression_dispatch_allowed(action: Action, projection) -> bool:
        if action.expression_plan_id is None:
            return True
        beat_id = action.expression_beat_id
        assert beat_id is not None
        beat = next((item for item in projection.expression_beats if item.beat_id == beat_id), None)
        plan = next(
            (item for item in projection.expression_plans if item.plan_id == action.expression_plan_id),
            None,
        )
        if (
            beat is None
            or plan is None
            or beat.state != "authorized"
            or plan.state != "authorized"
            or beat.plan_id != action.expression_plan_id
            or beat.action_id != action.action_id
        ):
            return False
        return (
            later_dispatch_allowed(
                projection,
                action,
                getattr(projection, "logical_time", None) or action.logical_time,
            )
            and not expression_beat_is_gated(
                projection=projection,
                plan_id=action.expression_plan_id,
                beat_id=beat_id,
            )
        )
    async def _recover_dispatch(self, action: Action) -> ActionPumpResult:
        projection = await self._project()
        current_time = projection.logical_time or action.logical_time
        persisted = await self._resume_persisted_result(
            action=action,
            projection=projection,
        )
        if persisted is not None:
            return persisted
        pending = action.dispatch_pending
        if pending is not None:
            if current_time < pending.lookup_after:
                return ActionPumpResult(action_id=action.action_id, status="pending")
            if current_time >= pending.deadline:
                receipt = await self._unknown_receipt(
                    action, error_class="provider_pending_deadline_elapsed"
                )
                await self._settle_checked(
                    action=action,
                    result=self._external_observation(action=action, receipt=receipt),
                )
                return ActionPumpResult(action_id=action.action_id, status="marked_unknown")
            result = await self._call_executor(
                action=action,
                operation="lookup",
                projection=await self._project(),
                prior_dispatch_may_have_started=True,
            )
            if isinstance(result, ActionPumpResult):
                return result
            if result is None:
                if action.recovery_policy == "none":
                    return ActionPumpResult(action_id=action.action_id, status="pending")
                result = await self._call_executor(
                    action=action,
                    operation="dispatch",
                    projection=await self._project(),
                    prior_dispatch_may_have_started=True,
                )
                if isinstance(result, ActionPumpResult):
                    return result
            return await self._settle_or_pending(action=action, result=result, dispatched=False)
        if action.claim_lease is not None and current_time < action.claim_lease.expires_at:
            return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
        if action.recovery_policy == "none":
            result = await self._unknown_receipt(action)
            await self._settle_checked(
                action=action, result=self._external_observation(action=action, receipt=result)
            )
            return ActionPumpResult(action_id=action.action_id, status="marked_unknown")
        if action.recovery_policy not in {"effect_once", "result_lookup"}:
            raise ValueError(f"unsupported Action recovery policy {action.recovery_policy!r}")
        result = await self._call_executor(
            action=action,
            operation="lookup",
            projection=await self._project(),
            prior_dispatch_may_have_started=True,
        )
        if isinstance(result, ActionPumpResult):
            return result
        if result is None:
            result = await self._call_executor(
                action=action,
                operation="dispatch",
                projection=await self._project(),
                prior_dispatch_may_have_started=True,
            )
            if isinstance(result, ActionPumpResult):
                return result
        return await self._settle_or_pending(action=action, result=result, dispatched=False)
    async def _resume_persisted_result(
        self,
        *,
        action: Action,
        projection,
        reconciliation_gate: ProviderAcceptedReconciliationGate | None = None,
    ) -> ActionPumpResult | None:
        persisted_result = next(
            (
                result
                for result in projection.pending_external_observations
                if result.kind == "execution_receipt"
                and result.world_id == action.world_id
                and result.action_id == action.action_id
                and result.idempotency_key == action.idempotency_key
            ),
            None,
        )
        if persisted_result is None:
            return None
        if not await self._try_settle_provider_accepted_result(
            action=action,
            result=persisted_result,
            reconciliation_gate=reconciliation_gate,
        ):
            return ActionPumpResult(
                action_id=action.action_id,
                status="deferred_visible_turn",
            )
        provider_status = (
            persisted_result.status
            if persisted_result.status
            in {"provider_accepted", "delivered", "failed", "unknown"}
            else None
        )
        return ActionPumpResult(
            action_id=action.action_id,
            action_kind=action.kind,
            status="settled",
            provider_status=provider_status,
        )
    async def _recover_provider_accepted(
        self,
        action: Action,
        *,
        reconciliation_gate: ProviderAcceptedReconciliationGate | None = None,
    ) -> ActionPumpResult:
        projection = await self._project()
        persisted = await self._resume_persisted_result(
            action=action,
            projection=projection,
            reconciliation_gate=reconciliation_gate,
        )
        if persisted is not None:
            return persisted
        try:
            await self._enforce_executor_authority(action=action, projection=projection)
        except TerminalPreDispatchFailure as failure:
            acquired = await self._try_acquire_provider_reconciliation(
                reconciliation_gate
            )
            if not acquired:
                return ActionPumpResult(
                    action_id=action.action_id,
                    status="deferred_visible_turn",
                )
            try:
                return await self._settle_pre_dispatch_failure(
                    action=action,
                    failure=failure,
                    prior_dispatch_may_have_started=True,
                )
            finally:
                await self._release_provider_reconciliation(reconciliation_gate)
        current_time = projection.logical_time or action.logical_time
        if action.claim_lease is not None and current_time < action.claim_lease.expires_at:
            return ActionPumpResult(action_id=action.action_id, status="owned_elsewhere")
        verify = getattr(self._executor, "verify_delivery", None)
        if callable(verify):
            ack = next(
                (
                    receipt
                    for receipt in projection.execution_receipts
                    if receipt.action_id == action.action_id
                    and receipt.observed_state == "provider_accepted"
                    and not receipt.is_terminal
                ),
                None,
            )
            if ack is not None:
                verified = await verify(action, provider_ref=ack.provider_ref)
                if verified is not None and verified.status in {"delivered", "failed"}:
                    result = self._external_observation(
                        action=action,
                        receipt=verified,
                    )
                    if not await self._try_settle_provider_accepted_result(
                        action=action,
                        result=result,
                        reconciliation_gate=reconciliation_gate,
                    ):
                        return ActionPumpResult(
                            action_id=action.action_id,
                            status="deferred_visible_turn",
                        )
                    return ActionPumpResult(
                        action_id=action.action_id,
                        action_kind=action.kind,
                        status="settled",
                        provider_status=verified.status,
                    )
        receipt = await self._unknown_receipt(
            action, error_class="provider_accepted_without_terminal_receipt"
        )
        if not await self._try_settle_provider_accepted_result(
            action=action,
            result=self._external_observation(action=action, receipt=receipt),
            reconciliation_gate=reconciliation_gate,
        ):
            return ActionPumpResult(
                action_id=action.action_id,
                status="deferred_visible_turn",
            )
        return ActionPumpResult(action_id=action.action_id, status="marked_unknown")
    async def _reconcile_unknown(
        self,
        action: Action,
        *,
        reconciliation_gate: ProviderAcceptedReconciliationGate | None = None,
    ) -> ActionPumpResult:
        projection = await self._project()
        persisted = await self._resume_persisted_result(
            action=action,
            projection=projection,
            reconciliation_gate=reconciliation_gate,
        )
        if persisted is not None:
            return persisted
        verify = getattr(self._executor, "verify_delivery", None)
        ack = next(
            (
                receipt
                for receipt in projection.execution_receipts
                if receipt.action_id == action.action_id
                and receipt.observed_state == "provider_accepted"
                and not receipt.is_terminal
            ),
            None,
        )
        if callable(verify) and ack is not None:
            verified = await verify(action, provider_ref=ack.provider_ref)
            if verified is not None and verified.status in {"delivered", "failed"}:
                result = self._external_observation(action=action, receipt=verified)
                if not await self._try_settle_provider_accepted_result(
                    action=action,
                    result=result,
                    reconciliation_gate=reconciliation_gate,
                ):
                    return ActionPumpResult(
                        action_id=action.action_id,
                        status="deferred_visible_turn",
                    )
                return ActionPumpResult(
                    action_id=action.action_id,
                    action_kind=action.kind,
                    status="settled",
                    provider_status=verified.status,
                )
        return ActionPumpResult(status="idle")
    @staticmethod
    async def _try_acquire_provider_reconciliation(
        gate: ProviderAcceptedReconciliationGate | None,
    ) -> bool:
        return gate is None or await gate.try_acquire_reconciliation()
    @staticmethod
    async def _release_provider_reconciliation(
        gate: ProviderAcceptedReconciliationGate | None,
    ) -> None:
        if gate is not None:
            await gate.release_reconciliation()
    async def _try_settle_provider_accepted_result(
        self,
        *,
        action: Action,
        result: ExternalObservation,
        reconciliation_gate: ProviderAcceptedReconciliationGate | None,
    ) -> bool:
        if not await self._try_acquire_provider_reconciliation(reconciliation_gate):
            return False
        try:
            await self._settle_checked(action=action, result=result)
        finally:
            await self._release_provider_reconciliation(reconciliation_gate)
        return True
    async def _call_executor(
        self,
        *,
        action: Action,
        operation: Literal["dispatch", "lookup"],
        projection,
        prior_dispatch_may_have_started: bool,
    ) -> ProviderReceipt | DispatchPending | None | ActionPumpResult:
        try:
            await self._enforce_executor_authority(action=action, projection=projection)
            if operation == "dispatch":
                return await self._executor.dispatch(action)
            return await self._executor.lookup_result(action)
        except TerminalPreDispatchFailure as failure:
            return await self._settle_pre_dispatch_failure(
                action=action,
                failure=failure,
                prior_dispatch_may_have_started=prior_dispatch_may_have_started,
            )
    async def _settle_pre_dispatch_failure(
        self,
        *,
        action: Action,
        failure: TerminalPreDispatchFailure,
        prior_dispatch_may_have_started: bool,
    ) -> ActionPumpResult:
        status: Literal["failed", "unknown"] = (
            "unknown" if prior_dispatch_may_have_started else "failed"
        )
        at = (await self._project()).logical_time or action.logical_time
        source_event_id = "local-preflight:" + _digest(
            [action.action_id, action.idempotency_key, failure.error_class, status]
        )
        pending = action.dispatch_pending
        provider = pending.provider if pending is not None else failure.provider
        provider_ref = (
            pending.provider_ref
            if pending is not None and pending.provider_ref is not None
            else source_event_id
        )
        receipt = ProviderReceipt(
            provider_receipt_id=f"receipt:action-preflight:{action.action_id}:{status}",
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            provider=provider,
            provider_ref=provider_ref,
            status=status,
            artifact_refs=(),
            cost_actual=0,
            error_class=failure.error_class,
            received_at=at,
            raw_payload_hash="sha256:"
            + _digest([action.action_id, source_event_id, failure.error_class]),
        )
        await self._settle_checked(
            action=action,
            result=self._external_observation(action=action, receipt=receipt),
        )
        return ActionPumpResult(
            action_id=action.action_id,
            action_kind=action.kind,
            status="settled",
            provider_status=status,
        )
    async def _settle_or_pending(
        self, *, action: Action, result: ProviderReceipt | DispatchPending | None, dispatched: bool
    ) -> ActionPumpResult:
        if result is None:
            return ActionPumpResult(
                action_id=action.action_id, status="pending" if dispatched else "dispatched"
            )
        if isinstance(result, DispatchPending):
            self._validate_pending(action=action, pending=result)
            await self._record_pending(action=action, pending=result)
            return ActionPumpResult(action_id=action.action_id, status="pending")
        await self._settle_checked(
            action=action, result=self._external_observation(action=action, receipt=result)
        )
        provider_status = result.status
        if action.kind == "media_delivery" and result.status == "provider_accepted":
            verify = getattr(self._executor, "verify_delivery", None)
            if callable(verify):
                verified = await verify(action, provider_ref=result.provider_ref)
                if verified is not None and verified.status in {"delivered", "failed"}:
                    await self._settle_checked(
                        action=action,
                        result=self._external_observation(action=action, receipt=verified),
                    )
                    provider_status = verified.status
        return ActionPumpResult(
            action_id=action.action_id,
            action_kind=action.kind,
            status="settled",
            provider_status=provider_status,
        )
    async def _settle_checked(self, *, action: Action, result: ExternalObservation) -> None:
        if (
            result.world_id != self._ledger.world_id
            or result.action_id != action.action_id
            or result.idempotency_key != action.idempotency_key
        ):
            raise ValueError("action executor returned a receipt for another effect")
        await self._settle(result)
    async def _unknown_receipt(
        self, action: Action, *, error_class: str = "dispatch_started_without_idempotent_recovery"
    ) -> ProviderReceipt:
        at = (await self._project()).logical_time or action.logical_time
        source_event_id = "unknown:" + _digest([action.action_id, action.claim_lease.attempt_id if action.claim_lease else "none"])
        pending = action.dispatch_pending
        provider = pending.provider if pending is not None else self._source
        provider_ref = (
            (pending.provider_ref or source_event_id) if pending is not None else source_event_id
        )
        return ProviderReceipt(
            provider_receipt_id=f"receipt:action-unknown:{action.action_id}",
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            provider=provider,
            provider_ref=provider_ref,
            status="unknown",
            artifact_refs=(),
            cost_actual=0,
            error_class=error_class,
            received_at=at,
            raw_payload_hash="sha256:" + _digest([action.action_id, source_event_id]),
        )
    @staticmethod
    def _validate_pending(*, action: Action, pending: DispatchPending) -> None:
        if (
            pending.action_id != action.action_id
            or pending.idempotency_key != action.idempotency_key
            or pending.idempotency_mode != action.recovery_policy
        ):
                raise ValueError("action executor returned pending state for another effect")
    async def _record_pending(self, *, action: Action, pending: DispatchPending) -> None:
        projection = await self._project()
        at = projection.logical_time or action.logical_time
        await self._commit_event(
            action=action,
            event_type="ActionDispatchPending",
            payload={"pending": pending.model_dump(mode="json")},
            projection=projection,
            suffix=f"pending:{pending.provider}:{pending.provider_ref or 'unbound'}",
            at=at,
        )
    @staticmethod
    def _external_observation(*, action: Action, receipt: ProviderReceipt) -> ExternalObservation:
        if receipt.action_id != action.action_id or receipt.idempotency_key != action.idempotency_key:
            raise ValueError("action executor returned a receipt for another effect")
        pending = action.dispatch_pending
        if pending is not None and (
            receipt.provider != pending.provider
            or (pending.provider_ref is not None and receipt.provider_ref != pending.provider_ref)
        ):
            raise ValueError("action executor receipt does not bind the pending provider reference")
        return ExternalObservation(
            schema_version="world-v2.1",
            result_id=f"result:{receipt.provider}:{receipt.provider_receipt_id}",
            world_id=action.world_id,
            logical_time=receipt.received_at,
            created_at=receipt.received_at,
            trace_id=action.trace_id,
            causation_id=action.action_id,
            correlation_id=action.correlation_id,
            kind="execution_receipt",
            source=receipt.provider,
            source_event_id=receipt.provider_ref,
            action_id=receipt.action_id,
            idempotency_key=receipt.idempotency_key,
            status=receipt.status,
            provider_ref=receipt.provider_ref,
            artifact_refs=receipt.artifact_refs,
            cost_actual=receipt.cost_actual,
            error_class=receipt.error_class,
            observed_at=receipt.received_at,
            raw_payload_hash=receipt.raw_payload_hash,
            result_ref=receipt.result_ref,
            result_hash=receipt.result_hash,
        )
    async def _expired_observation(self, action: Action) -> ExternalObservation:
        at = (await self._project()).logical_time or action.logical_time
        source_event_id = "expired:" + _digest([action.action_id, action.expires_at.isoformat()])
        return ExternalObservation(
            schema_version="world-v2.1",
            result_id=f"result:action-expired:{action.action_id}",
            world_id=action.world_id,
            logical_time=at,
            created_at=at,
            trace_id=action.trace_id,
            causation_id=action.action_id,
            correlation_id=action.correlation_id,
            kind="execution_receipt",
            source=self._source,
            source_event_id=source_event_id,
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            status="expired",
            provider_ref=source_event_id,
            artifact_refs=(),
            cost_actual=0,
            error_class="action_deadline_elapsed_before_dispatch",
            observed_at=at,
            raw_payload_hash="sha256:" + _digest([action.action_id, source_event_id]),
        )
    async def _commit_event(
        self,
        *,
        action: Action,
        event_type: str,
        payload: dict[str, object],
        projection,
        suffix: str,
        at,
    ) -> None:
        event = self._lifecycle_event(
            action=action,
            event_type=event_type,
            payload=payload,
            suffix=suffix,
            at=at,
        )
        commit_id = f"commit:action-pump:{event_type.lower()}:{_digest([action.action_id, suffix])}"
        if self._ledger.blocks_event_loop:
            import asyncio
            await asyncio.to_thread(
                self._ledger.commit,
                [event],
                expected_world_revision=projection.world_revision,
                expected_deliberation_revision=projection.deliberation_revision,
                commit_id=commit_id,
            )
            return
        self._ledger.commit(
            [event],
            expected_world_revision=projection.world_revision,
            expected_deliberation_revision=projection.deliberation_revision,
            commit_id=commit_id,
        )
    def _lifecycle_event(
        self,
        *,
        action: Action,
        event_type: str,
        payload: dict[str, object],
        suffix: str,
        at,
    ) -> WorldEvent:
        identity = domain_idempotency_key(
            event_type=event_type, world_id=action.world_id, payload=payload
        ) or "world-v2:action-pump:" + _digest([event_type, action.world_id, payload])
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=f"event:action-pump:{event_type.lower()}:{_digest([action.action_id, suffix])}",
            world_id=action.world_id,
            event_type=event_type,
            logical_time=at,
            created_at=at,
            actor=self._owner_id,
            source=self._source,
            trace_id=action.trace_id,
            causation_id=action.causation_id,
            correlation_id=action.correlation_id,
            idempotency_key=identity,
            payload=payload,
        )
        return event
    async def _project(self):
        if self._ledger.blocks_event_loop:
            import asyncio
            return await asyncio.to_thread(self._ledger.project)
        return self._ledger.project()
    @staticmethod
    def _is_due(*, action: Action, logical_time) -> bool:
        return action.not_before is None or (logical_time is not None and action.not_before <= logical_time)
    @staticmethod
    def _dependencies_satisfied(*, action: Action, actions: tuple[Action, ...]) -> bool:
        by_id = {item.action_id: item for item in actions}
        for dependency_id in action.dependencies:
            dependency = by_id.get(dependency_id)
            if dependency is None:
                return False
            if dependency.state == "delivered":
                continue
            if (
                dependency.state == "provider_accepted"
                and action.expression_plan_id is not None
                and dependency.expression_plan_id == action.expression_plan_id
            ):
                continue
            if (
                dependency.kind == "typing"
                and dependency.state in {"failed", "unknown", "expired"}
                and action.expression_plan_id is not None
                and dependency.expression_plan_id == action.expression_plan_id
            ):
                continue
            return False
        return True
__all__ = [
    "ActionExecutor",
    "ActionPump",
    "ActionPumpResult",
    "PreDispatchFailureCode",
    "TerminalPreDispatchFailure",
]
