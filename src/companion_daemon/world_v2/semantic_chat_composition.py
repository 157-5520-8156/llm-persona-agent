from __future__ import annotations
from companion_daemon.world_v2.visible_review_protocols import SUPPORTED_REVIEW_VERSIONS
import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
import logging
from types import SimpleNamespace
from typing import Literal, TYPE_CHECKING
from urllib.parse import urlsplit
if TYPE_CHECKING:
    from .character_interior.life_source_review import LifeSourceReviewer
from companion_daemon.character import load_character
from companion_daemon.config import Settings
from companion_daemon.llm import (
    DeepSeekChatModel,
    GeminiNativeCharacterChatModel,
    MiniMaxCharacterChatModel,
    OpenAICompatibleChatModel,
    OpenRouterCharacterChatModel,
    ProviderCapacityGate,
    QwenChatModel,
    TokenHubCharacterChatModel,
    text_endpoint_capacity_marker_path,
)
from companion_daemon.spend_account import resolve_deepseek_api_key
from .character_interior import CharacterInterior
from .character_interior.production import compose_production_character_interior
from .character_interior.turn_store import _CharacterInteriorTurnStore
from .autobiographical_traces import format_autobiographical_trace_block
from .companion_identity import CompanionIdentityFrame
from .life_structural_review import is_structural_life_review
from .expression_draft import (
    ExpressionDraftCapabilities,
    PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES,
)
from .model_completion import ChatCompletionModel
from .model_authority_identity import (
    possible_provider_lanes,
    provider_lane_sets_are_independent,
    semantic_authority_id,
)
from .semantic_compute_router import SemanticComputeRouter
from .source_closure_lane import SourceClosureReselectionLane
from .text_turn_endpoint import (
    ChatSemanticEndpointModel,
    TextTurnEndpointController,
)
_LOG = logging.getLogger(__name__)
_FAILED_BUILD_CLEANUPS: set[asyncio.Task[None]] = set()
_CANDIDATE_INVENTORY_CONTRACT = "candidate-external-proposition-inventory.5"
_CANDIDATE_COVERAGE_CONTRACT = "candidate-external-proposition-coverage.5"
_FULL_SOURCE_REVIEW_CONTRACT = "source-closure-review.7"
_REPORT_RELATIVE_REVIEW_CONTRACT = "report-relative-entailment-adjudication.3"
_LIFE_SOURCE_REVIEW_CONTRACTS = (
    "life-development-source-closure-review.1",
    "life-development-novel-origin-review.5",
)
_INDEPENDENT_REVIEW_PROFILES = {
    "experimental_independent_v21": "21",
    "experimental_independent_v22": "22",
    "experimental_independent_v23": "23",
}
_GROUNDED_REVIEW_PROFILES = {
    "grounded_review_v24": "24",
    "grounded_review_v25": "25",
}
_INDEPENDENT_WHOLE_AUTHOR_VERSIONS = frozenset({"3", "slim", "slim2", "slim3", "slim4"})
def configured_visible_review_version(settings: Settings) -> str | None:
    return {
        "whole_v3_review_v6": "6",
        "whole_v3_review_v7": "7",
        "whole_v3_review_v8": "8",
        **_INDEPENDENT_REVIEW_PROFILES,
        **_GROUNDED_REVIEW_PROFILES,
    }.get(settings.world_v2_visible_expression_profile)
def _close_failed_construction_resources(models: list[object], finalizers: list[object]) -> None:
    for resource in finalizers:
        try:
            resource.close()
        except Exception:
            _LOG.error("failed composition could not close an evidence store")
    async def close_models() -> None:
        for model in models:
            if callable(close := getattr(model, "aclose", None)):
                try:
                    await close()
                except Exception:
                    _LOG.error("failed composition could not close an owned provider")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(close_models())
    else:
        task = loop.create_task(close_models(), name="world-v2-failed-composition-close")
        _FAILED_BUILD_CLEANUPS.add(task)
        task.add_done_callback(_FAILED_BUILD_CLEANUPS.discard)
def unavailable_life_source_authority_health() -> dict[str, object]:
    return {
        "status": "unavailable",
        "warning": True,
        "warning_reasons": ["life_source_authority.composition_unavailable"],
        "runtime_isolated": False,
        "runtime_isolation": "unavailable",
        "reviewer_model": None,
        "contracts": {
            contract: {
                "schema_installed": False,
                "parser_fail_closed": True,
                "release_qualified": False,
            }
            for contract in _LIFE_SOURCE_REVIEW_CONTRACTS
        },
        "last_transport_winner": None,
        "route_suppression": {},
        "transport_runtime": None,
    }
def _validated_test_only_provider_capture_authority(
    *,
    settings: Settings,
    authority_id: str | None,
) -> str | None:
    if authority_id is None:
        return None
    try:
        parsed = urlsplit(settings.deepseek_base_url.rstrip("/"))
        port = parsed.port
    except ValueError as exc:
        raise ValueError(
            "test-only provider capture authority requires a valid loopback DeepSeek endpoint"
        ) from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "test-only provider capture authority requires an exact IPv4 loopback DeepSeek endpoint"
        )
    expected = semantic_authority_id(
        SimpleNamespace(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model=settings.deepseek_model,
        )
    )
    if expected is None or authority_id != expected:
        raise ValueError(
            "test-only provider capture authority does not match the configured DeepSeek checkpoint"
        )
    return authority_id
def _apply_test_only_provider_capture_authority(
    model: object | None,
    authority_id: str | None,
    *,
    settings: Settings,
) -> None:
    if authority_id is None or model is None:
        return
    if (
        getattr(model, "provider", None) != "deepseek"
        or str(getattr(model, "base_url", "")).rstrip("/")
        != settings.deepseek_base_url.rstrip("/")
        or str(getattr(model, "model", "")).strip()
        != settings.deepseek_model
    ):
        raise ValueError("test-only provider capture authority requires a DeepSeek model")
    object.__setattr__(model, "semantic_authority_id", authority_id)
    object.__setattr__(model, "_test_only_capture_exact_request_identity", True)
def _model_identity(model: object | None) -> str | None:
    if model is None:
        return None
    value = str(getattr(model, "model", "")).strip()
    return value[:256] if value else type(model).__name__[:256]
def _uses_implicit_character_failover(model: object | None) -> bool:
    if model is None:
        return False
    origin = getattr(model, "authority_origin", model)
    return (
        getattr(origin, "primary", None) is not None
        and getattr(origin, "fallback", None) is not None
        and bool(getattr(origin, "implicit_failover", True))
    )
def _supports_strict_output_contract(
    model: object | None,
    contract: str,
) -> bool:
    if model is None:
        return False
    try:
        checker = getattr(model, "supports_strict_output_contract", None)
        return callable(checker) and checker(contract) is True
    except Exception:
        return False
def _installs_strict_output_contract(
    model: object | None,
    contract: str,
) -> bool:
    if model is None:
        return False
    checker = getattr(model, "installs_strict_output_contract", None)
    try:
        if callable(checker):
            return checker(contract) is True
        primary = getattr(model, "primary", None)
        secondary = getattr(model, "secondary", None)
        if primary is not None and secondary is not None:
            return _installs_strict_output_contract(
                primary,
                contract,
            ) and _installs_strict_output_contract(secondary, contract)
    except Exception:
        return False
    return False
@dataclass(frozen=True, slots=True)
class ProactiveSourceAuthorityDeployment:
    status: Literal["ready", "correlated_guard", "fact_effects_fail_closed"]
    author_model: str
    reviewer_model: str | None
    candidate_inventory_model: str | None
    requested_candidate_inventory_model: str | None = None
    inventory_capability_evidence: object | None = None
    inventory_route_evidence: tuple[object, ...] = ()
    inventory_runtime_model: object | None = None
    visible_source_review_runtime_model: object | None = None
    inventory_call_timeout_seconds: float | None = None
    warning_reasons: tuple[str, ...] = ()
    source_review_authority: object | None = None
    ordinary_candidate_review_capability: tuple[bool, bool, bool] = (
        False,
        False,
        False,
    )
    recovery_candidate_review_capability: tuple[bool, bool, bool] = (
        False,
        False,
        False,
    )
    reselection_candidate_review_capability: tuple[bool, bool, bool] = (
        False,
        False,
        False,
    )
    inventory_transport_routes: tuple[str, ...] = ()
    @property
    def independent_reviewer(self) -> bool:
        return self.status == "ready" and _supports_strict_output_contract(
            self.visible_source_review_runtime_model,
            "visible-beat-source-verdict.1",
        )
    def health_snapshot(self) -> dict[str, object]:
        def capability_snapshot(
            value: tuple[bool, bool, bool],
        ) -> dict[str, bool]:
            inventory_v5, coverage_v5, roles_independent = value
            return {
                "inventory_v5": inventory_v5,
                "coverage_v5": coverage_v5,
                "roles_independent": roles_independent,
            }
        runtime_reader = getattr(
            self.inventory_runtime_model,
            "strict_output_runtime_snapshot",
            None,
        )
        inventory_runtime = (
            runtime_reader()
            if callable(runtime_reader)
            else {
                "status": "unavailable",
                "successful_calls": 0,
                "failed_calls": 0,
                "last_checked_at": None,
                "last_failure_code": None,
            }
        )
        selective_reader = getattr(
            self.visible_source_review_runtime_model,
            "health_snapshot",
            None,
        )
        compact_guard_installed = _supports_strict_output_contract(
            self.visible_source_review_runtime_model,
            "visible-beat-source-verdict.1",
        )
        selective_runtime = (
            selective_reader()
            if callable(selective_reader)
            else None
        )
        warning_reasons = list(self.warning_reasons)
        if (
            not compact_guard_installed
            and self.status != "fact_effects_fail_closed"
        ):
            warning_reasons.append("visible_source_review.compact_guard_unavailable")
        runtime_status = str(inventory_runtime.get("status") or "unavailable")
        if runtime_status == "qualified_unprobed":
            warning_reasons.append("source_inventory.qualified_unprobed")
        elif runtime_status == "degraded":
            warning_reasons.append("source_inventory.full_source_closure_fallback_active")
        elif runtime_status == "runtime_failed":
            warning_reasons.append("source_inventory.runtime_failed")
        warning_reasons = list(dict.fromkeys(warning_reasons))
        redundancy_state = (
            "redundant"
            if self.source_review_authority is not None
            else "single_lane"
            if self.status == "ready"
            else "unavailable"
        )
        inventory_provider_count = len(
            {
                str(getattr(evidence, "provider", "")).casefold()
                for evidence in self.inventory_route_evidence
                if getattr(evidence, "provider", None)
            }
        )
        inventory_qualification_state = "unavailable"
        active_source_review_protocol = "unavailable"
        visible_review_strategy = "unavailable"
        if compact_guard_installed:
            relation = (
                selective_runtime.get("semantic_authority_relation")
                if selective_runtime is not None
                else "correlated_same_checkpoint"
                if self.status == "correlated_guard"
                else "independent"
            )
            visible_review_strategy = "visible_beat_verdict"
            active_source_review_protocol = "visible_beat_source_verdict.1"
            if relation == "correlated_same_checkpoint":
                redundancy_state = "single_active_correlated_lane"
                warning_reasons.append(
                    "source_review_authority.correlated_same_checkpoint"
                )
        else:
            redundancy_state = "unavailable"
        reported_status = (
            self.status if compact_guard_installed else "fact_effects_fail_closed"
        )
        return {
            "status": reported_status,
            "warning": bool(warning_reasons),
            "warning_reasons": warning_reasons,
            "independent_reviewer": self.independent_reviewer,
            "fact_effects_available": compact_guard_installed
            and self.status in {"ready", "correlated_guard"},
            "source_guard_relation": (
                "independent"
                if compact_guard_installed and self.status == "ready"
                else "correlated_same_checkpoint"
                if compact_guard_installed and self.status == "correlated_guard"
                else "unavailable"
            ),
            "subjective_expression_available": True,
            "author_model": self.author_model,
            "reviewer_model": self.reviewer_model,
            "candidate_inventory_model": self.candidate_inventory_model,
            "requested_candidate_inventory_model": (self.requested_candidate_inventory_model),
            "inventory_capability_evidence": (
                self.inventory_capability_evidence.health_snapshot()
                if self.inventory_capability_evidence is not None
                and hasattr(self.inventory_capability_evidence, "health_snapshot")
                else None
            ),
            "inventory_runtime": inventory_runtime,
            "inventory_call_timeout_seconds": self.inventory_call_timeout_seconds,
            "visible_review_strategy": visible_review_strategy,
            "inventory_qualification_state": inventory_qualification_state,
            "active_source_review_protocol": active_source_review_protocol,
            "source_review_qualification_transition": (
                f"{inventory_qualification_state} -> {active_source_review_protocol}"
            ),
            "selective_source_review": {
                "enabled": compact_guard_installed,
                "runtime": selective_runtime,
            },
            "candidate_review_capabilities": {
                "ordinary": capability_snapshot(self.ordinary_candidate_review_capability),
                "recovery": capability_snapshot(self.recovery_candidate_review_capability),
                "reselection": capability_snapshot(self.reselection_candidate_review_capability),
            },
            "inventory_transport": {
                "route_count": len(self.inventory_transport_routes),
                "routes": self.inventory_transport_routes,
                "single_transport": len(self.inventory_transport_routes) == 1,
                "provider_count": inventory_provider_count,
                "single_provider": (
                    bool(self.inventory_route_evidence) and inventory_provider_count == 1
                ),
                "capability_evidence": [
                    evidence.health_snapshot()
                    for evidence in self.inventory_route_evidence
                    if hasattr(evidence, "health_snapshot")
                ],
                "attempt_timeout_seconds": getattr(
                    self.inventory_runtime_model,
                    "inventory_attempt_timeout_seconds",
                    None,
                ),
                "secondary_reserved_seconds": getattr(
                    self.inventory_runtime_model,
                    "inventory_secondary_reserved_seconds",
                    None,
                ),
            },
            "redundancy_state": redundancy_state,
            "source_review_authority": (
                self.source_review_authority.health_snapshot()
                if self.source_review_authority is not None
                and hasattr(self.source_review_authority, "health_snapshot")
                else None
            ),
        }
@dataclass(slots=True)
class SemanticChatComposition:
    world_support_model: ChatCompletionModel
    character_author_model_id: str
    expression_episode_observer_model: ChatCompletionModel | None
    source_closure_model: ChatCompletionModel | None
    recovery_source_closure_model: ChatCompletionModel | None
    source_closure_reselection_lane: SourceClosureReselectionLane | None
    proactive_source_closure_model: ChatCompletionModel | None
    life_source_closure_model: ChatCompletionModel | None
    life_source_runtime_isolation: str
    known_source_inventory: ChatCompletionModel | None
    proactive_source_authority: ProactiveSourceAuthorityDeployment
    character_interior: CharacterInterior
    router: SemanticComputeRouter
    identity_frame: CompanionIdentityFrame
    local_provider_capacity: ProviderCapacityGate | None
    text_endpoint_controller: TextTurnEndpointController | None
    text_shadow_observer: object | None = None
    _owned_models: tuple[object, ...] = ()
    _owned_closeables: tuple[object, ...] = ()
    _owned_task_owners: tuple[object, ...] = ()
    _close_task: asyncio.Task[None] | None = None
    _deferred_model_close_task: asyncio.Task[None] | None = None
    _models_closed: bool = False
    _owned_finalizers: tuple[object, ...] = ()
    def proactive_source_authority_health(self) -> dict[str, object]:
        return self.proactive_source_authority.health_snapshot()
    def character_interior_health(self) -> dict[str, object]:
        value = self.character_interior.runtime_health()
        ledger = getattr(self.world_support_model, 'token_ledger', None)
        if ledger is not None:
            value = {**value, 'background_compute': {
                'provider': self.world_support_model.provider,
                'model': self.world_support_model.model,
                'usage': ledger.snapshot(),
            }}
        if self.text_shadow_observer is not None:
            value = {**value, "ordinary_text_review": self.text_shadow_observer.health_snapshot()}
        return value
    def life_source_authority_health(self) -> dict[str, object]:
        reviewer = self.life_source_closure_model
        contracts = {
            contract: {
                "schema_installed": _installs_strict_output_contract(
                    reviewer,
                    contract,
                ),
                "parser_fail_closed": True,
                "release_qualified": _supports_strict_output_contract(
                    reviewer,
                    contract,
                ),
            }
            for contract in _LIFE_SOURCE_REVIEW_CONTRACTS
        }
        runtime_isolation = self.life_source_runtime_isolation
        runtime_isolated = runtime_isolation in {
            "verified_fork",
            "dedicated_life_only",
        }
        transport_runtime: dict[str, object] | None = None
        health_reader = getattr(reviewer, "health_snapshot", None)
        if callable(health_reader):
            try:
                raw_health = health_reader()
                if isinstance(raw_health, dict):
                    transport_runtime = dict(raw_health)
            except Exception:
                _LOG.warning("Life source-review health snapshot failed", exc_info=True)
        route_suppression: object = {}
        last_transport_winner: dict[str, object] | None = None
        if transport_runtime is not None:
            raw_suppression = transport_runtime.get("route_suppression")
            if isinstance(raw_suppression, dict):
                route_suppression = raw_suppression
            winner_lane = transport_runtime.get("last_winner_lane")
            lane_models = transport_runtime.get("lane_models")
            lane_providers = transport_runtime.get("lane_providers")
            if isinstance(winner_lane, str) and winner_lane:
                last_transport_winner = {
                    "lane": winner_lane,
                    "model": (
                        lane_models.get(winner_lane) if isinstance(lane_models, dict) else None
                    ),
                    "provider": (
                        lane_providers.get(winner_lane)
                        if isinstance(lane_providers, dict)
                        else None
                    ),
                }
        all_qualified = all(
            bool(contract_health["release_qualified"]) for contract_health in contracts.values()
        )
        warning_reasons: list[str] = []
        if reviewer is None:
            status = "unavailable"
            warning_reasons.append("life_source_authority.reviewer_unavailable")
        elif runtime_isolation == "structural":
            status = "structural"
        elif runtime_isolation == "caller_provided_distinct_unverified":
            status = (
                "operational_isolation_unverified" if all_qualified else "operational_unqualified"
            )
            warning_reasons.append("life_source_authority.runtime_isolation_unverified")
            if not all_qualified:
                warning_reasons.append("life_source_authority.release_qualification_unavailable")
        elif not runtime_isolated:
            status = "unsafe_shared_runtime"
            warning_reasons.append("life_source_authority.runtime_not_isolated")
        elif not all_qualified:
            status = "operational_unqualified"
            warning_reasons.append("life_source_authority.release_qualification_unavailable")
        else:
            status = "ready"
        return {
            "status": status,
            "warning": bool(warning_reasons),
            "warning_reasons": warning_reasons,
            "runtime_isolated": runtime_isolated,
            "runtime_isolation": runtime_isolation,
            "reviewer_model": _model_identity(reviewer),
            "contracts": contracts,
            "last_transport_winner": last_transport_winner,
            "route_suppression": route_suppression,
            "transport_runtime": transport_runtime,
        }
    async def aclose(self) -> None:
        close_task = self._close_task
        if close_task is None:
            close_task = asyncio.create_task(
                self._aclose_owned(),
                name="world-v2-semantic-chat-close",
            )
            self._close_task = close_task
        await asyncio.shield(close_task)
    async def _aclose_owned(self) -> None:
        close_results = await asyncio.gather(
            *(
                close()
                for owner in (
                    *self._owned_closeables,
                    *self._owned_task_owners,
                )
                if callable(close := getattr(owner, "aclose", None))
            ),
            return_exceptions=True,
        )
        waiters = tuple(
            waiter()
            for owner in self._owned_task_owners
            if getattr(owner, "shutdown_pending_task_count", 0) > 0
            if callable(waiter := getattr(owner, "wait_for_shutdown_quiescence", None))
        )
        if waiters:
            deferred = asyncio.create_task(
                self._close_models_after_quiescence(waiters),
                name="world-v2-semantic-chat-deferred-model-close",
            )
            self._deferred_model_close_task = deferred
            deferred.add_done_callback(self._observe_deferred_model_close)
        else:
            await self._close_owned_models()
        for result in close_results:
            if isinstance(result, BaseException):
                raise result
    async def _close_models_after_quiescence(
        self,
        waiters: tuple[Awaitable[None], ...],
    ) -> None:
        await asyncio.gather(*waiters)
        await self._close_owned_models()
    async def _close_owned_models(self) -> None:
        if self._models_closed:
            return
        failures: list[BaseException] = []
        try:
            for model in self._owned_models:
                close = getattr(model, "aclose", None)
                if callable(close):
                    try:
                        await close()
                    except BaseException as exc:
                        failures.append(exc)
        finally:
            for resource in self._owned_finalizers:
                try:
                    resource.close()
                except BaseException as exc:
                    failures.append(exc)
            self._models_closed = True
        if failures:
            raise failures[0]
    @staticmethod
    def _observe_deferred_model_close(task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()
    @property
    def shutdown_pending_task_count(self) -> int:
        deferred = self._deferred_model_close_task
        if deferred is None or deferred.done():
            return 0
        owner_count = sum(
            int(getattr(owner, "shutdown_pending_task_count", 0))
            for owner in self._owned_task_owners
        )
        return max(1, owner_count)
    async def wait_for_shutdown_quiescence(self) -> None:
        close_task = self._close_task
        if close_task is not None:
            await asyncio.shield(close_task)
        deferred = self._deferred_model_close_task
        if deferred is not None:
            await asyncio.shield(deferred)
def build_semantic_chat_composition(
    *,
    settings: Settings,
    flash_model: ChatCompletionModel | None = None,
    thinking_model: ChatCompletionModel | None = None,
    world_support_model: ChatCompletionModel | None = None,
    source_closure_model: ChatCompletionModel | None = None,
    visible_source_review_required: bool = False,
    visible_author_tool_version: str = "1",
    visible_author_schema_references: bool = False,
    visible_author_evidence_first_schema: bool = False,
    visible_source_review_version: str = "1",
    life_source_closure_model: ChatCompletionModel | None = None,
    life_source_reviewer: LifeSourceReviewer | None = None,
    life_review_world_id: str | None = None,
    expression_episode_observer_model: ChatCompletionModel | None = None,
    model_id_prefix: str,
    expression_capabilities: ExpressionDraftCapabilities = (
        PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES
    ),
    usage_observer: object | None = None,
    character_interior_turn_store: _CharacterInteriorTurnStore | None = None,
    character_interior_turn_owner_id: str = "character-interior:production",
    test_only_provider_capture_authority_id: str | None = None,
    **_unused: object,
) -> SemanticChatComposition:
    if not model_id_prefix:
        raise ValueError("semantic chat composition requires a model id prefix")
    separate_background = settings.world_v2_background_provider != 'deepseek'
    if separate_background:
        if not (settings.world_v2_background_api_key or '').strip():
            raise ValueError('configured background requires WORLD_V2_BACKGROUND_API_KEY')
        if not settings.world_v2_background_model.strip():
            raise ValueError('configured background requires a nonempty model')
        endpoint = urlsplit(settings.world_v2_background_base_url)
        if endpoint.scheme not in {'http', 'https'} or not endpoint.hostname:
            raise ValueError('configured background requires an HTTP endpoint')
        if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ValueError('configured background endpoint cannot embed credentials or query')
        if world_support_model is not None:
            raise ValueError('configured configured background conflicts with injected world support')
    if type(visible_source_review_version) is not str or visible_source_review_version not in SUPPORTED_REVIEW_VERSIONS:
        raise ValueError("unsupported visible source review version")
    if settings.world_v2_native_slim_core and visible_author_tool_version != "slim":
        raise ValueError("native slim core requires the explicit slim author transport")
    from .visible_independent_review_configuration import (
        GroundedVisibleReviewer, IndependentVisibleReviewer,
        validate_independent_reviewer_configuration,
    )
    configured_version = configured_visible_review_version(settings)
    independent_profile = settings.world_v2_visible_expression_profile in _INDEPENDENT_REVIEW_PROFILES
    grounded_profile = settings.world_v2_visible_expression_profile in _GROUNDED_REVIEW_PROFILES
    if settings.world_v2_ordinary_text_review_mode == "sampled" and (
        not grounded_profile or visible_source_review_version != "25" or not life_review_world_id
    ):
        raise ValueError("sampled text requires explicit v25 profile and world identity")
    auto_independent_review = independent_profile and flash_model is None and source_closure_model is None
    auto_grounded_review = grounded_profile and flash_model is None and source_closure_model is None
    if independent_profile and (
        not visible_source_review_required or visible_source_review_version != configured_version
        or visible_author_tool_version not in _INDEPENDENT_WHOLE_AUTHOR_VERSIONS
    ):
        raise ValueError("experimental independent profile requires its fixed whole author/review versions")
    if grounded_profile and (
        not visible_source_review_required or visible_source_review_version != configured_version
        or visible_author_tool_version not in _INDEPENDENT_WHOLE_AUTHOR_VERSIONS
    ):
        raise ValueError("grounded review profile requires its fixed whole author/review versions")
    if not (auto_independent_review or auto_grounded_review):
        validate_independent_reviewer_configuration(source_closure_model, visible_source_review_version)
    if settings.world_v2_life_candidate_review_enabled and life_source_reviewer is None and flash_model is not None:
        raise ValueError("caller-supplied character requires an explicit Life candidate reviewer")
    if settings.world_v2_life_candidate_review_enabled and life_source_reviewer is None and not life_review_world_id:
        raise ValueError("Life candidate reviewer requires the host's explicit world identity")
    if (independent_profile or grounded_profile) and not settings.world_v2_visible_source_review_model.strip():
        raise ValueError("visible source reviewer model must be nonempty")
    if settings.world_v2_life_candidate_review_enabled and not settings.world_v2_life_candidate_review_model.strip():
        raise ValueError("Life candidate reviewer model must be nonempty")
    if visible_source_review_version != "1" and visible_source_review_required is not True:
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
    if expression_capabilities.private_turn_state_mode != "required":
        raise ValueError(
            "production expression requires a final PrivateTurnState; "
            "legacy_optional is historical replay/test only"
        )
    effective_deepseek_key = resolve_deepseek_api_key(
        database_path=settings.database_path,
        production_key=settings.deepseek_api_key,
        debug_key=settings.deepseek_debug_api_key,
    )
    use_qwen_character = settings.world_v2_character_provider == "qwen"
    use_openrouter_character = settings.world_v2_character_provider == "openrouter"
    use_tokenhub_character = settings.world_v2_character_provider == "tokenhub"
    use_minimax_character = settings.world_v2_character_provider == "minimax"
    use_gemini_character = settings.world_v2_character_provider == "gemini"
    effective_qwen_key = (settings.qwen_api_key or "").strip() if use_qwen_character else ""
    effective_openrouter_key = (
        (settings.openrouter_api_key or "").strip() if use_openrouter_character else ""
    )
    effective_tokenhub_key = (
        (settings.tokenhub_api_key or "").strip() if use_tokenhub_character else ""
    )
    effective_minimax_key = (
        (settings.minimax_api_key or "").strip() if use_minimax_character else ""
    )
    effective_gemini_key = (
        (settings.gemini_api_key or "").strip() if use_gemini_character else ""
    )
    if flash_model is None:
        if use_qwen_character:
            if not effective_qwen_key:
                raise ValueError(
                    "configured qwen character provider requires QWEN_API_KEY"
                )
            if not settings.world_v2_character_model.strip():
                raise ValueError(
                    "configured qwen character provider requires WORLD_V2_CHARACTER_MODEL"
                )
            qwen_ep = urlsplit(settings.qwen_base_url)
            if qwen_ep.scheme not in {"http", "https"} or not qwen_ep.hostname:
                raise ValueError("configured qwen character provider requires an HTTP endpoint")
            if qwen_ep.username or qwen_ep.password or qwen_ep.query or qwen_ep.fragment:
                raise ValueError("configured qwen endpoint cannot embed credentials or query")
        elif use_openrouter_character:
            if not effective_openrouter_key:
                raise ValueError(
                    "configured openrouter character provider requires OPENROUTER_API_KEY"
                )
            if not settings.world_v2_character_model.strip():
                raise ValueError(
                    "configured openrouter character provider requires WORLD_V2_CHARACTER_MODEL"
                )
            or_ep = urlsplit(settings.openrouter_base_url)
            if or_ep.scheme not in {"http", "https"} or not or_ep.hostname:
                raise ValueError("configured openrouter character provider requires an HTTP endpoint")
            if or_ep.username or or_ep.password or or_ep.query or or_ep.fragment:
                raise ValueError("configured openrouter endpoint cannot embed credentials or query")
        elif use_tokenhub_character:
            if not effective_tokenhub_key:
                raise ValueError(
                    "configured tokenhub character provider requires TOKENHUB_API_KEY"
                )
            if not settings.world_v2_character_model.strip():
                raise ValueError(
                    "configured tokenhub character provider requires WORLD_V2_CHARACTER_MODEL"
                )
            th_ep = urlsplit(settings.tokenhub_base_url)
            if th_ep.scheme not in {"http", "https"} or not th_ep.hostname:
                raise ValueError("configured tokenhub character provider requires an HTTP endpoint")
            if th_ep.username or th_ep.password or th_ep.query or th_ep.fragment:
                raise ValueError("configured tokenhub endpoint cannot embed credentials or query")
        elif use_minimax_character:
            if not effective_minimax_key:
                raise ValueError(
                    "configured minimax character provider requires MINIMAX_API_KEY"
                )
            if not settings.world_v2_character_model.strip():
                raise ValueError(
                    "configured minimax character provider requires WORLD_V2_CHARACTER_MODEL"
                )
            mm_ep = urlsplit(settings.minimax_base_url)
            if mm_ep.scheme not in {"http", "https"} or not mm_ep.hostname:
                raise ValueError("configured minimax character provider requires an HTTP endpoint")
            if mm_ep.username or mm_ep.password or mm_ep.query or mm_ep.fragment:
                raise ValueError("configured minimax endpoint cannot embed credentials or query")
        elif use_gemini_character:
            if not effective_gemini_key:
                raise ValueError(
                    "configured gemini character provider requires GEMINI_API_KEY"
                )
            if not settings.world_v2_character_model.strip():
                raise ValueError(
                    "configured gemini character provider requires WORLD_V2_CHARACTER_MODEL"
                )
            gm_ep = urlsplit(settings.gemini_base_url)
            if gm_ep.scheme not in {"http", "https"} or not gm_ep.hostname:
                raise ValueError("configured gemini character provider requires an HTTP endpoint")
            if gm_ep.username or gm_ep.password or gm_ep.query or gm_ep.fragment:
                raise ValueError("configured gemini endpoint cannot embed credentials or query")
        elif not effective_deepseek_key:
            raise ValueError(
                "production CharacterInterior requires an explicit character model "
                "or DEEPSEEK_API_KEY; fixture prose cannot be installed implicitly"
            )
    if (auto_grounded_review or auto_independent_review) and not effective_deepseek_key:
        raise ValueError(
            "visible source reviewer requires DEEPSEEK_API_KEY when auto-composed"
        )
    if any(_uses_implicit_character_failover(model) for model in (flash_model, thinking_model)):
        raise ValueError(
            "CharacterInterior cannot install an implicit backup character author; "
            "provider failure must enter its durable technical-failure lifecycle"
        )
    test_only_provider_capture_authority_id = (
        _validated_test_only_provider_capture_authority(
            settings=settings,
            authority_id=test_only_provider_capture_authority_id,
        )
    )
    if test_only_provider_capture_authority_id is not None and (
        flash_model is not None or thinking_model is not None
    ):
        raise ValueError(
            "test-only provider capture authority cannot be combined with caller-supplied "
            "character models"
        )
    if (
        test_only_provider_capture_authority_id is not None
        and settings.deepseek_character_thinking_enabled
        and settings.deepseek_character_thinking_model != settings.deepseek_model
    ):
        raise ValueError(
            "test-only provider capture authority requires the thinking character route "
            "to use the configured DeepSeek checkpoint"
        )
    owned: list[object] = []
    owned_finalizers: list[object] = []
    owned_closeables: list[object] = []
    owned_task_owners: list[object] = []
    if character_interior_turn_store is not None:
        owned_closeables.append(character_interior_turn_store)
    auto_flash = flash_model is None
    if flash_model is None:
        if use_qwen_character:
            provider_flash: ChatCompletionModel = QwenChatModel(
                api_key=effective_qwen_key,
                base_url=settings.qwen_base_url,
                model=settings.world_v2_character_model.strip(),
                max_completion_tokens=4_096,
                presence_penalty=settings.world_v2_qwen_presence_penalty,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        elif use_openrouter_character:
            provider_only = tuple(
                p.strip()
                for p in (settings.world_v2_character_openrouter_provider_only or "").split(",")
                if p.strip()
            )
            req_carrier = settings.world_v2_character_tool_result_carrier
            or_model_lower = settings.world_v2_character_model.strip().lower()
            resolved_carrier = (
                "json_object"
                if (
                    req_carrier == "auto"
                    and (
                        any(p.lower() in {"baidu", "tencent"} for p in provider_only)
                        or "hy4" in or_model_lower
                        or "minimax" in or_model_lower
                        or "gemini" in or_model_lower
                    )
                )
                else ("native" if req_carrier == "auto" else req_carrier)
            )
            provider_flash = OpenRouterCharacterChatModel(
                api_key=effective_openrouter_key,
                base_url=settings.openrouter_base_url,
                model=settings.world_v2_character_model.strip(),
                provider_only=provider_only,
                allow_fallbacks=False,
                tool_result_carrier=resolved_carrier,
                reasoning_effort=settings.world_v2_character_reasoning_effort,
                max_completion_tokens=4_096,
                proxy_url=settings.openai_proxy_url,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        elif use_tokenhub_character:
            req_carrier = settings.world_v2_character_tool_result_carrier
            th_model_lower = settings.world_v2_character_model.strip().lower()
            resolved_carrier = (
                "json_object"
                if (req_carrier == "auto" and "hy4" in th_model_lower)
                else ("native" if req_carrier == "auto" else req_carrier)
            )
            provider_flash = TokenHubCharacterChatModel(
                api_key=effective_tokenhub_key,
                base_url=settings.tokenhub_base_url,
                model=settings.world_v2_character_model.strip(),
                tool_result_carrier=resolved_carrier,
                max_completion_tokens=4_096,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        elif use_minimax_character:
            req_carrier = settings.world_v2_character_tool_result_carrier
            resolved_carrier = "native" if req_carrier == "auto" else req_carrier
            provider_flash = MiniMaxCharacterChatModel(
                api_key=effective_minimax_key,
                base_url=settings.minimax_base_url,
                model=settings.world_v2_character_model.strip(),
                tool_result_carrier=resolved_carrier,
                reasoning_effort=settings.world_v2_character_reasoning_effort,
                max_completion_tokens=4_096,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        elif use_gemini_character:
            req_carrier = settings.world_v2_character_tool_result_carrier
            resolved_carrier = "json_object" if req_carrier == "auto" else req_carrier
            provider_flash = GeminiNativeCharacterChatModel(
                api_key=effective_gemini_key,
                base_url=settings.gemini_base_url,
                model=settings.world_v2_character_model.strip(),
                tool_result_carrier=resolved_carrier,
                reasoning_effort=settings.world_v2_character_reasoning_effort,
                max_completion_tokens=4_096,
                proxy_url=settings.openai_proxy_url,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        elif effective_deepseek_key:
            provider_flash = DeepSeekChatModel(
                api_key=effective_deepseek_key,
                base_url=settings.deepseek_base_url,
                model=settings.deepseek_model,
                thinking_enabled=False,
                max_completion_tokens=4_096,
                usage_observer=usage_observer,
            )
            flash_model = provider_flash
            owned.append(provider_flash)
        else:  # pragma: no cover - guarded above, kept for type narrowing
            raise RuntimeError("character author is unavailable")
    if (
        thinking_model is None
        and auto_flash
        and not use_qwen_character
        and not use_openrouter_character
        and not use_tokenhub_character
        and not use_minimax_character
        and not use_gemini_character
        and effective_deepseek_key
        and settings.deepseek_character_thinking_enabled
    ):
        provider_thinking = DeepSeekChatModel(
            api_key=effective_deepseek_key,
            base_url=settings.deepseek_base_url,
            model=settings.deepseek_character_thinking_model,
            thinking_enabled=True,
            reasoning_effort=settings.deepseek_character_thinking_reasoning_effort,
            usage_observer=usage_observer,
        )
        thinking_model = provider_thinking
        owned.append(provider_thinking)
    _apply_test_only_provider_capture_authority(
        flash_model,
        test_only_provider_capture_authority_id,
        settings=settings,
    )
    _apply_test_only_provider_capture_authority(
        thinking_model,
        test_only_provider_capture_authority_id,
        settings=settings,
    )
    local_endpoint_model: ChatCompletionModel | None = None
    local_provider_capacity: ProviderCapacityGate | None = None
    if settings.world_v2_text_endpoint_enabled:
        local_provider_capacity = ProviderCapacityGate(
            marker_path=text_endpoint_capacity_marker_path(),
        )
        local_endpoint_model = OpenAICompatibleChatModel(
            api_key=settings.world_v2_text_endpoint_api_key,
            base_url=settings.world_v2_text_endpoint_base_url,
            model=settings.world_v2_text_endpoint_model,
            reasoning_effort="none",
            max_completion_tokens=96,
            capacity_gate=local_provider_capacity,
        )
        owned.append(local_endpoint_model)
    character = load_character(str(settings.character_path))
    aliases_raw = character.identity.get("nicknames", ())
    aliases = (
        tuple(str(item) for item in aliases_raw if str(item).strip())
        if isinstance(aliases_raw, list)
        else ()
    )
    identity_frame = CompanionIdentityFrame(
        companion_name=character.name,
        companion_aliases=aliases,
        counterpart_name=settings.primary_user_id,
        stable_identity_facts=tuple(character.canonical_facts),
        shared_history_facts=tuple(character.shared_history_facts),
        counterpart_history_facts=tuple(character.counterpart_history_facts),
        personality_frame=character.personality,
        values=tuple(character.values),
        speech_frame=character.speech,
        speech_examples=tuple(character.speech_examples),
        style_rules=tuple(character.style_rules),
        boundaries=tuple(character.boundaries),
        base_prompt=character.base_prompt,
        appearance=character.appearance,
        background=character.background,
        daily_life=tuple(character.daily_life),
        first_message=character.first_message,
        autobiographical_timeline=(
            format_autobiographical_trace_block()
            if character.name == "沈知栀"
            else None
        ),
    )
    del _unused
    try:
        if auto_grounded_review:
            reviewer_model = DeepSeekChatModel(
                api_key=effective_deepseek_key,
                base_url=settings.deepseek_base_url,
                model=settings.world_v2_visible_source_review_model,
                thinking_enabled=False,
                max_completion_tokens=4096,
                usage_observer=usage_observer,
            )
            owned.append(reviewer_model)
            source_closure_model = GroundedVisibleReviewer(source_model=reviewer_model)
        if auto_independent_review:
            def review_provider(model: str) -> DeepSeekChatModel:
                provider = DeepSeekChatModel(
                    api_key=effective_deepseek_key,
                    base_url=settings.deepseek_base_url,
                    model=model,
                    thinking_enabled=False,
                    max_completion_tokens=4096,
                    usage_observer=usage_observer,
                )
                owned.append(provider)
                return provider
            source_closure_model = IndependentVisibleReviewer(
                meaning_models=(review_provider("deepseek-v4-pro"), review_provider("deepseek-v4-flash")),
                source_model=review_provider(settings.world_v2_visible_source_review_model),
                source_response_mode="json_object", scope_permission_context=True,
            )
        validate_independent_reviewer_configuration(source_closure_model, visible_source_review_version)
        if (
            visible_source_review_required
            and settings.world_v2_visible_expression_profile in {"whole_v3_review_v6", "whole_v3_review_v7", "whole_v3_review_v8"}
            and auto_flash
            and source_closure_model is None
        ):
            source_closure_model = DeepSeekChatModel(
                api_key=effective_deepseek_key,
                base_url=settings.deepseek_base_url,
                model=settings.deepseek_model,
                thinking_enabled=False,
                max_completion_tokens=4096,
                usage_observer=usage_observer,
            )
            owned.append(source_closure_model)
        if visible_source_review_required and not callable(getattr(source_closure_model, "complete_json_with_usage", None)):
            raise ValueError("required whole-candidate source reviewer is not configured")
    except BaseException:
        _close_failed_construction_resources(owned, owned_finalizers)
        raise
    background_model = world_support_model
    configured_background_model = None
    if separate_background:
        from companion_daemon.subscription_usage import (
            BackgroundGLMModel, SubscriptionAnthropicModel, SubscriptionTokenLedger,
        )
        try:
            subscription_ledger = SubscriptionTokenLedger(
                str(settings.database_path) + '.subscription.sqlite',
                five_hour_tokens=settings.world_v2_background_tokens_5h,
                weekly_tokens=settings.world_v2_background_tokens_7d,
            )
            def new_background_model():
                is_glm = settings.world_v2_background_provider == 'glm'
                adapter = BackgroundGLMModel if is_glm else SubscriptionAnthropicModel
                wire_options = ({'reasoning_effort': settings.world_v2_background_reasoning_effort,
                                 'tool_result_carrier': settings.world_v2_background_tool_result_carrier}
                                if is_glm else {'tool_result_carrier': settings.world_v2_background_tool_result_carrier})
                provider = adapter(
                    settings.world_v2_background_api_key,
                    settings.world_v2_background_base_url,
                    settings.world_v2_background_model,
                    token_ledger=subscription_ledger,
                    timeout_seconds=settings.world_v2_background_timeout_seconds,
                    max_completion_tokens=settings.world_v2_background_output_tokens,
                    **wire_options,
                )
                owned.append(provider)
                return provider
            configured_background_model = new_background_model()
            background_model = configured_background_model
        except BaseException:
            _close_failed_construction_resources(owned, owned_finalizers)
            raise
    if (
        background_model is None
        and auto_flash
        and effective_deepseek_key
        and isinstance(flash_model, DeepSeekChatModel)
    ):
        background_model = DeepSeekChatModel(
            api_key=effective_deepseek_key,
            base_url=settings.deepseek_base_url,
            model=settings.deepseek_model,
            thinking_enabled=False,
            max_completion_tokens=8_192,
            usage_observer=usage_observer,
        )
        _apply_test_only_provider_capture_authority(
            background_model,
            test_only_provider_capture_authority_id,
            settings=settings,
        )
        owned.append(background_model)
    if background_model is None:
        background_model = flash_model
    proactive_source_authority = ProactiveSourceAuthorityDeployment(
        status="fact_effects_fail_closed",
        author_model=_model_identity(getattr(flash_model, "primary", flash_model)) or "unknown",
        reviewer_model=None,
        candidate_inventory_model=None,
        warning_reasons=("one_shot.model_review_lanes_removed",),
    )
    try:
        if settings.world_v2_life_candidate_review_enabled and life_source_reviewer is None:
            from .character_interior.life_source_review import LifeSourceReviewer
            from .life_content_store import SQLiteImmutableLifeContentStore
            life_review_model = new_background_model() if separate_background else DeepSeekChatModel(
                api_key=effective_deepseek_key,
                base_url=settings.deepseek_base_url,
                model=settings.world_v2_life_candidate_review_model,
                thinking_enabled=False, max_completion_tokens=8192,
                usage_observer=usage_observer,
            )
            if not separate_background:
                owned.append(life_review_model)
            evidence_store = SQLiteImmutableLifeContentStore(
                path=str(settings.database_path), world_id=life_review_world_id,
            )
            owned_finalizers.append(evidence_store)
            life_source_reviewer = LifeSourceReviewer(
                model=life_review_model, evidence_store=evidence_store,
                timeout_seconds=settings.world_v2_background_timeout_seconds if separate_background else 22.0,
            )
        import os
        text_shadow_observer = None
        if (
            settings.world_v2_ordinary_text_review_mode == "sampled"
            and os.environ.get("WORLD_V2_ORDINARY_TEXT_OBSERVATION_MODE", "").strip().lower() != "off"
        ):
            from .text_shadow_observer import TextShadowObserver
            text_shadow_observer = TextShadowObserver(
                database=settings.database_path, world_id=life_review_world_id,
                model=configured_background_model or source_closure_model.source_model,
                sample_every=settings.world_v2_text_review_sample_every,
                timeout_seconds=settings.world_v2_background_timeout_seconds if separate_background else 30,
            )
            owned_closeables.append(text_shadow_observer)
        character_interior = compose_production_character_interior(
            flash_model=flash_model,
            character_temperature=settings.world_v2_character_temperature,
            ordinary_text_review_mode=settings.world_v2_ordinary_text_review_mode,
            text_shadow_observer=text_shadow_observer,
            thinking_model=thinking_model,
            whole_candidate_mode=visible_source_review_required,
            visible_source_review_model=source_closure_model if visible_source_review_required else None,
            atomic_tool_envelope_version=visible_author_tool_version,
            native_slim_core=settings.world_v2_native_slim_core,
            inbound_context_window=settings.world_v2_inbound_context_window_enabled,
            use_schema_references=visible_author_schema_references,
            evidence_first_schema=visible_author_evidence_first_schema,
            visible_source_review_version=visible_source_review_version,
            life_source_reviewer=life_source_reviewer,
            background_character_model=configured_background_model,
            background_turn_lease_seconds=(
                max(120, int(6 * settings.world_v2_background_timeout_seconds + 120))
                if separate_background else 120
            ),
            reference_wire=settings.world_v2_reference_wire_enabled,
            reply_splitter_enabled=settings.world_v2_reply_splitter_enabled,
            decoupled_replyer_enabled=settings.world_v2_decoupled_replyer_enabled,
            nl_first_inbound=settings.world_v2_nl_first_inbound_enabled,
            unified_impulse_enabled=settings.world_v2_inbound_unified_impulse_enabled,
            source_closure_model=None,
            report_relative_source_closure_model=None,
            source_closure_reselection_lane=None,
            expression_episode_observer_model=expression_episode_observer_model,
            flash_model_id=str(getattr(flash_model, "model", f"{model_id_prefix}-flash")),
            thinking_model_id=(
                str(getattr(thinking_model, "model", f"{model_id_prefix}-thinking"))
                if thinking_model is not None
                else None
            ),
            expression_capabilities=expression_capabilities,
            identity_frame=identity_frame,
            review_claim_free_candidates=False,
            turn_store=character_interior_turn_store,
            turn_owner_id=character_interior_turn_owner_id,
        )
    except BaseException:
        _close_failed_construction_resources(owned, owned_finalizers)
        raise
    resolved_life_source_closure_model = life_source_closure_model
    if (
        resolved_life_source_closure_model is None
        and settings.world_v2_life_source_review_enabled
        and settings.world_v2_life_review_mode == "structural"
    ):
        from .life_structural_review import StructuralLifeReviewModel
        resolved_life_source_closure_model = StructuralLifeReviewModel()
    if (
        resolved_life_source_closure_model is None
        and settings.world_v2_life_source_review_enabled
        and settings.world_v2_life_self_review_allowed
    ):
        resolved_life_source_closure_model = background_model
    return SemanticChatComposition(
        world_support_model=background_model,
        text_shadow_observer=text_shadow_observer,
        character_author_model_id=(
            _model_identity(getattr(flash_model, "primary", flash_model)) or "unknown"
        ),
        expression_episode_observer_model=expression_episode_observer_model,
        source_closure_model=source_closure_model if visible_source_review_required else None,
        recovery_source_closure_model=None,
        source_closure_reselection_lane=None,
        proactive_source_closure_model=None,
        life_source_closure_model=resolved_life_source_closure_model,
        life_source_runtime_isolation=(
            "structural"
            if is_structural_life_review(resolved_life_source_closure_model)
            else "self_review_operator_approved"
            if resolved_life_source_closure_model is background_model
            and resolved_life_source_closure_model is not None
            else "independent"
            if resolved_life_source_closure_model is not None
            else "unavailable"
        ),
        known_source_inventory=None,
        proactive_source_authority=proactive_source_authority,
        character_interior=character_interior,
        router=SemanticComputeRouter(thinking_available=thinking_model is not None),
        identity_frame=identity_frame,
        local_provider_capacity=local_provider_capacity,
        text_endpoint_controller=(
            TextTurnEndpointController(
                model=ChatSemanticEndpointModel(local_endpoint_model),
                timeout_seconds=settings.world_v2_text_endpoint_timeout_seconds,
            )
            if local_endpoint_model is not None
            else None
        ),
        _owned_models=tuple(owned),
        _owned_finalizers=tuple(owned_finalizers),
        _owned_closeables=tuple(owned_closeables),
        _owned_task_owners=tuple(owned_task_owners),
    )
__all__ = [
    "ProactiveSourceAuthorityDeployment",
    "SemanticChatComposition",
    "build_semantic_chat_composition",
    "unavailable_life_source_authority_health",
]
