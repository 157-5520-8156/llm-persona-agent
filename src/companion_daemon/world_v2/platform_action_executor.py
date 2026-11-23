from __future__ import annotations
from datetime import datetime
import hashlib
import json
from typing import Literal, Protocol
from .action_pump import ActionExecutor, TerminalPreDispatchFailure
from .media_provider_grants import (
    ProviderMediaGrantError,
    require_provider_media_grant,
)
from .media_delivery_runtime import (
    MediaDeliveryError,
    require_current_media_delivery_approval,
)
from .production_latency_trace import ProductionLatencyRecorder, TurnLatencyTrace
from .schema_core import FrozenModel
from .schemas import Action, DispatchPending, LedgerProjection, ProviderReceipt
SUPPORTED_PLATFORM_ACTION_KINDS = frozenset(
    {"reply", "followup", "proactive_message", "reaction", "typing", "sticker", "media_delivery"}
)
USER_VISIBLE_PLATFORM_ACTION_KINDS = frozenset(
    {"reply", "followup", "proactive_message", "reaction", "sticker", "media_delivery"}
)
CONTENT_TYPES_BY_KIND = {
    "reply": frozenset({"text/plain"}),
    "followup": frozenset({"text/plain", "application/vnd.world-v2.sticker+json"}),
    "proactive_message": frozenset({"text/plain"}),
    "reaction": frozenset({"application/vnd.world-v2.reaction+json"}),
    "typing": frozenset({"application/vnd.world-v2.typing+json"}),
    "sticker": frozenset({"application/vnd.world-v2.sticker+json"}),
    "media_delivery": frozenset({"application/vnd.world-v2.media-artifact+json"}),
}
class ResolvedActionPayload(FrozenModel):
    payload_ref: str
    payload_hash: str
    content_type: str
    body: str
class AuthorizedPayloadResolutionError(ValueError):
    """A declared immutable-payload proof failure, not an arbitrary reader bug."""
class PlatformDispatchRequest(FrozenModel):
    action_id: str
    kind: Literal[
        "reply", "followup", "proactive_message", "reaction", "typing", "sticker",
        "media_delivery",
    ]
    target: str
    payload_ref: str
    payload_hash: str
    content_type: str
    body: str
    idempotency_key: str
    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
class PlatformDispatchReceipt(FrozenModel):
    provider_receipt_id: str
    provider_ref: str
    status: Literal["provider_accepted", "delivered", "failed", "unknown"]
    artifact_refs: tuple[str, ...] = ()
    cost_actual: int = 0
    error_class: str | None = None
    received_at: datetime
    raw_payload_hash: str
    idempotency_key: str
    request_fingerprint: str | None = None
class AuthorizedPayloadReader(Protocol):
    async def resolve(self, action: Action) -> ResolvedActionPayload: ...
class PlatformTransport(Protocol):
    provider: str
    async def send(
        self, request: PlatformDispatchRequest
    ) -> PlatformDispatchReceipt | DispatchPending: ...
    async def lookup(
        self, *, idempotency_key: str, request_fingerprint: str
    ) -> PlatformDispatchReceipt | DispatchPending | None: ...
class PlatformActionExecutor(ActionExecutor):
    def __init__(
        self,
        *,
        payloads: AuthorizedPayloadReader,
        transport: PlatformTransport,
        latency_recorder: ProductionLatencyRecorder | None = None,
    ) -> None:
        if not transport.provider:
            raise ValueError("platform transport provider is required")
        self._payloads = payloads
        self._transport = transport
        self._latency = latency_recorder
    async def assert_dispatch_authorized(
        self, *, action: Action, projection: LedgerProjection
    ) -> None:
        if action.kind == "media_delivery":
            try:
                require_current_media_delivery_approval(
                    action=action,
                    projection=projection,
                    logical_time=projection.logical_time or action.logical_time,
                )
            except MediaDeliveryError as exc:
                raise TerminalPreDispatchFailure(
                    provider=self._transport.provider,
                    error_class="local_preflight_authorization_rejected",
                    message="media delivery authorization was rejected before provider dispatch",
                ) from exc
    async def dispatch(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        trace = self._trace(action)
        if trace is None:
            request = await self._request_for(action)
            result = await self._transport.send(request)
        else:
            async with trace.measure("dispatch"):
                request = await self._request_for(action)
            async with trace.measure("receipt"):
                result = await self._transport.send(request)
        bound = self._bind_result(action=action, result=result, request=request)
        self._mark_visible_if_observed(trace=trace, action=action, result=bound)
        return bound
    async def lookup_result(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        trace = self._trace(action)
        if trace is None:
            request = await self._request_for(action)
            result = await self._transport.lookup(
                idempotency_key=action.idempotency_key, request_fingerprint=request.fingerprint
            )
        else:
            async with trace.measure("dispatch"):
                request = await self._request_for(action)
            async with trace.measure("receipt"):
                result = await self._transport.lookup(
                    idempotency_key=action.idempotency_key,
                    request_fingerprint=request.fingerprint,
                )
        bound = self._bind_result(action=action, result=result, request=request)
        self._mark_visible_if_observed(trace=trace, action=action, result=bound)
        return bound
    async def verify_delivery(
        self, action: Action, *, provider_ref: str
    ) -> ProviderReceipt | None:
        verify = getattr(self._transport, "verify_delivery", None)
        if not callable(verify):
            return None
        result = await verify(
            idempotency_key=action.idempotency_key,
            target=action.target,
            provider_ref=provider_ref,
        )
        if result is None:
            return None
        if result.status not in {"delivered", "failed"}:
            raise ValueError("delivery verification must return terminal evidence or None")
        if result.idempotency_key != action.idempotency_key:
            raise ValueError("delivery verification receipt does not bind the Action")
        bound = ProviderReceipt(
            provider_receipt_id=result.provider_receipt_id,
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            provider=self._transport.provider,
            provider_ref=result.provider_ref,
            status=result.status,
            artifact_refs=result.artifact_refs,
            cost_actual=result.cost_actual,
            error_class=result.error_class,
            received_at=result.received_at,
            raw_payload_hash=result.raw_payload_hash,
        )
        self._mark_visible_if_observed(
            trace=self._trace(action), action=action, result=bound
        )
        return bound
    def _trace(self, action: Action) -> TurnLatencyTrace | None:
        return self._latency.get(action.trace_id) if self._latency is not None else None
    @staticmethod
    def _mark_visible_if_observed(
        *,
        trace: TurnLatencyTrace | None,
        action: Action,
        result: ProviderReceipt | DispatchPending | None,
    ) -> None:
        if (
            trace is not None
            and action.kind in USER_VISIBLE_PLATFORM_ACTION_KINDS
            and isinstance(result, ProviderReceipt)
        ):
            if result.status == "provider_accepted":
                trace.mark_provider_accepted_candidate()
                return
            if result.status != "delivered":
                return
            trace.mark_verified_visible()
    async def _request_for(self, action: Action) -> PlatformDispatchRequest:
        kind = self._kind(action)
        try:
            payload = await self._payloads.resolve(action)
        except AuthorizedPayloadResolutionError as exc:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_unavailable",
                message="authorized payload proof is unavailable before provider dispatch",
            ) from exc
        self._validate_payload(action=action, payload=payload)
        return PlatformDispatchRequest(
            action_id=action.action_id,
            kind=kind,
            target=action.target,
            payload_ref=payload.payload_ref,
            payload_hash=payload.payload_hash,
            content_type=payload.content_type,
            body=payload.body,
            idempotency_key=action.idempotency_key,
        )
    def _kind(
        self,
        action: Action,
    ) -> Literal[
        "reply", "followup", "proactive_message", "reaction", "typing", "sticker",
        "media_delivery",
    ]:
        if action.layer != "external_action" or action.kind not in SUPPORTED_PLATFORM_ACTION_KINDS:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_action_unsupported",
                message=f"platform executor does not support action kind {action.kind!r}",
            )
        return action.kind  # type: ignore[return-value]
    def _validate_payload(self, *, action: Action, payload: ResolvedActionPayload) -> None:
        if payload.payload_ref != action.payload_ref or payload.payload_hash != action.payload_hash:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_binding_mismatch",
                message="resolved payload does not bind the authorized Action",
            )
        if payload.content_type not in CONTENT_TYPES_BY_KIND[action.kind]:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_content_type_rejected",
                message="resolved payload content type is not allowed for Action kind",
            )
        actual = "sha256:" + hashlib.sha256(payload.body.encode("utf-8")).hexdigest()
        if action.payload_hash != actual:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_hash_mismatch",
                message="resolved payload hash does not match authorized payload bytes",
            )
    def _bind_result(
        self,
        *,
        action: Action,
        result: PlatformDispatchReceipt | DispatchPending | None,
        request: PlatformDispatchRequest | None,
    ) -> ProviderReceipt | DispatchPending | None:
        if result is None:
            return None
        if isinstance(result, DispatchPending):
            if (
                result.action_id != action.action_id
                or result.idempotency_key != action.idempotency_key
            ):
                raise ValueError("platform pending result does not bind the Action")
            if result.provider != self._transport.provider:
                raise ValueError("platform pending result provider mismatch")
            return result
        if result.idempotency_key != action.idempotency_key:
            raise ValueError("platform receipt idempotency key does not bind the Action")
        if request is not None and result.request_fingerprint != request.fingerprint:
            raise ValueError(
                "platform receipt request fingerprint does not bind dispatched payload"
            )
        return ProviderReceipt(
            provider_receipt_id=result.provider_receipt_id,
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            provider=self._transport.provider,
            provider_ref=result.provider_ref,
            status=result.status,
            artifact_refs=result.artifact_refs,
            cost_actual=result.cost_actual,
            error_class=result.error_class,
            received_at=result.received_at,
            raw_payload_hash=result.raw_payload_hash,
        )
class MediaProviderDispatchRequest(FrozenModel):
    action_id: str
    kind: Literal["media_planning", "media_render", "media_inspection", "media_repair"]
    provider_ref: str
    payload_ref: str
    payload_hash: str
    content_type: str
    body: str
    idempotency_key: str
    grant_id: str
    grant_revision: int
    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
class MediaProviderTransport(Protocol):
    provider: str
    async def send(
        self, request: MediaProviderDispatchRequest
    ) -> PlatformDispatchReceipt | DispatchPending: ...
    async def lookup(
        self, *, idempotency_key: str, request_fingerprint: str
    ) -> PlatformDispatchReceipt | DispatchPending | None: ...
class ProviderMediaActionExecutor(ActionExecutor):
    def __init__(
        self, *, payloads: AuthorizedPayloadReader, transport: MediaProviderTransport
    ) -> None:
        if not transport.provider:
            raise ValueError("media provider transport provider is required")
        self._payloads = payloads
        self._transport = transport
        self._dispatch_authorizations: set[tuple[str, str, int]] = set()
    async def assert_dispatch_authorized(
        self, *, action: Action, projection: LedgerProjection
    ) -> None:
        logical_time = projection.logical_time or action.logical_time
        try:
            grant = require_provider_media_grant(
                action=action, projection=projection, logical_time=logical_time
            )
        except ProviderMediaGrantError as exc:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_authorization_rejected",
                message="provider media authorization was rejected before provider dispatch",
            ) from exc
        self._dispatch_authorizations.add((action.action_id, grant.grant_id, grant.entity_revision))
    async def dispatch(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        request = await self._request_for(action)
        result = await self._transport.send(request)
        return self._bind_result(action=action, result=result, request=request)
    async def lookup_result(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        request = await self._request_for(action)
        result = await self._transport.lookup(
            idempotency_key=action.idempotency_key, request_fingerprint=request.fingerprint
        )
        return self._bind_result(action=action, result=result, request=request)
    async def _request_for(self, action: Action) -> MediaProviderDispatchRequest:
        if action.kind not in {
            "media_planning",
            "media_render",
            "media_inspection",
            "media_repair",
        }:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_action_unsupported",
                message="media provider executor does not support this Action kind",
            )
        if action.layer != "media_action" or action.provider_media_grant is None:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_authorization_rejected",
                message="media provider Action lacks enforcement grant binding",
            )
        authority_key = (
            action.action_id,
            action.provider_media_grant.grant_id,
            action.provider_media_grant.grant_revision,
        )
        if authority_key not in self._dispatch_authorizations:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_authorization_rejected",
                message="media provider dispatch was not authorized by ActionPump",
            )
        self._dispatch_authorizations.remove(authority_key)
        try:
            payload = await self._payloads.resolve(action)
        except AuthorizedPayloadResolutionError as exc:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_unavailable",
                message="authorized media payload proof is unavailable before provider dispatch",
            ) from exc
        if payload.payload_ref != action.payload_ref or payload.payload_hash != action.payload_hash:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_binding_mismatch",
                message="resolved payload does not bind the authorized Action",
            )
        actual = "sha256:" + hashlib.sha256(payload.body.encode("utf-8")).hexdigest()
        if actual != action.payload_hash:
            raise TerminalPreDispatchFailure(
                provider=self._transport.provider,
                error_class="local_preflight_payload_hash_mismatch",
                message="resolved payload hash does not match authorized payload bytes",
            )
        return MediaProviderDispatchRequest(
            action_id=action.action_id,
            kind=action.kind,  # type: ignore[arg-type]
            provider_ref=action.target,
            payload_ref=payload.payload_ref,
            payload_hash=payload.payload_hash,
            content_type=payload.content_type,
            body=payload.body,
            idempotency_key=action.idempotency_key,
            grant_id=action.provider_media_grant.grant_id,
            grant_revision=action.provider_media_grant.grant_revision,
        )
    def _bind_result(
        self,
        *,
        action: Action,
        result: PlatformDispatchReceipt | DispatchPending | None,
        request: MediaProviderDispatchRequest,
    ) -> ProviderReceipt | DispatchPending | None:
        if result is None:
            return None
        if isinstance(result, DispatchPending):
            if (
                result.action_id != action.action_id
                or result.idempotency_key != action.idempotency_key
            ):
                raise ValueError("media provider pending result does not bind the Action")
            if result.provider != self._transport.provider:
                raise ValueError("media provider pending result provider mismatch")
            return result
        if result.idempotency_key != action.idempotency_key:
            raise ValueError("media provider receipt idempotency key does not bind the Action")
        if result.request_fingerprint != request.fingerprint:
            raise ValueError(
                "media provider receipt request fingerprint does not bind dispatched payload"
            )
        return ProviderReceipt(
            provider_receipt_id=result.provider_receipt_id,
            action_id=action.action_id,
            idempotency_key=action.idempotency_key,
            provider=self._transport.provider,
            provider_ref=result.provider_ref,
            status=result.status,
            artifact_refs=tuple(
                dict.fromkeys((*result.artifact_refs, "request:" + request.fingerprint))
            ),
            cost_actual=result.cost_actual,
            error_class=result.error_class,
            received_at=result.received_at,
            raw_payload_hash=result.raw_payload_hash,
        )
class RoutedActionExecutor(ActionExecutor):
    def __init__(
        self, *, platform: ActionExecutor, media: ActionExecutor | None = None,
        tool: ActionExecutor | None = None, perception: ActionExecutor | None = None,
    ) -> None:
        if media is None and tool is None and perception is None:
            raise ValueError("routed executor needs a non-platform route")
        self._platform, self._media, self._tool, self._perception = (
            platform,
            media,
            tool,
            perception,
        )
    def _delegate(self, action: Action) -> ActionExecutor:
        if action.kind == "read_only_tool":
            if self._tool is None:
                raise ValueError("read-only tool route is not composed")
            return self._tool
        if action.kind in {"vision", "transcription"} and action.layer == "perception_tool":
            if self._perception is None:
                raise ValueError("perception route is not composed")
            return self._perception
        if action.kind in {"media_planning", "media_render", "media_inspection", "media_repair"}:
            if self._media is None:
                raise ValueError("media provider route is not composed")
            return self._media
        return self._platform
    async def assert_dispatch_authorized(
        self, *, action: Action, projection: LedgerProjection
    ) -> None:
        checker = getattr(self._delegate(action), "assert_dispatch_authorized", None)
        if checker is not None:
            await checker(action=action, projection=projection)
    async def dispatch(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        return await self._delegate(action).dispatch(action)
    async def lookup_result(self, action: Action) -> ProviderReceipt | DispatchPending | None:
        return await self._delegate(action).lookup_result(action)
    async def verify_delivery(
        self, action: Action, *, provider_ref: str
    ) -> ProviderReceipt | None:
        verify = getattr(self._delegate(action), "verify_delivery", None)
        if not callable(verify):
            return None
        return await verify(action, provider_ref=provider_ref)
__all__ = [
    "AuthorizedPayloadReader",
    "AuthorizedPayloadResolutionError",
    "PlatformActionExecutor",
    "PlatformDispatchReceipt",
    "PlatformDispatchRequest",
    "PlatformTransport",
    "ResolvedActionPayload",
    "SUPPORTED_PLATFORM_ACTION_KINDS",
    "ProviderMediaActionExecutor",
    "RoutedActionExecutor",
    "MediaProviderDispatchRequest",
    "MediaProviderTransport",
]
