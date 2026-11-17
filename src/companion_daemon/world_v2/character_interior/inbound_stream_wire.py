"""Incremental JSON & Combined Envelope Stream Wire (`character_interior/inbound_stream_wire.py`).

Extracted from `inbound_wire.py` to isolate incremental streaming expression parsing,
forced-stream envelope normalization, and reply-only stream head validation.
"""

from __future__ import annotations
import asyncio
from collections.abc import Awaitable
from collections import OrderedDict
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import logging
from threading import Lock
from typing import Any, Callable, Literal, NamedTuple, NoReturn, Protocol
from pydantic import Field, ValidationError
from companion_daemon.llm import (
    complete_with_timeout,
    model_call_scope,
    model_provider_request_identity_scope,
    model_request_emission_scope,
    model_turn_scope,
    provider_invocation_request_hash,
)
from ..qq_face_render_catalog import (
    INBOUND_SURFACE_PROMPT_CLAUSE,
    INBOUND_SURFACE_PROMPT_CLAUSE_ZH,
)
from ..biographical_claim_authority import (
    biographical_coordinate_authorities,
)
from ..companion_identity import (
    CompanionIdentityFrame,
    companion_identity_source_material,
    companion_identity_source_refs,
)
from ..present_prompt import (
    attach_hitchhiked_relationship_residue,
    compile_slim_consider_payload,
    identity_prose,
    normalize_text_beats,
    order_user_present_payload,
    present_hard_boundary_prompt,
)
from ..private_turn_state import validate_authored_impression_retention
from ..deliberation import (
    AuthoredCandidateInvocationAudit,
    ModelInput,
    ModelOutput,
    ModelUsageProvenance,
    PhysicalProviderInvocationAudit,
    ProviderSubcallAudit,
    ValidationTechnicalFailure,
    begin_validation_reselection_recovery,
    claim_secondary_provider_slot,
    expression_episode_provider_slots_active,
    fit_pre_provider_wait_timeout,
    fit_secondary_call_timeout,
    mark_first_role_provider_completion,
    mark_first_role_provider_entry,
    mark_interactive_turn_milestone,
    run_validation_review,
)
from ..expression_draft import (
    ExpressionDraft,
    ExpressionDraftCapabilities,
    PrivateTurnStateValidationError,
    SourceRefAliasTable,
    TEXT_ONLY_EXPRESSION_CAPABILITIES,
    build_source_ref_alias_table,
    current_counterpart_report_source_refs,
    expand_expression_source_ref_aliases,
    expression_hard_boundary_manifest,
    is_world_claim_violation,
    materialize_expression_draft,
    normalize_expression_draft_wire,
    required_authored_expression_fields,
    single_report_epistemic_scope_boundary,
    validate_expression_private_turn_state,
    world_source_scope_boundary,
)
from ..expression_episode import validate_provisional_proposal
from ..isolated_source_closure_trace import (
    SourceClosureTraceStage,
    emit_source_closure_candidate_materialization_failure_trace,
    emit_source_closure_trace,
    emit_source_closure_wire_failure_trace,
)
from ..json_wire_repair import loads_one_json_object
from ..model_facing_context import (
    compact_model_facing_context,
    compact_recovery_model_facing_context,
)
from ..model_completion import ChatCompletionModel
from .inbound_appraisal_wire import (
    _AFFECT_DIMENSIONS,
    canonicalize_appraisal_draft_wire,
)
from .inbound_tool_contract import (
    _deepseek_strict_union_padding_is_empty,
    _expand_compact_gate_payload,
    normalize_compact_gate_transport,
)
from ..visible_source_closure_protocol import (
    compact_source_reference_table,
)
from ..validation_failure_codes import sanitize_validation_technical_failure_code
from ..production_reliability_metrics import (
    record_compact_inbound_branch,
)
from ..proposal_envelope import (
    CanonicalTypedPayload,
    MinimalProposal,
    ProposalActionIntent,
    ProposalEvidenceRef,
    TypedChange,
)
from ..schema_core import FrozenModel
from ..recent_dialogue import RecentDialogueItem
from ..source_closure_verdict import (
    SourceClosureFailureDimension as _SourceClosureFailureDimension,
    SourceClosureFailureCategory as _SourceClosureFailureCategory,
    SourceClosureVisibleFinding,
    adjudicate_visible_source_findings,
)
from ..source_closure_lane import SourceClosureReselectionLane
from ..recall_index import RecallCursor
from ..recall_runtime import (
    CharacterRecallRequest,
    PREFETCH_FIRST_PASS_JOIN_SECONDS,
    PresentedPrefetchTrace,
    RecallCoordinator,
    TrustedRecallTrace,
    append_presented_prefetch,
    augment_model_content_with_recall,
    mark_recall_budget_consumed,
    model_content_allows_recall,
    perform_character_recall_with_prefetch,
    recall_followup_evidence_json,
    verify_trusted_recall_trace,
)
SOURCE_REVIEW_CALL_TIMEOUT_SECONDS = 22.0
logger = logging.getLogger(__name__)
_REJECTED_ROLE_RAW_EXCERPT_CHARS = 800

class _ProviderInvocationIdentity(NamedTuple):
    model_call_id: str
    request_hash: str

@dataclass(slots=True)
class _ExpressionUnitStreamSession:
    head: asyncio.Future[str]
    completed: asyncio.Task[tuple[str, str, object, str]]
    provider_identity: _ProviderInvocationIdentity
    waiters: int = 0
@dataclass(frozen=True, slots=True)
class _ExpressionStreamGeneration:
    attention_epoch: int
    cursor: tuple[int, int, int]
    observation_identity: tuple[str, str]
    ordinal: int
class _ExpressionStreamGenerationCoordinator:
    _MAX_OWNED_PROVIDER_TASKS = 2
    def __init__(self) -> None:
        self._lock = Lock()
        self._attention_epoch = 0
        self._ordinal = 0
        self._latest: _ExpressionStreamGeneration | None = None
        self._active: tuple[_ExpressionStreamGeneration, asyncio.Task[object]] | None = None
        self._owned_provider_tasks: set[asyncio.Task[object]] = set()
    def reserve(self, request: ModelInput) -> _ExpressionStreamGeneration:
        trigger = request.trigger_message
        identity = (
            trigger.observation_ref if trigger is not None else request.trigger_ref,
            trigger.event_payload_hash if trigger is not None else request.capsule_id,
        )
        cursor = (
            request.evaluated_ledger_sequence,
            request.evaluated_world_revision,
            request.evaluated_deliberation_revision,
        )
        cancel: asyncio.Task[object] | None = None
        with self._lock:
            self._ordinal += 1
            token = _ExpressionStreamGeneration(
                attention_epoch=self._attention_epoch,
                cursor=cursor,
                observation_identity=identity,
                ordinal=self._ordinal,
            )
            latest = self._latest
            if latest is None or (token.attention_epoch, token.cursor, token.ordinal) > (
                latest.attention_epoch,
                latest.cursor,
                latest.ordinal,
            ):
                self._latest = token
                if self._active is not None and self._active[0] != token:
                    cancel = self._active[1]
                    self._active = None
        if cancel is not None and not cancel.done():
            cancel.cancel("expression_stream_superseded_by_newer_cursor")
        return token
    def activate(
        self,
        token: _ExpressionStreamGeneration,
        task: asyncio.Task[object],
    ) -> None:
        cancel: asyncio.Task[object] | None = None
        with self._lock:
            self._owned_provider_tasks = {
                owned for owned in self._owned_provider_tasks if not owned.done()
            }
            if token != self._latest or token.attention_epoch != self._attention_epoch:
                raise asyncio.CancelledError("expression_stream_generation_superseded")
            if (
                task not in self._owned_provider_tasks
                and len(self._owned_provider_tasks) >= self._MAX_OWNED_PROVIDER_TASKS
            ):
                raise asyncio.CancelledError("expression_stream_resource_bound")
            if self._active is not None and self._active != (token, task):
                cancel = self._active[1]
            self._active = (token, task)
            self._owned_provider_tasks.add(task)
        if cancel is not None and not cancel.done():
            cancel.cancel("expression_stream_superseded_at_provider_start")
    def require_current(self, token: _ExpressionStreamGeneration) -> None:
        with self._lock:
            current = token == self._latest and token.attention_epoch == self._attention_epoch
        if not current:
            raise asyncio.CancelledError("expression_stream_generation_superseded")
    def is_current(self, token: _ExpressionStreamGeneration) -> bool:
        with self._lock:
            return token == self._latest and token.attention_epoch == self._attention_epoch
    def complete(
        self,
        token: _ExpressionStreamGeneration,
        task: asyncio.Task[object],
    ) -> None:
        with self._lock:
            if self._active == (token, task):
                self._active = None
            self._owned_provider_tasks.discard(task)
    def advance_attention(self) -> None:
        cancel: asyncio.Task[object] | None = None
        with self._lock:
            self._attention_epoch += 1
            self._latest = None
            if self._active is not None:
                cancel = self._active[1]
                self._active = None
        if cancel is not None and not cancel.done():
            cancel.cancel("expression_stream_superseded_by_newer_attention")
    def cancel(self, token: _ExpressionStreamGeneration) -> None:
        cancel: asyncio.Task[object] | None = None
        with self._lock:
            if self._latest == token:
                self._latest = None
            if self._active is not None and self._active[0] == token:
                cancel = self._active[1]
                self._active = None
        if cancel is not None and not cancel.done():
            cancel.cancel("expression_stream_reselection_started")
_FORCED_STREAM_UNION_KEYS = frozenset(
    {
        "protocol",
        "appraisal_draft",
        "events",
        "full_turn_json",
        "expression_draft",
        "recall_request",
        "private_turn_state",
        "payload_json",
    }
)
_FORCED_STREAM_BRANCH_KEYS = {
    "decision": frozenset({"result_kind", "protocol", "appraisal_draft", "events"}),
    "reply_only": frozenset({"result_kind", "protocol", "appraisal_draft", "events"}),
    "full_turn": frozenset({"result_kind", "full_turn_json"}),
    "recall": frozenset({"result_kind", "private_turn_state", "recall_request"}),
}
def _normalize_forced_stream_envelope(value: dict[str, object]) -> dict[str, object]:
    branch_keys = _FORCED_STREAM_BRANCH_KEYS.get(str(value.get("result_kind")))
    if branch_keys is None:
        return value
    return {
        key: item
        for key, item in value.items()
        if not (
            key in _FORCED_STREAM_UNION_KEYS
            and key not in branch_keys
            and _deepseek_strict_union_padding_is_empty(key, item)
        )
    }
def _compact_gate_control_transfer(
    value: dict[str, object],
) -> dict[str, object] | None:
    result_kind = value.get("result_kind")
    if result_kind != "recall":
        return None
    expected = _FORCED_STREAM_BRANCH_KEYS[result_kind]
    if set(value) != expected:
        raise ValueError("compact gate control transfer has cross-branch fields")
    if not isinstance(value.get("private_turn_state"), dict):
        raise ValueError("compact gate control transfer requires private_turn_state")
    if not isinstance(value.get("recall_request"), dict):
        raise ValueError("compact gate Recall control transfer requires recall_request")
    return {key: item for key, item in value.items() if key != "result_kind"}
def _compact_gate_full_turn_json(value: dict[str, object]) -> str | None:
    if value.get("result_kind") != "full_turn":
        return None
    if set(value) != _FORCED_STREAM_BRANCH_KEYS["full_turn"]:
        raise ValueError("compact gate full turn has cross-branch fields")
    raw = value.get("full_turn_json")
    if not isinstance(raw, str) or not raw:
        raise ValueError("compact gate full turn requires one JSON string")
    envelope = _parse_json_object(raw, repair_transport=True)
    if (
        set(envelope) != {"protocol", "appraisal_draft", "events"}
        or envelope.get("protocol") != "character-interior-events.1"
    ):
        raise ValueError("compact gate full turn must carry the exact event envelope")
    return raw
def _stream_first_expression(raw: str) -> str:
    parsed = _normalize_forced_stream_envelope(
        _expand_compact_gate_payload(_parse_json_object(raw, repair_transport=True))
    )
    result_kind = parsed.get("result_kind")
    full_turn_json = _compact_gate_full_turn_json(parsed)
    if full_turn_json is not None:
        return _stream_first_expression(full_turn_json)
    control_transfer = _compact_gate_control_transfer(parsed)
    if control_transfer is not None:
        return json.dumps(
            control_transfer,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if result_kind in {"decision", "reply_only"}:
        parsed = {key: value for key, value in parsed.items() if key != "result_kind"}
    if parsed.get("protocol") == "character-interior-events.1":
        value = (
            _reply_only_character_interior_event_envelope(parsed)
            if result_kind == "reply_only"
            else _character_interior_event_envelope(parsed)
        )
        events = value["events"]
        assert isinstance(events, list)
        return json.dumps(
            {
                "appraisal_draft": value["appraisal_draft"],
                "expression_draft": _parse_json_object(
                    _expression_event_head(
                        events[0],
                        continuation=bool(events[1:-1]),
                    )
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if parsed.get("protocol") == "expression-events.1":
        value = _expression_event_envelope(parsed)
        events = value["events"]
        assert isinstance(events, list)
        return _expression_event_head(events[0], continuation=bool(events[1:-1]))
    if "protocol" not in parsed:
        slim = compile_slim_consider_payload(parsed, allow_nontext=True)
        if slim is not None:
            parsed = attach_hitchhiked_relationship_residue(slim, authored=parsed)
        if (
            set(parsed) == {"appraisal_draft", "expression_draft"}
            and isinstance(parsed.get("appraisal_draft"), dict)
            and isinstance(parsed.get("expression_draft"), dict)
        ):
            first, _tail = _canonical_stream_partition(parsed["expression_draft"])
            return json.dumps(
                {
                    "appraisal_draft": parsed["appraisal_draft"],
                    "expression_draft": first,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if "recall_request" in parsed:
            return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        parsed = _parse_canonical_stream_object(raw)
        first, _tail = _canonical_stream_partition(parsed)
        return json.dumps(
            first,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    raise ValueError("expression stream protocol is invalid")
def _stream_tail_expression(raw: str) -> str:
    parsed = _normalize_forced_stream_envelope(
        _expand_compact_gate_payload(_parse_json_object(raw, repair_transport=True))
    )
    result_kind = parsed.get("result_kind")
    full_turn_json = _compact_gate_full_turn_json(parsed)
    if full_turn_json is not None:
        return _stream_tail_expression(full_turn_json)
    control_transfer = _compact_gate_control_transfer(parsed)
    if control_transfer is not None:
        return json.dumps(
            control_transfer,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if result_kind in {"decision", "reply_only"}:
        parsed = {key: value for key, value in parsed.items() if key != "result_kind"}
    if parsed.get("protocol") == "character-interior-events.1":
        value = (
            _reply_only_character_interior_event_envelope(parsed)
            if result_kind == "reply_only"
            else _character_interior_event_envelope(parsed)
        )
        expression_tail = _parse_json_object(
            _stream_tail_expression(
                json.dumps(
                    {
                        "protocol": "expression-events.1",
                        "events": value["events"],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        )
        return json.dumps(
            {
                "appraisal_draft": value["appraisal_draft"],
                "expression_draft": expression_tail,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if parsed.get("protocol") == "expression-events.1":
        value = _expression_event_envelope(parsed)
        events = value["events"]
        assert isinstance(events, list)
        first = _parse_json_object(
            _expression_event_head(events[0], continuation=bool(events[1:-1]))
        )
        tail_beats: list[object] = []
        tail_claims: list[object] = []
        for event in events[1:-1]:
            assert isinstance(event, dict)
            tail_beats.append(event["beat"])
            claims = event["world_claims"]
            assert isinstance(claims, list)
            tail_claims.extend(claims)
        tail = dict(first)
        tail.pop("delay_seconds", None)
        tail.pop("expires_after_seconds", None)
        tail.pop("response_expectation", None)
        tail.pop("response_expectation_assessment", None)
        tail.pop("revisit", None)
        tail.pop("turn_posture", None)
        if tail_beats:
            tail["timing_choice"] = "now"
            tail["beats"] = tail_beats
            tail["world_claims"] = tail_claims
            tail["episode_disposition"] = "append"
        else:
            tail["timing_choice"] = "silent"
            tail["beats"] = []
            tail["world_claims"] = []
            tail["episode_disposition"] = (
                "supersede_pending"
                if first.get("turn_posture") == "supersede"
                else "complete_without_more"
            )
        return json.dumps(tail, ensure_ascii=False, separators=(",", ":"))
    if "protocol" not in parsed:
        slim = compile_slim_consider_payload(parsed, allow_nontext=True)
        if slim is not None:
            parsed = attach_hitchhiked_relationship_residue(slim, authored=parsed)
        if (
            set(parsed) == {"appraisal_draft", "expression_draft"}
            and isinstance(parsed.get("appraisal_draft"), dict)
            and isinstance(parsed.get("expression_draft"), dict)
        ):
            _first, tail = _canonical_stream_partition(parsed["expression_draft"])
            return json.dumps(
                {
                    "appraisal_draft": parsed["appraisal_draft"],
                    "expression_draft": tail,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        parsed = _parse_canonical_stream_object(raw)
        _first, tail = _canonical_stream_partition(parsed)
        return json.dumps(tail, ensure_ascii=False, separators=(",", ":"))
    raise ValueError("expression stream protocol is invalid")
def _canonical_stream_partition(
    value: dict[str, object],
) -> tuple[dict[str, object], dict[str, object]]:
    wrapped = value.get("expression_draft")
    if set(value) == {"expression_draft"} and isinstance(wrapped, dict):
        value = wrapped
    beats = value.get("beats")
    if not isinstance(beats, list):
        empty_tail: dict[str, object] = {
            "timing_choice": "silent",
            "beats": [],
            "stance": "stay_quiet",
            "brief_rationale": "compact reply has no continuation",
            "confidence": value.get("confidence", 5_000),
            "world_claims": [],
            "episode_disposition": "complete_without_more",
        }
        return dict(value), empty_tail
    draft = dict(value)
    ordered_fields = tuple(draft)
    beats_index = ordered_fields.index("beats")
    prefix = {key: draft[key] for key in ordered_fields[:beats_index]}
    claims = draft.get("world_claims")
    first_visible_index = next(
        (
            index
            for index, beat in enumerate(beats)
            if isinstance(beat, dict) and beat.get("modality") != "typing"
        ),
        None,
    )
    prefix_was_incrementally_partitionable = (
        prefix.get("timing_choice") == "now"
        and prefix.get("turn_posture") != "supersede"
        and prefix.get("world_claims") == []
        and first_visible_index is not None
    )
    if prefix_was_incrementally_partitionable and beats_index != len(ordered_fields) - 1:
        raise ValueError("canonical fast stream beats must remain the final field")
    incrementally_partitionable = (
        prefix_was_incrementally_partitionable
        and draft.get("timing_choice") == "now"
        and draft.get("turn_posture") != "supersede"
        and claims == []
    )
    if incrementally_partitionable:
        assert first_visible_index is not None
        head = dict(draft)
        head["beats"] = beats[: first_visible_index + 1]
        head["episode_disposition"] = "append"
        tail = dict(draft)
        for field in (
            "delay_seconds",
            "expires_after_seconds",
            "response_expectation",
            "response_expectation_assessment",
            "revisit",
            "turn_posture",
        ):
            tail.pop(field, None)
        remaining = beats[first_visible_index + 1 :]
        tail["timing_choice"] = "now" if remaining else "silent"
        tail["beats"] = remaining
        tail["world_claims"] = []
        tail["episode_disposition"] = "append" if remaining else "complete_without_more"
        return head, tail
    draft["episode_disposition"] = (
        "supersede_pending" if draft.get("turn_posture") == "supersede" else "complete_without_more"
    )
    tail = dict(draft)
    for field in (
        "delay_seconds",
        "expires_after_seconds",
        "response_expectation",
        "response_expectation_assessment",
        "revisit",
        "turn_posture",
    ):
        tail.pop(field, None)
    tail["timing_choice"] = "silent"
    tail["beats"] = []
    tail["world_claims"] = []
    tail["episode_disposition"] = "complete_without_more"
    return draft, tail
def _unique_stream_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            if value[key] == item:
                continue
            raise ValueError(f"canonical expression stream conflicting duplicated field: {key}")
        value[key] = item
    return value
_STRICT_STREAM_JSON_DECODER = json.JSONDecoder(object_pairs_hook=_unique_stream_json_object)
def _incremental_canonical_first_expression(buffer: str, *, object_start: int) -> str | None:
    decoder = _STRICT_STREAM_JSON_DECODER
    cursor = object_start + 1
    fields: dict[str, object] = {}
    while True:
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] == "}":
            return None
        try:
            key, key_end = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            return None
        if not isinstance(key, str) or key in fields:
            raise ValueError("canonical expression stream fields must be unique")
        cursor = key_end
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != ":":
            return None
        cursor += 1
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if key == "beats":
            if (
                fields.get("timing_choice") != "now"
                or fields.get("turn_posture") == "supersede"
                or fields.get("world_claims") != []
            ):
                return None
            if cursor >= len(buffer) or buffer[cursor] != "[":
                return None
            cursor += 1
            head_beats: list[object] = []
            while True:
                while cursor < len(buffer) and buffer[cursor].isspace():
                    cursor += 1
                if cursor >= len(buffer) or buffer[cursor] == "]":
                    return None
                try:
                    beat, beat_end = decoder.raw_decode(buffer, cursor)
                except json.JSONDecodeError:
                    return None
                if not isinstance(beat, dict):
                    raise ValueError("canonical expression stream beat must be an object")
                head_beats.append(beat)
                if beat.get("modality") != "typing":
                    head = dict(fields)
                    head["beats"] = head_beats
                    head["episode_disposition"] = "append"
                    return json.dumps(
                        head,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                cursor = beat_end
                while cursor < len(buffer) and buffer[cursor].isspace():
                    cursor += 1
                if cursor >= len(buffer) or buffer[cursor] != ",":
                    return None
                cursor += 1
        try:
            field_value, value_end = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            return None
        fields[key] = field_value
        cursor = value_end
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != ",":
            return None
        cursor += 1
def _parse_canonical_stream_object(raw: str) -> dict[str, object]:
    candidate = raw.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) < 3 or not lines[-1].strip().startswith("```"):
            raise ValueError("chat model returned an unclosed JSON fence")
        candidate = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(candidate, object_pairs_hook=_unique_stream_json_object)
    except json.JSONDecodeError as exc:
        raise ValueError("canonical expression stream is not one JSON object") from exc
    if not isinstance(parsed, dict):
        raise ValueError("canonical expression stream is not one JSON object")
    return parsed
def _expression_event_envelope(value: dict[str, object]) -> dict[str, object]:
    if set(value) != {"protocol", "events"}:
        raise ValueError("expression event stream envelope fields are invalid")
    if value["protocol"] != "expression-events.1":
        raise ValueError("expression event stream protocol is invalid")
    events = value["events"]
    if not isinstance(events, list) or len(events) < 2:
        raise ValueError("expression event stream requires a head and end frame")
    head = events[0]
    end = events[-1]
    if not isinstance(head, dict) or head.get("type") != "head":
        raise ValueError("expression event stream must begin with a head frame")
    if "timing_choice" not in head:
        raise ValueError("expression event head requires explicit timing_choice")
    if end != {"type": "end"}:
        raise ValueError("expression event stream must finish with an exact end frame")
    for event in events[1:-1]:
        if (
            not isinstance(event, dict)
            or set(event) != {"type", "beat", "world_claims"}
            or event.get("type") != "beat"
            or not isinstance(event.get("beat"), dict)
            or not isinstance(event.get("world_claims"), list)
        ):
            raise ValueError("expression event continuation frame is invalid")
    timing = head.get("timing_choice", "now")
    continuation = events[1:-1]
    if timing in {"later", "silent"} and continuation:
        raise ValueError("deferred or silent event stream cannot carry beat frames")
    if head.get("turn_posture") == "supersede" and continuation:
        raise ValueError("supersede posture cannot carry event continuation")
    return value
def _character_interior_event_envelope(
    value: dict[str, object],
) -> dict[str, object]:
    if set(value) != {"protocol", "appraisal_draft", "events"}:
        raise ValueError("character interior event stream envelope fields are invalid")
    if value["protocol"] != "character-interior-events.1":
        raise ValueError("character interior event stream protocol is invalid")
    if not isinstance(value["appraisal_draft"], dict):
        raise ValueError("character interior event stream appraisal is invalid")
    _expression_event_envelope(
        {
            "protocol": "expression-events.1",
            "events": value["events"],
        }
    )
    return value
_REPLY_ONLY_FORBIDDEN_APPRAISAL_EFFECT_FIELDS = ("interaction_act",)
_REPLY_ONLY_HEAD_FIELDS = frozenset(
    {
        "type",
        "private_turn_state",
        "timing_choice",
        "turn_posture",
        "cadence",
        "beat",
        "stance",
        "brief_rationale",
        "confidence",
        "response_expectation",
        "response_expectation_assessment",
        "revisit",
        "world_claims",
        "media_request",
        "media_source_refs",
    }
)
_REPLY_ONLY_OPTIONAL_HEAD_FIELDS = frozenset(
    {"delay_seconds", "expires_after_seconds", "beats"}
)
_REPLY_ONLY_APPRAISAL_RATIONALE_MAX = 240
_REPLY_ONLY_APPRAISAL_LABEL_MAX = 128
def _clip_reply_only_appraisal_text(value: object, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]
def _is_reply_only_text_beat(beat: object) -> bool:
    return (
        isinstance(beat, dict)
        and set(beat) == {"modality", "text"}
        and beat.get("modality") == "text"
        and isinstance(beat.get("text"), str)
        and bool(beat["text"])
    )
def _is_reply_only_sticker_beat(beat: object) -> bool:
    return (
        isinstance(beat, dict)
        and set(beat) == {"modality", "sticker_id"}
        and beat.get("modality") == "sticker"
        and isinstance(beat.get("sticker_id"), str)
        and bool(beat["sticker_id"].strip())
    )
def _is_reply_only_immediate_beat(beat: object) -> bool:
    return _is_reply_only_text_beat(beat) or _is_reply_only_sticker_beat(beat)
def _reply_only_visible_text_beats(event: dict[str, object]) -> list[object]:
    beat = event.get("beat")
    beats = event.get("beats")
    allow_sticker = event.get("timing_choice") == "now"
    beat_validator = (
        _is_reply_only_immediate_beat if allow_sticker else _is_reply_only_text_beat
    )
    if beats is not None:
        if beat is not None:
            raise ValueError("reply-only stream head beat transports are ambiguous")
        if (
            not isinstance(beats, list)
            or not beats
            or len(beats) > TEXT_ONLY_EXPRESSION_CAPABILITIES.max_beats
            or not all(beat_validator(item) for item in beats)
        ):
            raise ValueError("reply-only stream head exceeds its text-only capability")
        return list(beats)
    if beat_validator(beat):
        return [beat]
    if beat is None:
        return []
    raise ValueError("reply-only stream head exceeds its text-only capability")
def _reply_only_fallback_appraisal(
    head: dict[str, object],
    *,
    authored: object = None,
) -> dict[str, object]:
    rationale = _clip_reply_only_appraisal_text(
        head.get("brief_rationale"),
        limit=_REPLY_ONLY_APPRAISAL_RATIONALE_MAX,
    )
    label = _clip_reply_only_appraisal_text(
        head.get("stance"),
        limit=_REPLY_ONLY_APPRAISAL_LABEL_MAX,
    )
    if not rationale:
        rationale = label or "no_change"
    if not label:
        label = rationale[:_REPLY_ONLY_APPRAISAL_LABEL_MAX]
    confidence = head.get("confidence")
    if (
        not isinstance(confidence, int)
        or isinstance(confidence, bool)
        or confidence < 0
        or confidence > 10_000
    ):
        confidence = 5_000
    fallback: dict[str, object] = {
        "appraise": False,
        "affect": "no_change",
        "brief_rationale": rationale,
        "behavior_tendency": label,
        "stance": label,
        "display_strategy": label,
        "confidence": confidence,
    }
    if isinstance(authored, dict) and authored.get("life_intent") is not None:
        fallback["life_intent"] = authored["life_intent"]
    if isinstance(authored,dict) and authored.get("plan_response") is not None:
        fallback["plan_response"]=authored["plan_response"]
    salvaged = _salvaged_authored_affect(authored)
    if salvaged is not None:
        fallback.update(salvaged)
    return fallback
def _salvaged_authored_affect(authored: object) -> dict[str, object] | None:
    if not isinstance(authored, dict):
        return None
    operation = authored.get("affect")
    if operation not in {"open", "update", "supersede"}:
        return None
    components = authored.get("components")
    if not isinstance(components, list) or not components:
        return None
    recovered: list[dict[str, object]] = []
    for item in components:
        if not isinstance(item, dict):
            return None
        dimension = item.get("dimension")
        intensity = item.get("target_intensity_bp")
        if dimension not in _AFFECT_DIMENSIONS:
            return None
        if isinstance(intensity, bool) or not isinstance(intensity, int):
            return None
        if not 1 <= intensity <= 10_000:
            return None
        recovered.append({"dimension": dimension, "target_intensity_bp": intensity})
    meaning = _clip_reply_only_appraisal_text(
        authored.get("brief_rationale"),
        limit=_REPLY_ONLY_APPRAISAL_RATIONALE_MAX,
    )
    if not meaning:
        return None
    return {
        "appraise": True,
        "affect": operation,
        "components": recovered,
        "meanings": [{"meaning": meaning, "confidence": 5_000}],
        "attribution": "unknown",
        "severity": 5_000,
    }
def _validate_reply_only_appraisal(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("reply-only appraisal must be an object")
    if any(
        value.get(field) is not None for field in _REPLY_ONLY_FORBIDDEN_APPRAISAL_EFFECT_FIELDS
    ):
        raise ValueError("reply-only appraisal cannot authorize a cross-turn social effect")
    try:
        canonical = canonicalize_appraisal_draft_wire(value)
    except ValueError as exc:
        raise ValueError("reply-only appraisal is invalid") from exc
    if any(
        canonical.get(field) is not None
        for field in _REPLY_ONLY_FORBIDDEN_APPRAISAL_EFFECT_FIELDS
    ):
        raise ValueError("reply-only appraisal cannot authorize a cross-turn social effect")
    return canonical
def _validate_reply_only_head(event: object) -> None:
    if not isinstance(event, dict):
        raise ValueError("reply-only stream head fields are invalid")
    keys = set(event)
    extra = keys - _REPLY_ONLY_HEAD_FIELDS
    if extra - _REPLY_ONLY_OPTIONAL_HEAD_FIELDS or _REPLY_ONLY_HEAD_FIELDS - keys:
        raise ValueError("reply-only stream head fields are invalid")
    delay = event.get("delay_seconds")
    expires = event.get("expires_after_seconds")
    timing = event.get("timing_choice")
    media_request = event.get("media_request")
    media_source_refs = event.get("media_source_refs")
    if (
        event.get("type") != "head"
        or media_request not in {"none", "consider_available_candidate"}
        or not isinstance(media_source_refs, list)
        or (media_request == "none" and media_source_refs)
        or (media_request != "none" and timing != "now")
        or not isinstance(event.get("world_claims"), list)
    ):
        raise ValueError("reply-only stream head exceeds its text-only capability")
    if media_request != "none" and not all(
        isinstance(item, str) and item.strip() for item in media_source_refs
    ):
        raise ValueError("reply-only stream head exceeds its text-only capability")
    visible = _reply_only_visible_text_beats(event)
    delay_window = (
        isinstance(delay, int)
        and not isinstance(delay, bool)
        and isinstance(expires, int)
        and not isinstance(expires, bool)
        and delay >= 30
        and expires > delay
    )
    if timing == "now":
        if (
            event.get("turn_posture") not in {None, "continue", "interject"}
            or not visible
            or len(visible) > TEXT_ONLY_EXPRESSION_CAPABILITIES.max_beats
            or delay is not None
            or expires is not None
        ):
            raise ValueError("reply-only stream head exceeds its text-only capability")
        return
    if timing == "later":
        if (
            event.get("turn_posture") not in {None, "continue"}
            or not visible
            or len(visible) > TEXT_ONLY_EXPRESSION_CAPABILITIES.max_later_beats
            or not delay_window
        ):
            raise ValueError("reply-only stream head exceeds its text-only capability")
        return
    if timing == "silent":
        if (
            event.get("turn_posture") not in {None, "continue"}
            or visible
            or delay is not None
            or expires is not None
        ):
            raise ValueError("reply-only stream head exceeds its text-only capability")
        return
    raise ValueError("reply-only stream head exceeds its text-only capability")
def _reply_only_character_interior_event_envelope(
    value: dict[str, object],
) -> dict[str, object]:
    if set(value) != {"protocol", "appraisal_draft", "events"}:
        logger.warning(
            "reply-only stream envelope key mismatch keys=%s value_shapes=%s",
            ",".join(sorted(value)),
            ",".join(
                f"{key}:{type(item).__name__}:{len(item) if isinstance(item, (str, list, dict)) else '-'}"
                for key, item in sorted(value.items())
            ),
        )
        raise ValueError("reply-only stream envelope fields are invalid")
    if value.get("protocol") != "character-interior-events.1":
        raise ValueError("reply-only stream protocol is invalid")
    events = value.get("events")
    if not isinstance(events, list) or len(events) != 2:
        raise ValueError("reply-only stream requires exactly one head and one end")
    _validate_reply_only_head(events[0])
    if events[1] != {"type": "end"}:
        raise ValueError("reply-only stream must terminate after its single text head")
    authored_appraisal = value.get("appraisal_draft")
    if isinstance(authored_appraisal, dict) and authored_appraisal.get("life_intent") is not None:
        from ..chat_life_intent_contract import LifeIntentDraft
        LifeIntentDraft.model_validate_json(json.dumps(authored_appraisal["life_intent"]))
    try:
        appraisal = _validate_reply_only_appraisal(value.get("appraisal_draft"))
    except ValueError as exc:
        if "cross-turn social effect" in str(exc):
            raise
        logger.warning(
            "reply-only appraisal dropped to no_change detail=%s",
            str(exc)[:300],
        )
        head = events[0]
        assert isinstance(head, dict)
        appraisal = _validate_reply_only_appraisal(
            _reply_only_fallback_appraisal(
                head, authored=value.get("appraisal_draft")
            )
        )
    _expression_event_envelope(
        {
            "protocol": "expression-events.1",
            "events": events,
        }
    )
    return {**value, "appraisal_draft": appraisal}
def _compile_combined_cognition_envelope(
    value: dict[str, object],
) -> dict[str, object] | None:
    parsed = dict(value)
    result_kind = parsed.get("result_kind")
    if "payload_json" in parsed:
        expanded = _expand_compact_gate_payload(parsed)
        result_kind = expanded.get("result_kind")
        parsed = {key: item for key, item in expanded.items() if key != "result_kind"}
    elif result_kind in {"decision", "reply_only", "full_turn"}:
        parsed = {key: item for key, item in parsed.items() if key != "result_kind"}
    if result_kind == "recall" or parsed.get("protocol") != "character-interior-events.1":
        return None
    try:
        if result_kind == "reply_only":
            envelope = _reply_only_character_interior_event_envelope(parsed)
        elif result_kind in {"decision", "full_turn"}:
            envelope = _character_interior_event_envelope(parsed)
        else:
            try:
                envelope = _reply_only_character_interior_event_envelope(parsed)
            except ValueError:
                envelope = _character_interior_event_envelope(parsed)
    except (TypeError, ValueError):
        return None
    events = envelope.get("events")
    if not isinstance(events, list) or not events:
        return None
    return {
        "appraisal_draft": envelope["appraisal_draft"],
        "expression_draft": _parse_json_object(
            _expression_event_head(events[0], continuation=bool(events[1:-1]))
        ),
    }
def _expression_event_head(event: object, *, continuation: bool | None) -> str:
    if not isinstance(event, dict) or event.get("type") != "head":
        raise ValueError("expression event head frame is invalid")
    if "timing_choice" not in event:
        raise ValueError("expression event head requires explicit timing_choice")
    beat = event.get("beat")
    leading_typing = event.get("leading_typing_beat")
    plural_beats = event.get("beats")
    if (
        isinstance(plural_beats, list)
        and not plural_beats
        and (isinstance(beat, dict) or isinstance(leading_typing, dict))
    ):
        plural_beats = None
    if plural_beats is not None and (beat is not None or leading_typing is not None):
        raise ValueError("expression event head beat transports are ambiguous")
    if plural_beats is not None and not isinstance(plural_beats, list):
        raise ValueError("expression event head beats must be an array")
    timing = event["timing_choice"]
    if leading_typing is not None and (
        not isinstance(leading_typing, dict) or leading_typing.get("modality") != "typing"
    ):
        raise ValueError("expression event leading typing frame is invalid")
    visible_beats = (
        list(plural_beats)
        if isinstance(plural_beats, list)
        else [item for item in (leading_typing, beat) if isinstance(item, dict)]
    )
    if timing == "now" and not any(
        isinstance(item, dict) and item.get("modality") != "typing" for item in visible_beats
    ):
        raise ValueError("immediate expression event head requires one visible beat")
    if timing in {"later", "silent"} and leading_typing is not None:
        raise ValueError("deferred or silent event head cannot carry leading typing")
    if timing == "silent" and visible_beats:
        raise ValueError("silent expression event head cannot carry a beat")
    if beat is not None and not isinstance(beat, dict):
        raise ValueError("expression event head beat is invalid")
    if isinstance(beat, dict) and beat.get("modality") == "typing":
        raise ValueError("expression event head beat must be independently visible")
    draft = {
        key: value
        for key, value in event.items()
        if key
        not in {
            "type",
            "beat",
            "beats",
            "leading_typing_beat",
            "episode_disposition",
        }
    }
    draft["beats"] = visible_beats
    draft["episode_disposition"] = (
        "supersede_pending"
        if draft.get("turn_posture") == "supersede"
        else "complete_without_more"
        if timing in {"later", "silent"}
        else "append"
        if continuation is None or continuation
        else "complete_without_more"
    )
    return json.dumps(draft, ensure_ascii=False, separators=(",", ":"))
def _incremental_combined_envelope_first_expression(
    buffer: str,
    *,
    object_start: int,
    decoder: json.JSONDecoder,
) -> str | None:
    cursor = object_start + 1
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    try:
        key, key_end = decoder.raw_decode(buffer, cursor)
    except json.JSONDecodeError:
        return None
    if key != "appraisal_draft":
        return None
    cursor = key_end
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    if cursor >= len(buffer) or buffer[cursor] != ":":
        return None
    cursor += 1
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    try:
        appraisal, appraisal_end = decoder.raw_decode(buffer, cursor)
    except json.JSONDecodeError:
        return None
    if not isinstance(appraisal, dict):
        raise ValueError("combined expression stream appraisal must be an object")
    cursor = appraisal_end
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    if cursor >= len(buffer) or buffer[cursor] != ",":
        return None
    cursor += 1
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    try:
        second_key, second_key_end = decoder.raw_decode(buffer, cursor)
    except json.JSONDecodeError:
        return None
    if second_key != "expression_draft":
        return None
    cursor = second_key_end
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    if cursor >= len(buffer) or buffer[cursor] != ":":
        return None
    expression_start = cursor + 1
    while expression_start < len(buffer) and buffer[expression_start].isspace():
        expression_start += 1
    if expression_start >= len(buffer) or buffer[expression_start] != "{":
        return None
    head_expression = _incremental_canonical_first_expression(
        buffer,
        object_start=expression_start,
    )
    if head_expression is None:
        return None
    return json.dumps(
        {
            "appraisal_draft": appraisal,
            "expression_draft": json.loads(head_expression),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
def _without_forced_stream_result_kind(buffer: str) -> str | None:
    object_start = next(
        (index for index, character in enumerate(buffer) if not character.isspace()),
        -1,
    )
    if object_start < 0 or buffer[object_start] != "{":
        return None
    decoder = _STRICT_STREAM_JSON_DECODER
    cursor = object_start + 1
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    try:
        key, cursor = decoder.raw_decode(buffer, cursor)
    except json.JSONDecodeError:
        return None
    if key != "result_kind":
        return buffer
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    if cursor >= len(buffer) or buffer[cursor] != ":":
        return None
    cursor += 1
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    try:
        kind, cursor = decoder.raw_decode(buffer, cursor)
    except json.JSONDecodeError:
        return None
    if kind not in {"decision", "reply_only"}:
        return None
    while cursor < len(buffer) and buffer[cursor].isspace():
        cursor += 1
    if cursor >= len(buffer) or buffer[cursor] != ",":
        return None
    return buffer[:object_start] + "{" + buffer[cursor + 1 :]
def _incremental_json_string_prefix(buffer: str, *, value_start: int) -> str:
    if value_start >= len(buffer) or buffer[value_start] != '"':
        raise ValueError("compact gate full_turn_json must be a JSON string")
    decoded: list[str] = []
    cursor = value_start + 1
    simple_escapes = {
        '"': '"',
        "\\": "\\",
        "/": "/",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
    }
    while cursor < len(buffer):
        character = buffer[cursor]
        if character == '"':
            break
        if character != "\\":
            if ord(character) < 0x20:
                raise ValueError("compact gate full_turn_json contains a control character")
            decoded.append(character)
            cursor += 1
            continue
        if cursor + 1 >= len(buffer):
            break
        escape = buffer[cursor + 1]
        if escape in simple_escapes:
            decoded.append(simple_escapes[escape])
            cursor += 2
            continue
        if escape != "u":
            raise ValueError("compact gate full_turn_json contains an invalid escape")
        if cursor + 6 > len(buffer):
            break
        digits = buffer[cursor + 2 : cursor + 6]
        try:
            codepoint = int(digits, 16)
        except ValueError as exc:
            raise ValueError("compact gate full_turn_json contains invalid Unicode") from exc
        cursor += 6
        if 0xD800 <= codepoint <= 0xDBFF:
            if cursor + 6 > len(buffer):
                break
            if buffer[cursor : cursor + 2] != "\\u":
                raise ValueError("compact gate full_turn_json has an unpaired surrogate")
            low_digits = buffer[cursor + 2 : cursor + 6]
            try:
                low = int(low_digits, 16)
            except ValueError as exc:
                raise ValueError("compact gate full_turn_json contains invalid Unicode") from exc
            if not 0xDC00 <= low <= 0xDFFF:
                raise ValueError("compact gate full_turn_json has an unpaired surrogate")
            codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00)
            cursor += 6
        elif 0xDC00 <= codepoint <= 0xDFFF:
            raise ValueError("compact gate full_turn_json has an unpaired surrogate")
        decoded.append(chr(codepoint))
    return "".join(decoded)
def _incremental_forced_stream_expression(
    buffer: str,
    *,
    compact_gate: bool = False,
) -> tuple[bool, str | None]:
    if compact_gate:
        try:
            value = _parse_json_object(buffer)
        except ValueError:
            return True, None
        value = normalize_compact_gate_transport(value)
        value = _normalize_forced_stream_envelope(value)
        if value.get("result_kind") not in {"reply_only", "full_turn", "recall"}:
            raise ValueError("compact gate result_kind is invalid")
        return True, _stream_first_expression(
            json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        )
    object_start = next(
        (index for index, character in enumerate(buffer) if not character.isspace()),
        -1,
    )
    if object_start < 0 or buffer[object_start] != "{":
        return False, None
    decoder = _STRICT_STREAM_JSON_DECODER
    cursor = object_start + 1
    members: dict[str, object] = {}
    pending_key: str | None = None
    pending_value_start: int | None = None
    while True:
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] == "}":
            break
        try:
            key, key_end = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            break
        if not isinstance(key, str):
            return False, None
        cursor = key_end
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != ":":
            pending_key = key
            break
        cursor += 1
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        pending_key = key
        pending_value_start = cursor
        try:
            value, value_end = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            break
        members[key] = value
        pending_key = None
        pending_value_start = None
        cursor = value_end
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] == "}":
            break
        if buffer[cursor] != ",":
            break
        cursor += 1
    forced = "result_kind" in members or pending_key == "result_kind"
    if not forced:
        return False, None
    result_kind = members.get("result_kind")
    if result_kind == "full_turn":
        inner = members.get("full_turn_json")
        if not isinstance(inner, str):
            if pending_key != "full_turn_json" or pending_value_start is None:
                return True, None
            inner = _incremental_json_string_prefix(
                buffer,
                value_start=pending_value_start,
            )
        inner_start = next(
            (index for index, character in enumerate(inner) if not character.isspace()),
            -1,
        )
        if inner_start < 0:
            return True, None
        if inner[inner_start] != "{":
            raise ValueError("compact gate full turn must begin with an event object")
        key_start = inner_start + 1
        while key_start < len(inner) and inner[key_start].isspace():
            key_start += 1
        try:
            first_key, first_key_end = decoder.raw_decode(inner, key_start)
        except json.JSONDecodeError:
            return True, None
        if first_key != "protocol":
            raise ValueError("compact gate full turn must serialize protocol first")
        colon = inner.find(":", first_key_end)
        if colon < 0:
            return True, None
        value_start = colon + 1
        while value_start < len(inner) and inner[value_start].isspace():
            value_start += 1
        try:
            protocol, _ = decoder.raw_decode(inner, value_start)
        except json.JSONDecodeError:
            return True, None
        if protocol != "character-interior-events.1":
            raise ValueError("compact gate full turn protocol is invalid")
        return True, _incremental_first_expression(inner)
    if result_kind not in {"decision", "reply_only"}:
        return True, None
    if members.get("protocol") != "character-interior-events.1":
        return True, None
    appraisal = members.get("appraisal_draft")
    if not isinstance(appraisal, dict):
        return True, None
    if result_kind == "reply_only":
        complete_events = members.get("events")
        if not isinstance(complete_events, list):
            return True, None
        validated = _reply_only_character_interior_event_envelope(
            {
                "protocol": members["protocol"],
                "appraisal_draft": appraisal,
                "events": complete_events,
            }
        )
        event = validated["events"][0]
        return True, json.dumps(
            {
                "appraisal_draft": validated["appraisal_draft"],
                "expression_draft": _parse_json_object(
                    _expression_event_head(event, continuation=False)
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    events = members.get("events")
    event: object | None = events[0] if isinstance(events, list) and events else None
    if event is None and pending_key == "events" and pending_value_start is not None:
        array_cursor = pending_value_start
        if array_cursor >= len(buffer) or buffer[array_cursor] != "[":
            return True, None
        array_cursor += 1
        while array_cursor < len(buffer) and buffer[array_cursor].isspace():
            array_cursor += 1
        try:
            event, _ = decoder.raw_decode(buffer, array_cursor)
        except json.JSONDecodeError:
            return True, None
    if event is None:
        return True, None
    return True, json.dumps(
        {
            "appraisal_draft": appraisal,
            "expression_draft": _parse_json_object(
                _expression_event_head(event, continuation=None)
            ),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
def _incremental_first_expression(
    buffer: str,
    *,
    forced_tool: bool = False,
    compact_gate: bool = False,
) -> str | None:
    forced, forced_first = _incremental_forced_stream_expression(
        buffer,
        compact_gate=compact_gate,
    )
    if forced_tool or forced:
        return forced_first
    normalized = _without_forced_stream_result_kind(buffer)
    if normalized is None:
        return None
    buffer = normalized
    object_start = next(
        (index for index, character in enumerate(buffer) if not character.isspace()),
        -1,
    )
    if object_start < 0:
        return None
    if buffer[object_start] != "{":
        raise ValueError("expression stream must begin with an object")
    decoder = _STRICT_STREAM_JSON_DECODER
    key_start = object_start + 1
    while key_start < len(buffer) and buffer[key_start].isspace():
        key_start += 1
    try:
        protocol_key, protocol_key_end = decoder.raw_decode(buffer, key_start)
    except json.JSONDecodeError:
        return None
    if protocol_key != "protocol":
        try:
            complete, end = decoder.raw_decode(buffer, object_start)
        except json.JSONDecodeError:
            complete = None
            end = object_start
        if (
            isinstance(complete, dict)
            and not buffer[end:].strip()
            and set(complete) == {"appraisal_draft", "expression_draft"}
            and isinstance(complete.get("appraisal_draft"), dict)
            and isinstance(complete.get("expression_draft"), dict)
        ):
            first, _tail = _canonical_stream_partition(complete["expression_draft"])
            return json.dumps(
                {
                    "appraisal_draft": complete["appraisal_draft"],
                    "expression_draft": first,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if isinstance(complete, dict) and not buffer[end:].strip() and "recall_request" in complete:
            return json.dumps(complete, ensure_ascii=False, separators=(",", ":"))
        incremental = _incremental_canonical_first_expression(
            buffer,
            object_start=object_start,
        )
        if incremental is not None:
            return incremental
        combined = _incremental_combined_envelope_first_expression(
            buffer,
            object_start=object_start,
            decoder=decoder,
        )
        if combined is not None:
            return combined
        try:
            complete, end = decoder.raw_decode(buffer, object_start)
        except json.JSONDecodeError:
            return None
        if buffer[end:].strip() or not isinstance(complete, dict):
            raise ValueError("canonical expression stream must contain one object")
        first, _tail = _canonical_stream_partition(complete)
        return json.dumps(first, ensure_ascii=False, separators=(",", ":"))
    protocol_colon = buffer.find(":", protocol_key_end)
    if protocol_colon < 0:
        return None
    protocol_value_start = protocol_colon + 1
    while protocol_value_start < len(buffer) and buffer[protocol_value_start].isspace():
        protocol_value_start += 1
    try:
        protocol, protocol_end = decoder.raw_decode(buffer, protocol_value_start)
    except json.JSONDecodeError:
        return None
    if protocol == "expression-events.1":
        second_key_start = protocol_end
        while second_key_start < len(buffer) and buffer[second_key_start].isspace():
            second_key_start += 1
        if second_key_start >= len(buffer) or buffer[second_key_start] != ",":
            return None
        second_key_start += 1
        while second_key_start < len(buffer) and buffer[second_key_start].isspace():
            second_key_start += 1
        try:
            second_key, second_key_end = decoder.raw_decode(buffer, second_key_start)
        except json.JSONDecodeError:
            return None
        if second_key != "events":
            raise ValueError("expression event stream must serialize events second")
        events_colon = buffer.find(":", second_key_end)
        if events_colon < 0:
            return None
        array_start = events_colon + 1
        while array_start < len(buffer) and buffer[array_start].isspace():
            array_start += 1
        if array_start >= len(buffer) or buffer[array_start] != "[":
            return None
        value_start = array_start + 1
        while value_start < len(buffer) and buffer[value_start].isspace():
            value_start += 1
        try:
            event, _ = _STRICT_STREAM_JSON_DECODER.raw_decode(buffer, value_start)
        except json.JSONDecodeError:
            return None
        return _expression_event_head(event, continuation=None)
    if protocol == "character-interior-events.1":
        cursor = protocol_end
        def next_field(expected: str) -> tuple[object, int]:
            nonlocal cursor
            while cursor < len(buffer) and buffer[cursor].isspace():
                cursor += 1
            if cursor >= len(buffer) or buffer[cursor] != ",":
                raise json.JSONDecodeError("incomplete field separator", buffer, cursor)
            cursor += 1
            while cursor < len(buffer) and buffer[cursor].isspace():
                cursor += 1
            key, key_end = decoder.raw_decode(buffer, cursor)
            if key != expected:
                raise ValueError(
                    f"character interior event stream must serialize {expected} in canonical order"
                )
            cursor = key_end
            while cursor < len(buffer) and buffer[cursor].isspace():
                cursor += 1
            if cursor >= len(buffer) or buffer[cursor] != ":":
                raise json.JSONDecodeError("incomplete field colon", buffer, cursor)
            cursor += 1
            while cursor < len(buffer) and buffer[cursor].isspace():
                cursor += 1
            item, item_end = decoder.raw_decode(buffer, cursor)
            cursor = item_end
            return item, item_end
        try:
            appraisal, _ = next_field("appraisal_draft")
        except json.JSONDecodeError:
            return None
        if not isinstance(appraisal, dict):
            raise ValueError("character interior event stream appraisal is invalid")
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != ",":
            return None
        cursor += 1
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        try:
            events_key, events_key_end = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            return None
        if events_key != "events":
            raise ValueError("character interior event stream must serialize events third")
        cursor = events_key_end
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != ":":
            return None
        cursor += 1
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        if cursor >= len(buffer) or buffer[cursor] != "[":
            return None
        cursor += 1
        while cursor < len(buffer) and buffer[cursor].isspace():
            cursor += 1
        try:
            event, _ = decoder.raw_decode(buffer, cursor)
        except json.JSONDecodeError:
            return None
        return json.dumps(
            {
                "appraisal_draft": appraisal,
                "expression_draft": _parse_json_object(
                    _expression_event_head(event, continuation=None)
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    raise ValueError("expression stream protocol is invalid")

def _parse_json_object(raw: str, *, repair_transport: bool = False) -> dict[str, object]:
    if not isinstance(raw, str):
        raise ValueError("chat model did not return text")
    if repair_transport:
        try:
            return loads_one_json_object(
                raw,
                object_pairs_hook=_unique_stream_json_object,
                not_object_message="chat model did not return one JSON object",
                invalid_message="chat model did not return one JSON object",
                unclosed_fence_message="chat model returned an unclosed JSON fence",
            )
        except ValueError as exc:
            detail = str(exc)
            if "duplicated field" in detail or "duplicate field" in detail:
                raise
            raise ValueError("chat model did not return one JSON object") from exc
    candidate = raw.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) < 3 or not lines[-1].strip().startswith("```"):
            raise ValueError("chat model returned an unclosed JSON fence")
        candidate = "\n".join(lines[1:-1]).strip()
    try:
        value = json.loads(candidate, object_pairs_hook=_unique_stream_json_object)
    except json.JSONDecodeError as exc:
        raise ValueError("chat model did not return one JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("chat model did not return one JSON object")
    return value
