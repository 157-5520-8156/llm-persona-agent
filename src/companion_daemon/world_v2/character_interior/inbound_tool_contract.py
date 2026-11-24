from __future__ import annotations
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from os import getenv
from pathlib import Path
import re
from typing import Literal
from ..expression_draft import (
    ExpressionDraft,
    ExpressionDraftCapabilities,
    required_authored_expression_fields,
)
from ..json_wire_repair import loads_one_json_object
from ..private_turn_state import PrivateTurnState
from ..chat_life_intent_contract import LifeIntentDraft
from ..recall_audit import CharacterRecallRequest
from .inbound_appraisal_wire import AppraisalDraftWire
from .local_schema_references import expand_local_schema_references, factor_local_schema_references
from ..present_prompt import (
    SLIM_CONSIDER_KEYS,
    attach_hitchhiked_relationship_residue,
    compact_gate_recall_instruction,
    compile_slim_consider_payload,
    compile_slim_interior_envelope,
    reply_only_bubble_clause,
    reply_only_completion_clause,
)
InboundToolPhase = Literal["gate", "initial", "after_recall", "final"]
InboundToolTransport = Literal["atomic", "stream"]
InboundToolSchemaDialect = Literal["standard", "deepseek-strict"]
InboundAtomicEnvelopeVersion = Literal["1", "2", "3", "slim", "slim2", "slim3", "slim4"]
_CONTRACT_VERSION = "1"
_COMPACT_GATE_CONTRACT_VERSION = "2"
_REPLY_ONLY_APPRAISAL_FIELDS = (
    "appraise",
    "affect",
    "brief_rationale",
    "behavior_tendency",
    "stance",
    "display_strategy",
    "confidence",
)
_REPLY_ONLY_HEAD_FIELDS = (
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
)
_LOG = logging.getLogger(__name__)
_REJECTED_CARRIER_EXCERPT_CHARS = 800
_DEEPSEEK_STRICT_UNSUPPORTED_KEYS = frozenset(
    {
        "default",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "title",
        "uniqueItems",
    }
)
_DEEPSEEK_STRICT_FORMATS = frozenset({"email", "hostname", "ipv4", "ipv6", "uuid"})
def _rewrite_object_type_array(schema: dict[str, object]) -> dict[str, object]:
    type_value = schema.get("type")
    if not isinstance(type_value, list) or "object" not in type_value:
        return schema
    types: list[object] = []
    for item in type_value:
        if item not in types:
            types.append(item)
    object_schema = {key: value for key, value in schema.items() if key != "type"}
    object_schema["type"] = "object"
    variants: list[object] = []
    for item in types:
        if item == "object":
            variants.append(object_schema)
        else:
            variants.append({"type": item})
    if len(variants) == 1:
        first = variants[0]
        return first if isinstance(first, dict) else schema
    return {"anyOf": variants}
def _nullable_strict_schema(schema: object) -> object:
    if isinstance(schema, dict):
        schema = _rewrite_object_type_array(schema)
        if schema.get("type") == "null":
            return schema
        variants = schema.get("anyOf")
        if isinstance(variants, list) and any(
            isinstance(item, dict) and item.get("type") == "null" for item in variants
        ):
            return schema
    return {"anyOf": [schema, {"type": "null"}]}
def _enum_json_type(value: object) -> str | None:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return None
def _deepseek_strict_schema(value: object) -> object:
    if isinstance(value, list):
        return [_deepseek_strict_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    value = _rewrite_object_type_array(value)
    projected: dict[str, object] = {}
    for key, item in value.items():
        if key in _DEEPSEEK_STRICT_UNSUPPORTED_KEYS:
            continue
        if key == "format" and item not in _DEEPSEEK_STRICT_FORMATS:
            continue
        if key == "const":
            projected["enum"] = [item]
            continue
        projected[key] = _deepseek_strict_schema(item)
    properties = projected.get("properties")
    if not isinstance(properties, dict):
        return projected
    original_required = set(projected.get("required", ()))
    properties = {key: _deepseek_strict_schema(item) for key, item in properties.items()}
    projected["properties"] = properties
    branches = projected.get("anyOf")
    if isinstance(branches, list):
        projected_branches: list[object] = []
        for branch in branches:
            if not isinstance(branch, dict):
                projected_branches.append(branch)
                continue
            branch = dict(branch)
            branch.setdefault("type", "object")
            branch_properties = branch.get("properties")
            if not isinstance(branch_properties, dict):
                branch_properties = {}
            branch_properties = {
                key: _deepseek_strict_schema(item) for key, item in branch_properties.items()
            }
            for key, schema in properties.items():
                if key not in branch_properties:
                    branch_properties[key] = (
                        schema if key in original_required else _nullable_strict_schema(schema)
                    )
            branch["properties"] = branch_properties
            branch["required"] = list(properties)
            branch["additionalProperties"] = False
            projected_branches.append(branch)
        projected["anyOf"] = projected_branches
    projected["required"] = list(properties)
    projected["additionalProperties"] = False
    return projected
def _deepseek_documented_schema_subset(value: object) -> object:
    if isinstance(value, list):
        return [_deepseek_documented_schema_subset(item) for item in value]
    if not isinstance(value, dict):
        return value
    projected = {
        key: _deepseek_documented_schema_subset(item)
        for key, item in value.items()
        if key not in {"allOf", "not", "oneOf", "prefixItems"}
    }
    enum = projected.get("enum")
    if "type" not in projected and isinstance(enum, list) and enum:
        typed_values: dict[str, list[object]] = {}
        for item in enum:
            item_type = _enum_json_type(item)
            if item_type is None:
                break
            typed_values.setdefault(item_type, []).append(item)
        else:
            if len(typed_values) == 1:
                projected["type"] = next(iter(typed_values))
            else:
                projected.pop("enum", None)
                projected["anyOf"] = [
                    {"type": item_type, "enum": items} for item_type, items in typed_values.items()
                ]
    return projected
def deepseek_strict_tool_schema(value: object) -> object:
    return _deepseek_documented_schema_subset(_deepseek_strict_schema(value))
def _deepseek_strict_union_padding_is_empty(field: str, value: object) -> bool:
    if value is None:
        return True
    empty_padding: dict[str, object] = {
        "protocol": "",
        "appraisal_draft": {},
        "events": [],
        "full_turn_json": "",
        "expression_draft": {},
        "private_turn_state": {},
        "recall_request": {},
    }
    return field in empty_padding and value == empty_padding[field]
def normalize_compact_gate_transport(value: dict[str, object]) -> dict[str, object]:
    alias_key = next(
        (key for key in ("result_code", "result_mode") if key in value),
        None,
    )
    if alias_key is None:
        return value
    if "result_kind" in value or ("result_code" in value and "result_mode" in value):
        raise ValueError("compact gate carrier has ambiguous branch discriminators")
    if set(value) != {alias_key, "payload_json"}:
        raise ValueError("compact gate result_code alias has an invalid transport shape")
    kind = value.get(alias_key)
    if kind not in {"reply_only", "full_turn", "recall"}:
        raise ValueError("compact gate result_code alias is unavailable")
    return {"result_kind": kind, "payload_json": value["payload_json"]}
def _unique_compact_gate_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("compact gate carrier has a duplicate field")
        value[key] = item
    return value
def _record_rejected_compact_gate_carrier(
    reason: str,
    value: dict[str, object],
) -> None:
    extra_keys = sorted(set(value) - {"result_kind", "payload_json"})
    payload = value.get("payload_json")
    try:
        excerpt = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        excerpt = str(value)
    if len(excerpt) > _REJECTED_CARRIER_EXCERPT_CHARS:
        excerpt = excerpt[:_REJECTED_CARRIER_EXCERPT_CHARS]
    _LOG.warning(
        "compact gate carrier rejected reason=%s extra_keys=%s payload_json_type=%s excerpt=%s",
        reason,
        ",".join(extra_keys) or "-",
        type(payload).__name__,
        excerpt,
    )
    dump_path = getenv("WORLD_V2_COMPACT_GATE_REJECT_LOG")
    if dump_path:
        path = Path(dump_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {"reason": reason, "carrier": value},
                    ensure_ascii=False,
                    default=str,
                )
                + "\n"
            )
_COMPACT_GATE_TRANSPORT_KEYS = frozenset({"result_kind", "payload_json"})
_COMPACT_GATE_ENVELOPE_KEYS = frozenset({"protocol", "appraisal_draft", "events"})
_COMPACT_GATE_FOREIGN_CAPABILITY_KEYS = frozenset(
    {
        "recall_request",
        "full_turn_json",
        "expression_draft",
        "media_request",
        "media_source_refs",
        "leading_typing_beat",
    }
)
def _compact_gate_non_padding_items(value: dict[str, object]) -> dict[str, object]:
    cleaned: dict[str, object] = {}
    for key, item in value.items():
        if key == "result_kind":
            cleaned[key] = item
            continue
        if item is None:
            continue
        if _deepseek_strict_union_padding_is_empty(key, item):
            continue
        if key == "media_request" and item == "none":
            continue
        if key == "media_source_refs" and item == []:
            continue
        cleaned[key] = item
    return cleaned
def _loads_compact_gate_payload_object(payload_json: str) -> dict[str, object]:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("compact gate carrier payload has a duplicate field")
            result[key] = item
        return result
    def reject_constant(_value: str) -> object:
        raise ValueError("compact gate carrier payload has a non-JSON constant")
    try:
        payload = json.loads(
            payload_json,
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
    except json.JSONDecodeError:
        payload = None
    else:
        if not isinstance(payload, dict):
            raise ValueError("compact gate carrier payload must be one JSON object")
        return payload
    try:
        payload = loads_one_json_object(
            payload_json,
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
            not_object_message="compact gate carrier payload must be one JSON object",
            invalid_message="compact gate carrier payload_json is invalid",
        )
    except ValueError as exc:
        detail = str(exc)
        if "duplicate field" in detail or "non-JSON constant" in detail:
            raise
        raise ValueError("compact gate carrier payload_json is invalid") from exc
    _LOG.info("compact gate carrier payload_json accepted after transport-shape repair")
    return payload
def _expand_compact_gate_payload(value: dict[str, object]) -> dict[str, object]:
    value = normalize_compact_gate_transport(value)
    if "payload_json" not in value or (
        value.get("payload_json") is None and set(value) != {"result_kind", "payload_json"}
    ):
        return value
    cleaned = _compact_gate_non_padding_items(value)
    extras = set(cleaned) - _COMPACT_GATE_TRANSPORT_KEYS
    foreign = tuple(sorted(extras & _COMPACT_GATE_FOREIGN_CAPABILITY_KEYS))
    if foreign:
        _record_rejected_compact_gate_carrier(
            "compact gate carrier has cross-branch fields",
            value,
        )
        raise ValueError(
            "compact gate carrier has cross-branch fields keys=" + ",".join(foreign)
        )
    kind = cleaned.get("result_kind")
    payload_json = cleaned.get("payload_json")
    if kind not in {"reply_only", "full_turn", "recall"}:
        _record_rejected_compact_gate_carrier(
            "compact gate carrier result_kind is invalid",
            value,
        )
        raise ValueError("compact gate carrier result_kind is invalid")
    slim_extras = {
        key: cleaned[key] for key in extras if key in SLIM_CONSIDER_KEYS
    }
    envelope_extras = {
        key: cleaned[key] for key in extras if key in _COMPACT_GATE_ENVELOPE_KEYS
    }
    payload: object | None = None
    parse_error: ValueError | None = None
    if isinstance(payload_json, dict):
        payload = payload_json
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 131_072:
            raise ValueError("compact gate carrier payload_json exceeds its byte limit")
    elif isinstance(payload_json, str) and payload_json:
        try:
            payload_bytes = payload_json.encode("utf-8")
        except UnicodeEncodeError as exc:
            _record_rejected_compact_gate_carrier(
                "compact gate carrier payload_json is invalid",
                value,
            )
            raise ValueError("compact gate carrier payload_json is invalid") from exc
        if len(payload_bytes) > 131_072:
            raise ValueError("compact gate carrier payload_json exceeds its byte limit")
        try:
            payload = _loads_compact_gate_payload_object(payload_json)
        except ValueError as exc:
            if "duplicate field" in str(exc) or "non-JSON constant" in str(exc):
                raise
            parse_error = exc
    elif payload_json is not None:
        parse_error = ValueError("compact gate carrier payload_json is invalid")
    if payload is None:
        if set(envelope_extras) == _COMPACT_GATE_ENVELOPE_KEYS:
            payload = {
                key: envelope_extras[key] for key in ("protocol", "appraisal_draft", "events")
            }
        elif "messages" in slim_extras:
            payload = dict(slim_extras)
        else:
            _record_rejected_compact_gate_carrier(
                "compact gate carrier payload_json is invalid",
                value,
            )
            if parse_error is not None:
                raise ValueError("compact gate carrier payload_json is invalid") from parse_error
            raise ValueError("compact gate carrier payload_json is invalid")
    if not isinstance(payload, dict):
        raise ValueError("compact gate carrier payload must be one JSON object")
    payload = dict(payload)
    for key, item in slim_extras.items():
        payload.setdefault(key, item)
    node_count = 0
    def validate_bounds(item: object, *, depth: int) -> None:
        nonlocal node_count
        node_count += 1
        if node_count > 8_192 or depth > 32:
            raise ValueError("compact gate carrier payload exceeds structural bounds")
        if isinstance(item, dict):
            for child in item.values():
                validate_bounds(child, depth=depth + 1)
        elif isinstance(item, list):
            for child in item:
                validate_bounds(child, depth=depth + 1)
    validate_bounds(payload, depth=0)
    if "result_kind" in payload or "payload_json" in payload:
        raise ValueError("compact gate inner payload cannot own transport authority")
    slim_envelope = compile_slim_interior_envelope(payload, reply_only=(kind == "reply_only"))
    if slim_envelope is not None:
        payload = slim_envelope
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if kind in {"reply_only", "full_turn"}:
        if (
            set(payload) != {"protocol", "appraisal_draft", "events"}
            or payload.get("protocol") != "character-interior-events.1"
            or not isinstance(payload.get("appraisal_draft"), dict)
            or not isinstance(payload.get("events"), list)
        ):
            raise ValueError(
                f"compact gate {kind} carrier requires the exact event envelope "
                "keys=appraisal_draft,events,protocol "
                f"got={','.join(sorted(payload))}"
            )
    elif set(payload) != {"private_turn_state", "recall_request"}:
        raise ValueError("compact gate carrier requires the exact Recall envelope")
    appraisal = payload.get("appraisal_draft")
    if isinstance(appraisal, dict) and appraisal.get("life_intent") is not None:
        LifeIntentDraft.model_validate_json(json.dumps(appraisal["life_intent"]))
    if kind == "full_turn":
        if not isinstance(payload_json, str) or not payload_json:
            payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return {"result_kind": kind, "full_turn_json": payload_json}
    return {**payload, "result_kind": kind}
_ATOMIC_SLIM_TRANSPORT_KEYS = frozenset({"result_kind", "payload_json"})
_CLEAN_QQ_MSG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LEADING_REPLY_CQ_RE = re.compile(
    r"^\s*\[CQ:reply,id=(?:qq-message:)?([A-Za-z0-9_-]{1,64})\]\s*(.+)\Z",
    re.DOTALL,
)
_LEADING_VOICE_CQ_PREFIX_RE = re.compile(
    r"^\s*(?:\[CQ:voice\]|\[voice\]|\[语音\])\s*",
    re.IGNORECASE,
)
_COLLECT_STICKER_ALLOWED_KEYS = frozenset(
    {"attachment_ref", "source_image_ref", "sticker_note", "note", "mood_tag"}
)
_MAX_COLLECT_STICKERS_PER_TURN = 3


@dataclass(frozen=True, slots=True)
class CollectStickerRequest:
    attachment_ref: str
    sticker_note: str
    mood_tag: str = ""


def _normalize_clean_message_id(raw: object, *, field_name: str) -> str:
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} 必须是有效的单条消息 ID")
    if isinstance(raw, int):
        mid = str(raw)
    elif isinstance(raw, str):
        mid = raw.strip().removeprefix("qq-message:")
    else:
        raise ValueError(f"{field_name} 必须是有效的单条消息 ID")
    if not _CLEAN_QQ_MSG_ID_RE.match(mid):
        raise ValueError(f"{field_name} 必须是有效的单条消息 ID")
    return mid


def _canonicalize_single_slim_message(item: object) -> object:
    if isinstance(item, str):
        stripped = item.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
                parsed = parsed[0]
            if isinstance(parsed, dict) and (
                set(parsed)
                & {
                    "modality",
                    "voice",
                    "poke",
                    "recall_message_id",
                    "reply_to_message_id",
                    "reply_to",
                    "sticker_id",
                    "reaction_id",
                    "typing",
                }
            ):
                item = parsed
            else:
                return item
        else:
            return item
    if not isinstance(item, dict):
        return item

    # Clean up optional null padding fields that structured-output models sometimes emit.
    compact = {k: v for k, v in item.items() if v is not None}
    keys = set(compact)

    # 1. Explicit modality wrappers -> canonical slim shapes.
    modality = compact.get("modality")
    if isinstance(modality, str) and modality.strip():
        mod = modality.strip().lower()
        rest = {k: v for k, v in compact.items() if k != "modality"}
        if mod == "sticker" and set(rest) == {"sticker_id"}:
            return {"sticker_id": rest["sticker_id"]}
        if mod == "reaction" and set(rest) == {"reaction_id"}:
            return {"reaction_id": rest["reaction_id"]}
        if mod == "typing" and (
            not rest
            or rest == {"typing": True}
            or rest == {"state": "composing"}
        ):
            return {"typing": True}
        if mod == "poke" and (not rest or rest == {"poke": True}):
            return {"poke": True}
        if mod == "recall" and (
            set(rest) == {"recall_message_id"} or set(rest) == {"message_id"}
        ):
            raw_mid = rest.get("recall_message_id", rest.get("message_id"))
            mid = _normalize_clean_message_id(raw_mid, field_name="recall_message_id")
            return {"recall_message_id": mid}
        if mod == "voice":
            raw_v = rest.get("voice") if "voice" in rest else rest.get("text")
            reply_raw = rest.get("reply_to_message_id", rest.get("reply_to"))
            allowed_rest = {"voice", "text", "reply_to_message_id", "reply_to"}
            if (
                isinstance(raw_v, str)
                and raw_v.strip()
                and set(rest) <= allowed_rest
                and not ("voice" in rest and "text" in rest)
                and not ("reply_to_message_id" in rest and "reply_to" in rest)
            ):
                if reply_raw is not None:
                    mid = _normalize_clean_message_id(
                        reply_raw, field_name="reply_to_message_id"
                    )
                    spoken = _LEADING_VOICE_CQ_PREFIX_RE.sub("", raw_v.strip()).strip()
                    if not spoken:
                        raise ValueError("voice 气泡台词不能为空")
                    return f"[CQ:reply,id={mid}] [CQ:voice]{spoken}"
                compact = {"voice": raw_v.strip()}
                keys = {"voice"}
        if mod == "text":
            raw_t = rest.get("text")
            reply_raw = rest.get("reply_to_message_id", rest.get("reply_to"))
            allowed_rest = {"text", "reply_to_message_id", "reply_to"}
            if (
                isinstance(raw_t, str)
                and raw_t.strip()
                and set(rest) <= allowed_rest
                and not ("reply_to_message_id" in rest and "reply_to" in rest)
            ):
                if reply_raw is not None:
                    mid = _normalize_clean_message_id(
                        reply_raw, field_name="reply_to_message_id"
                    )
                    txt = raw_t.strip()
                    if _LEADING_REPLY_CQ_RE.match(txt):
                        return txt
                    return f"[CQ:reply,id={mid}] {txt}"
                return raw_t.strip()

    # 2. Structured quote-reply wrapper: {"reply_to_message_id": "...", "text"|"voice": "..."}
    if ("reply_to_message_id" in keys or "reply_to" in keys) and not (
        "reply_to_message_id" in keys and "reply_to" in keys
    ):
        reply_key = "reply_to_message_id" if "reply_to_message_id" in keys else "reply_to"
        other_keys = keys - {reply_key}
        if other_keys == {"text"} and isinstance(compact.get("text"), str) and compact["text"].strip():
            mid = _normalize_clean_message_id(compact[reply_key], field_name=reply_key)
            txt = compact["text"].strip()
            if _LEADING_REPLY_CQ_RE.match(txt):
                return txt
            return f"[CQ:reply,id={mid}] {txt}"
        if other_keys == {"voice"} and isinstance(compact.get("voice"), str) and compact["voice"].strip():
            mid = _normalize_clean_message_id(compact[reply_key], field_name=reply_key)
            spoken = _LEADING_VOICE_CQ_PREFIX_RE.sub("", compact["voice"].strip()).strip()
            if not spoken:
                raise ValueError("voice 气泡台词不能为空")
            return f"[CQ:reply,id={mid}] [CQ:voice]{spoken}"

    # 3. Voice object that already starts with [CQ:reply,id=...] -> put reply BEFORE [CQ:voice]
    if keys == {"voice"} and isinstance(compact.get("voice"), str):
        v_text = compact["voice"].strip()
        reply_m = _LEADING_REPLY_CQ_RE.match(v_text)
        if reply_m is not None:
            mid = reply_m.group(1)
            spoken = _LEADING_VOICE_CQ_PREFIX_RE.sub("", reply_m.group(2)).strip()
            if not spoken:
                raise ValueError("voice 气泡台词不能为空")
            return f"[CQ:reply,id={mid}] [CQ:voice]{spoken}"
        return {"voice": v_text}

    # 4. Recall object: normalize int or qq-message: prefixed ID cleanly
    if keys == {"recall_message_id"}:
        mid = _normalize_clean_message_id(
            compact["recall_message_id"], field_name="recall_message_id"
        )
        return {"recall_message_id": mid}

    return item


def _canonicalize_slim_crossmodal_messages(payload: dict[str, object]) -> dict[str, object]:
    raw_messages = payload.get("messages")
    if not isinstance(raw_messages, list):
        return payload
    canonical_messages = [_canonicalize_single_slim_message(item) for item in raw_messages]
    if canonical_messages == raw_messages:
        return payload
    return {**payload, "messages": canonical_messages}


def parse_collect_sticker_requests(
    payload: Mapping[str, object],
) -> tuple[CollectStickerRequest, ...]:
    has_single = "collect_sticker" in payload
    has_multi = "collect_stickers" in payload
    if has_single and has_multi:
        raise ValueError("collect_sticker 与 collect_stickers 不能同时填写")
    if not has_single and not has_multi:
        return ()
    raw_val = payload.get("collect_sticker") if has_single else payload.get("collect_stickers")
    if raw_val is None or raw_val is False or raw_val == [] or raw_val == {}:
        return ()
    if isinstance(raw_val, dict):
        items: list[object] = [raw_val]
    elif isinstance(raw_val, list):
        if len(raw_val) > _MAX_COLLECT_STICKERS_PER_TURN:
            raise ValueError(f"单轮 collect_sticker 最多收藏 {_MAX_COLLECT_STICKERS_PER_TURN} 张图片")
        items = list(raw_val)
    else:
        raise ValueError("collect_sticker 必须是对象或对象数组")
    parsed: list[CollectStickerRequest] = []
    seen_refs: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            raise ValueError("collect_sticker 项必须是 JSON 对象")
        unknown = set(entry) - _COLLECT_STICKER_ALLOWED_KEYS
        if unknown:
            raise ValueError(
                "collect_sticker 包含不支持的字段：" + ",".join(sorted(unknown))
            )
        if "attachment_ref" in entry and "source_image_ref" in entry:
            raise ValueError("collect_sticker 请只写 attachment_ref（不要同时写 source_image_ref）")
        if "sticker_note" in entry and "note" in entry:
            raise ValueError("collect_sticker 请只写 sticker_note（不要同时写 note）")
        raw_ref = entry.get("attachment_ref") if "attachment_ref" in entry else entry.get("source_image_ref")
        raw_note = entry.get("sticker_note") if "sticker_note" in entry else entry.get("note")
        raw_mood = entry.get("mood_tag", "")
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            raise ValueError("collect_sticker.attachment_ref 必须是非空图片引用")
        ref = raw_ref.strip()
        if not (ref.startswith("qq-attachment:image:") or ref.startswith("@r:")):
            raise ValueError("collect_sticker.attachment_ref 必须是收到的图片附件引用（qq-attachment:image:*）")
        if not isinstance(raw_note, str) or not raw_note.strip():
            raise ValueError("collect_sticker.sticker_note 必须是非空自用备注（1..64字）")
        note = " ".join(raw_note.replace("「", "“").replace("」", "”").split()).strip()
        if not (1 <= len(note) <= 64):
            raise ValueError("collect_sticker.sticker_note 长度须在 1..64 字符内")
        if raw_mood is None:
            mood = ""
        elif isinstance(raw_mood, str):
            mood = " ".join(raw_mood.replace("「", "“").replace("」", "”").split()).strip()
            if len(mood) > 24:
                raise ValueError("collect_sticker.mood_tag 长度不能超过 24 字符")
        else:
            raise ValueError("collect_sticker.mood_tag 必须是字符串")
        if ref not in seen_refs:
            seen_refs.add(ref)
            parsed.append(
                CollectStickerRequest(
                    attachment_ref=ref,
                    sticker_note=note,
                    mood_tag=mood,
                )
            )
    return tuple(parsed)


def extract_collect_sticker_requests_from_raw_tool_args(
    raw_arguments: str,
) -> tuple[CollectStickerRequest, ...]:
    if not isinstance(raw_arguments, str) or not raw_arguments.strip():
        return ()
    try:
        outer = json.loads(raw_arguments)
    except ValueError:
        return ()
    if not isinstance(outer, dict):
        return ()
    if isinstance(outer.get("result"), dict):
        outer = outer["result"]
    if outer.get("result_kind") == "recall":
        return ()
    payload_json = outer.get("payload_json")
    if isinstance(payload_json, str) and payload_json.strip():
        try:
            inner = _loads_compact_gate_payload_object(payload_json)
        except ValueError:
            return ()
        return parse_collect_sticker_requests(inner)
    if isinstance(payload_json, dict):
        return parse_collect_sticker_requests(payload_json)
    return parse_collect_sticker_requests(outer)


def expand_atomic_slim_payload(
    value: dict[str, object],
    *,
    recall_allowed: bool,
    allow_nontext: bool = False,
    require_media_choice: bool = False,
) -> dict[str, object]:
    if not (_ATOMIC_SLIM_TRANSPORT_KEYS <= set(value)):
        raise ValueError("atomic slim transport envelope is ambiguous")
    kind = value.get("result_kind")
    kinds = {"decision", "recall"} if recall_allowed else {"decision"}
    if kind not in kinds:
        raise ValueError("atomic slim result_kind is missing or unavailable")
    extras = set(value) - _ATOMIC_SLIM_TRANSPORT_KEYS
    if extras:
        allowed_outer_slim = SLIM_CONSIDER_KEYS | {
            "collect_sticker",
            "collect_stickers",
            "plan_response",
            "life_intent",
            "deltas",
            "suggested_deltas",
        }
        if kind != "decision" or not (extras <= allowed_outer_slim):
            raise ValueError("atomic slim transport envelope is ambiguous")
    payload_json = value.get("payload_json")
    if isinstance(payload_json, dict):
        encoded = json.dumps(payload_json, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 131_072:
            raise ValueError("atomic slim payload_json exceeds its byte limit")
        payload = dict(payload_json)
    elif isinstance(payload_json, str) and payload_json:
        if len(payload_json.encode("utf-8")) > 131_072:
            raise ValueError("atomic slim payload_json exceeds its byte limit")
        payload = _loads_compact_gate_payload_object(payload_json)
    else:
        raise ValueError("atomic slim payload_json must be one JSON object string")
    if _ATOMIC_SLIM_TRANSPORT_KEYS & set(payload):
        raise ValueError("atomic slim inner payload cannot own transport authority")
    if extras:
        payload = dict(payload)
        for key in extras:
            if key in payload and payload[key] != value[key]:
                raise ValueError("atomic slim transport envelope is ambiguous")
            payload.setdefault(key, value[key])
    if kind == "recall":
        if set(payload) != {"private_turn_state", "recall_request"}:
            raise ValueError("atomic slim recall carrier requires the exact Recall envelope")
        request = payload.get("recall_request")
        if isinstance(request, dict):
            request = dict(request)
            for field in ("memory_kinds", "link_refs"):
                values = request.get(field)
                if isinstance(values, list) and all(isinstance(v, str) for v in values):
                    request[field] = sorted(set(values))
            payload = {**payload, "recall_request": request}
        return {"result_kind": "recall", **payload}
    # Validate optional collect_sticker capability and strip before slim compiler.
    parse_collect_sticker_requests(payload)
    if "collect_sticker" in payload or "collect_stickers" in payload:
        payload = {
            k: v
            for k, v in payload.items()
            if k not in {"collect_sticker", "collect_stickers"}
        }
    payload = _canonicalize_slim_crossmodal_messages(payload)
    if require_media_choice:
        if set(payload) == {"appraisal_draft", "expression_draft"}:
            expression = payload.get("expression_draft")
            choice = expression.get("media_request") if isinstance(expression, dict) else None
            if not isinstance(choice, str) or choice not in {"none", "consider_available_candidate"}:
                raise ValueError("本轮媒体能力可用，请在 expression_draft 明确选择 media_request；宿主不会替你选择。")
        else:
            if "photo" not in payload or payload.get("photo") is None:
                payload = {**payload, "photo": False}
            else:
                photo = payload.get("photo")
                if type(photo) is not bool and not (isinstance(photo, str) and photo.strip()):
                    raise ValueError("本轮媒体能力可用，请明确填写 photo=true、photo=false 或你选择的来源 ref；宿主不会替你选择。")
    compiled = compile_slim_consider_payload(payload, allow_nontext=allow_nontext)
    if compiled is None:
        if set(payload) == {"appraisal_draft", "expression_draft"}:
            return {"result_kind": "decision", **payload}
        if (
            isinstance(payload, dict)
            and "messages" not in payload
            and payload.get("protocol") != "character-interior-events.1"
            and not (
                isinstance(payload.get("expression_draft"), dict)
                and isinstance(payload.get("appraisal_draft"), dict)
            )
        ):
            raise ValueError(
                'payload_json 缺少必填数组键 "messages"（发送气泡请写数组，保持沉默请显式写 "messages": []，宿主不会替你补写）。'
            )
        raise ValueError("atomic slim decision carrier must be one slim consider object")
    compiled = attach_hitchhiked_relationship_residue(compiled, authored=payload)
    return {"result_kind": "decision", **compiled}
def _atomic_slim_tool_description(*, recall_allowed: bool, include_stance: bool = False) -> str:
    stance_prefix = "my_state, my_stance, " if include_stance else ""
    message_tail = (
        "the messages you choose to send now (or an empty array for silence), photo (when media is available), "
        if include_stance
        else "the messages you choose to send now (or an empty array for silence), my_state, photo (when media is available), "
    )
    return (
        "One character decision for this pinned turn. Call the required function once. "
        "Choose result_kind and put the complete chosen object in payload_json as one "
        "JSON string. "
        f"result_kind=decision carries your slim decision object: {stance_prefix}"
        + message_tail
        + "and any optional fields the system prompt lists (meaning_of_this, world_claims, affect, afterthought, wait, come_back, life_intent for a self-directed future plan, and about_us/why_us/us_deltas when a relationship shifts). "
        + (
            "result_kind=recall is available on this turn and carries exactly "
            "private_turn_state plus recall_request; choose it only when you want one "
            "read-only lookup before deciding. "
            if recall_allowed
            else "result_kind=recall is not available on this turn. "
        )
        + "The host does not classify by topic, length, complexity, or keywords, and does "
        "not choose the branch or any field inside it."
    )
def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _inline_refs(schema: object, definitions: dict[str, object]) -> object:
    if isinstance(schema, list):
        return [_inline_refs(item, definitions) for item in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        target = definitions.get(ref.removeprefix("#/$defs/"))
        if target is None:
            raise ValueError(f"unresolved canonical schema ref: {ref}")
        return _inline_refs(target, definitions)
    return {
        key: _inline_refs(value, definitions)
        for key, value in schema.items()
        if key not in {"$defs", "title", "default"}
    }
def _provider_schema(model_type: object) -> dict[str, object]:
    model_json_schema = getattr(model_type, "model_json_schema")
    generated = model_json_schema(mode="validation")
    if not isinstance(generated, dict):
        raise TypeError("canonical wire schema must be an object")
    definitions = generated.get("$defs")
    if not isinstance(definitions, dict):
        definitions = {}
    converted = _inline_refs(generated, definitions)
    if not isinstance(converted, dict):
        raise TypeError("provider wire schema must be an object")
    def strip_new_field(node):
        if isinstance(node,dict):
            props=node.get("properties",{})
            if "life_intent" in props:
                props.pop("plan_response", None)
                if "required" in node:
                    node["required"] = [k for k in node["required"] if k != "plan_response"]
            if "execution_scope" in props and "intention" in props:
                props.pop("location_ref", None)
                if "required" in node:
                    node["required"] = [k for k in node["required"] if k != "location_ref"]
            if "modality" in props and "sticker_id" in props:
                props.pop("afterthought_delay_seconds", None)
                if "required" in node:
                    node["required"] = [
                        k for k in node["required"] if k != "afterthought_delay_seconds"
                    ]
            if (
                "hoped_response" in props
                and "wait_seconds" in props
                and "expires_after_seconds" in props
            ):
                if isinstance(props["wait_seconds"], dict):
                    props["wait_seconds"]["minimum"] = 30
                if isinstance(props["expires_after_seconds"], dict):
                    props["expires_after_seconds"]["minimum"] = 60
            elif (
                "thought" in props
                and "wait_seconds" in props
                and "expires_after_seconds" in props
            ):
                if isinstance(props["wait_seconds"], dict):
                    props["wait_seconds"]["minimum"] = 30
                    props["wait_seconds"]["maximum"] = 86400
                if isinstance(props["expires_after_seconds"], dict):
                    props["expires_after_seconds"]["minimum"] = 60
                    props["expires_after_seconds"]["maximum"] = 172800
            for item in node.values():
                strip_new_field(item)
        elif isinstance(node, list):
            for item in node:
                strip_new_field(item)
    strip_new_field(converted)
    return converted
def _legacy_recall_provider_schema() -> dict[str, object]:
    schema = _provider_schema(CharacterRecallRequest)
    for field in ("knowledge_as_of", "story_window", "episode_window"):
        schema["properties"].pop(field)
    return schema
def _non_null_schema(schema: object, *, field_name: str) -> dict[str, object]:
    if not isinstance(schema, dict):
        raise ValueError(f"{field_name} canonical schema is not an object")
    variants = schema.get("anyOf")
    if not isinstance(variants, list):
        if schema.get("type") == "null":
            raise ValueError(f"{field_name} canonical schema has no non-null branch")
        return deepcopy(schema)
    non_null = [
        deepcopy(item) for item in variants if isinstance(item, dict) and item.get("type") != "null"
    ]
    if len(non_null) != 1:
        raise ValueError(f"{field_name} canonical schema has an ambiguous non-null branch")
    return non_null[0]
def _reply_only_appraisal_schema() -> dict[str, object]:
    canonical = _provider_schema(AppraisalDraftWire)
    canonical_properties = canonical.get("properties")
    if not isinstance(canonical_properties, dict):
        raise ValueError("AppraisalDraft canonical schema has no properties")
    forbidden = {
        "relationship_signal",
        "relationship_commitment",
        "interaction_act",
    }
    properties = {
        field: deepcopy(schema)
        for field, schema in canonical_properties.items()
        if field not in forbidden
    }
    meanings = properties.get("meanings")
    meaning_variants = meanings.get("anyOf") if isinstance(meanings, dict) else None
    meaning_array = (
        next(
            (
                item
                for item in meaning_variants
                if isinstance(item, dict) and item.get("type") == "array"
            ),
            None,
        )
        if isinstance(meaning_variants, list)
        else None
    )
    meaning_items = meaning_array.get("items") if isinstance(meaning_array, dict) else None
    meaning_properties = (
        meaning_items.get("properties") if isinstance(meaning_items, dict) else None
    )
    if isinstance(meaning_properties, dict):
        meaning_properties["confidence"] = {"type": "number"}
    attribution = properties.get("attribution")
    attribution_variants = attribution.get("anyOf") if isinstance(attribution, dict) else None
    if isinstance(attribution_variants, list):
        for item in attribution_variants:
            if isinstance(item, dict) and item.get("type") == "string":
                item.pop("enum", None)
    components = properties.get("components")
    component_variants = components.get("anyOf") if isinstance(components, dict) else None
    component_array = (
        next(
            (
                item
                for item in component_variants
                if isinstance(item, dict) and item.get("type") == "array"
            ),
            None,
        )
        if isinstance(component_variants, list)
        else None
    )
    component_items = component_array.get("items") if isinstance(component_array, dict) else None
    component_properties = (
        component_items.get("properties") if isinstance(component_items, dict) else None
    )
    component_required = (
        component_items.get("required") if isinstance(component_items, dict) else None
    )
    if isinstance(component_properties, dict):
        component_properties.pop("component_id", None)
        component_properties["dimension"] = {"type": "string"}
    if isinstance(component_required, list):
        component_items["required"] = [
            field for field in component_required if field != "component_id"
        ]
    return {
        "type": "object",
        "properties": properties,
        "required": list(_REPLY_ONLY_APPRAISAL_FIELDS),
        "additionalProperties": False,
    }
def _reply_only_stream_events_schema(
    *,
    response_expectation_assessment_required: bool,
) -> dict[str, object]:
    expression_schema = _provider_schema(ExpressionDraft)
    expression_properties = expression_schema.get("properties")
    if not isinstance(expression_properties, dict):
        raise ValueError("ExpressionDraft canonical schema has no properties")
    def expression_field(name: str) -> dict[str, object]:
        schema = expression_properties.get(name)
        if not isinstance(schema, dict):
            raise ValueError(f"ExpressionDraft canonical schema has no {name}")
        return deepcopy(schema)
    private_turn_state = _non_null_schema(
        expression_field("private_turn_state"),
        field_name="private_turn_state",
    )
    assessment = expression_field("response_expectation_assessment")
    if response_expectation_assessment_required:
        assessment = _non_null_schema(
            assessment,
            field_name="response_expectation_assessment",
        )
    beats_schema = expression_properties.get("beats")
    beat_items = beats_schema.get("items") if isinstance(beats_schema, dict) else None
    beat_properties = beat_items.get("properties") if isinstance(beat_items, dict) else None
    beat_text = beat_properties.get("text") if isinstance(beat_properties, dict) else None
    media_source_refs = expression_field("media_source_refs")
    media_source_refs["maxItems"] = 0
    properties: dict[str, object] = {
        "type": {"type": "string", "enum": ["head"]},
        "private_turn_state": private_turn_state,
        "timing_choice": {"type": "string", "enum": ["now"]},
        "turn_posture": {
            "enum": [None, "continue", "interject"],
        },
        "cadence": expression_field("cadence"),
        "beat": {
            "type": "object",
            "properties": {
                "modality": {"type": "string", "enum": ["text"]},
                "text": _non_null_schema(
                    beat_text,
                    field_name="beat.text",
                ),
            },
            "required": ["modality", "text"],
            "additionalProperties": False,
        },
        "stance": expression_field("stance"),
        "brief_rationale": expression_field("brief_rationale"),
        "confidence": expression_field("confidence"),
        "response_expectation": expression_field("response_expectation"),
        "response_expectation_assessment": assessment,
        "revisit": expression_field("revisit"),
        "world_claims": expression_field("world_claims"),
        "media_request": {"type": "string", "enum": ["none"]},
        "media_source_refs": media_source_refs,
    }
    if tuple(properties) != _REPLY_ONLY_HEAD_FIELDS:
        raise AssertionError("reply-only head field inventory drifted")
    head = {
        "type": "object",
        "properties": properties,
        "required": list(_REPLY_ONLY_HEAD_FIELDS),
        "additionalProperties": False,
    }
    end = {
        "type": "object",
        "properties": {"type": {"type": "string", "enum": ["end"]}},
        "required": ["type"],
        "additionalProperties": False,
    }
    return {
        "type": "array",
        "minItems": 2,
        "maxItems": 2,
        "items": {"anyOf": [head, end]},
    }
def _capability_expression_schema(
    capabilities: ExpressionDraftCapabilities,
    *,
    require_turn_posture: bool,
) -> dict[str, object]:
    schema = _provider_schema(ExpressionDraft)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise ValueError("ExpressionDraft canonical schema has no properties")
    beats = properties.get("beats")
    if not isinstance(beats, dict) or not isinstance(beats.get("items"), dict):
        raise ValueError("ExpressionDraft canonical schema has no beats items")
    beats["maxItems"] = capabilities.max_beats
    beat_properties = beats["items"].get("properties")
    if not isinstance(beat_properties, dict):
        raise ValueError("ExpressionDraft beat schema has no properties")
    modality = beat_properties.get("modality")
    if not isinstance(modality, dict):
        raise ValueError("ExpressionDraft beat schema has no modality")
    modality["enum"] = list(capabilities.modalities)
    media_request = properties.get("media_request")
    if not isinstance(media_request, dict):
        raise ValueError("ExpressionDraft canonical schema has no media_request")
    media_request["enum"] = (
        ["none", "consider_available_candidate"]
        if capabilities.media_request_mode == "candidate_only"
        else ["none"]
    )
    def constrain_option_ids(field: object, option_ids: list[str]) -> None:
        if not isinstance(field, dict) or not option_ids:
            return
        variants = field.get("anyOf")
        if isinstance(variants, list):
            for variant in variants:
                if isinstance(variant, dict) and variant.get("type") == "string":
                    variant["enum"] = option_ids
                    return
        if field.get("type") == "string":
            field["enum"] = option_ids
    constrain_option_ids(
        beat_properties.get("reaction_id"),
        [item.option_id for item in capabilities.reaction_options],
    )
    constrain_option_ids(
        beat_properties.get("sticker_id"),
        [item.option_id for item in capabilities.sticker_options],
    )
    later_beats = deepcopy(beats)
    later_beats["maxItems"] = capabilities.max_later_beats
    later_properties = later_beats["items"].get("properties")
    if not isinstance(later_properties, dict) or not isinstance(
        later_properties.get("modality"), dict
    ):
        raise ValueError("ExpressionDraft later beat schema has no modality")
    later_properties["modality"]["enum"] = [
        m for m in ("text", "sticker") if m in capabilities.modalities
    ] or ["text"]
    required = required_authored_expression_fields(
        capabilities=capabilities,
        require_turn_posture=require_turn_posture,
    )
    required = required | {"world_claims"}
    if capabilities.private_turn_state_mode == "required":
        required = required | {"private_turn_state"}
    schema["required"] = sorted(required)
    no_due_window = {
        "delay_seconds": {"type": "null"},
        "expires_after_seconds": {"type": "null"},
    }
    schema["anyOf"] = [
        {
            "properties": {
                "timing_choice": {"enum": ["now"]},
                "beats": beats,
                "turn_posture": {"enum": [None, "continue", "interject", "supersede"]},
                **no_due_window,
            }
        },
        {
            "properties": {
                "timing_choice": {"enum": ["later"]},
                "beats": later_beats,
                "turn_posture": {"enum": [None, "yield", "continue", "supersede"]},
                "revisit": {"type": "null"},
            }
        },
        {
            "properties": {
                "timing_choice": {"enum": ["silent"]},
                "beats": {**deepcopy(beats), "maxItems": 0},
                "turn_posture": {"enum": [None, "yield", "continue", "supersede"]},
                "response_expectation": {"type": "null"},
                **no_due_window,
            }
        },
    ]
    return schema
@dataclass(frozen=True)
class InboundToolContractIdentity:
    contract_id: str
    phase: InboundToolPhase
    transport: InboundToolTransport
    schema_dialect: InboundToolSchemaDialect
    tool_name: str
    version: str
    schema_sha256: str
    capabilities_sha256: str
    contract_sha256: str
    def request_identity_material(self) -> dict[str, str]:
        return {
            "contract_id": self.contract_id,
            "phase": self.phase,
            "transport": self.transport,
            "schema_dialect": self.schema_dialect,
            "tool_name": self.tool_name,
            "version": self.version,
            "schema_sha256": self.schema_sha256,
            "capabilities_sha256": self.capabilities_sha256,
            "contract_sha256": self.contract_sha256,
        }
def _unique_atomic_v2_object(
    pairs: list[tuple[str, object]], *, version: str = "2",
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"atomic v{version} transport contains a duplicate field")
        value[key] = item
    return value
def _strict_envelope_field_failure(
    value: dict[str, object], expected_fields: set[str], *, location: str
) -> str:
    missing = sorted(expected_fields - value.keys())
    extra = sorted(value.keys() - expected_fields)
    shown = extra[:8]
    def literal(items: list[str]) -> str:
        return json.dumps(items, ensure_ascii=True, separators=(",", ":"))
    return (
        f"DeepSeek strict transport envelope shape invalid at {location}: "
        f"missing_fields={literal(missing)}; "
        f"extra_fields={literal([name[:48] for name in shown])}; "
        f"extra_fields_omitted={len(extra) - len(shown)}; "
        f"extra_fields_truncated={sum(len(name) > 48 for name in shown)}. "
        "Only transport shape was checked; no character choice was evaluated."
    )
@dataclass(frozen=True)
class InboundToolContract:
    phase: InboundToolPhase
    transport: InboundToolTransport
    capabilities: ExpressionDraftCapabilities
    recall_allowed: bool
    require_turn_posture: bool
    provider_tools: tuple[dict[str, object], ...]
    provider_tool_choice: dict[str, object]
    identity: InboundToolContractIdentity
    wrapped_result_fields: tuple[str, ...] | None = None
    native_slim_core: bool = False
    def with_plan_management(self, management):
        from dataclasses import replace
        from ..chat_life_intent_contract import PlanResponseDraft
        from ..world_plan_management import validate_capability
        validate_capability(management)
        choice = _provider_schema(PlanResponseDraft)
        choice["properties"]["plan_id"] = {
            "type": "string",
            "enum": [p["plan_id"] for p in management["plans"]],
        }
        if self.identity.schema_dialect == "deepseek-strict":
            choice = deepseek_strict_tool_schema(choice)
        tools = deepcopy(self.provider_tools)
        def inject(node):
            if isinstance(node, dict):
                props = node.get("properties", {})
                if "life_intent" in props:
                    props["plan_response"] = {"anyOf": [deepcopy(choice), {"type": "null"}]}
                    if "life_intent" in node.get("required", []):
                        node["required"].append("plan_response")
                    return
                for item in node.values():
                    inject(item)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    inject(item)
        inject(tools)
        schema_hash = (
            "sha256:"
            + sha256(_canonical_json(tools[0]["function"]["parameters"]).encode()).hexdigest()
        )
        identity = replace(
            self.identity,
            schema_sha256=schema_hash,
            contract_sha256="sha256:"
            + sha256(
                _canonical_json(
                    {
                        "original": self.identity.contract_sha256,
                        "plan_management": management,
                        "schema": schema_hash,
                    }
                ).encode()
            ).hexdigest(),
        )
        return replace(self, provider_tools=tools, identity=identity)
    def required_null_padding_paths(self) -> dict[str, tuple[str, ...]]:
        if self.wrapped_result_fields is None or self.identity.version == "3":
            return {}
        try:
            branches = self.provider_tools[0]["function"]["parameters"]["properties"][
                "result"
            ]["anyOf"]
            if not isinstance(branches, list) or not branches:
                raise ValueError("atomic v2 padding schema has no branches")
            padding: dict[str, tuple[str, ...]] = {}
            for branch in branches:
                properties = branch["properties"]
                required = branch["required"]
                kinds = properties["result_kind"]["enum"]
                if (
                    not isinstance(properties, dict)
                    or not isinstance(required, list)
                    or any(not isinstance(key, str) for key in required)
                    or not isinstance(kinds, list)
                    or len(kinds) != 1
                    or not isinstance(kinds[0], str)
                    or kinds[0] in padding
                ):
                    raise ValueError("atomic v2 padding schema branch is invalid")
                if kinds[0] == "recall" and not self.recall_allowed:
                    continue
                padding[kinds[0]] = tuple(sorted(
                    f"$.result.{key}" for key in required
                    if properties[key] == {"type": "null"}
                ))
            return padding
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError("atomic v2 padding schema is unavailable") from exc
    def result_branch_fields(self) -> dict[str, tuple[str, ...]]:
        if self.identity.version != "3":
            raise ValueError("branch-local fields require atomic v3")
        parameters = self.provider_tools[0]["function"]["parameters"]
        if "$def" in parameters:
            parameters = expand_local_schema_references(parameters)
        branches = parameters["properties"]["result"]["anyOf"]
        return {
            branch["properties"]["result_kind"]["enum"][0]: tuple(branch["required"])
            for branch in branches
        }
    def unwrap(self, raw_arguments: str) -> str:
        if self.identity.version in {"slim", "slim2", "slim3", "slim4"}:
            try:
                value = json.loads(raw_arguments, object_pairs_hook=_unique_compact_gate_object)
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("forced transport must be one JSON object") from exc
            if not isinstance(value, dict):
                raise ValueError("forced transport must be one JSON object")
            if self.native_slim_core:
                from .slim_native_core import decode
                value = decode(value, recall_allowed=self.recall_allowed)
            inner = expand_atomic_slim_payload(
                value, recall_allowed=self.recall_allowed,
                allow_nontext=self.identity.version in {"slim2", "slim3", "slim4"},
                require_media_choice=(self.identity.version in {"slim3", "slim4"} and self.capabilities.media_request_mode == "candidate_only"),
            )
            inner.pop("result_kind")
            return json.dumps(inner, ensure_ascii=False, separators=(",", ":"))
        try:
            value = (
                json.loads(raw_arguments, object_pairs_hook=lambda pairs: _unique_atomic_v2_object(
                    pairs, version=self.identity.version,
                ))
                if self.wrapped_result_fields is not None
                else json.loads(raw_arguments)
            )
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("forced transport must be one JSON object") from exc
        if not isinstance(value, dict):
            raise ValueError("forced transport must be one JSON object")
        if self.wrapped_result_fields is not None:
            if set(value) != {"result"}:
                raise ValueError(
                    _strict_envelope_field_failure(value, {"result"}, location="$")
                )
            if not isinstance(value["result"], dict):
                raise ValueError(
                    "DeepSeek strict transport envelope shape invalid at $.result: "
                    "expected object. Only transport shape was checked; "
                    "no character choice was evaluated."
                )
            value = value["result"]
        kind = value.get("result_kind")
        if self.identity.schema_dialect == "deepseek-strict":
            parameters = self.provider_tools[0]["function"].get("parameters")
            properties = parameters.get("properties") if isinstance(parameters, dict) else None
            if self.identity.version == "3":
                fields = self.result_branch_fields().get(kind) if isinstance(kind, str) else None
                if fields is None:
                    raise ValueError("forced transport result_kind is missing or unavailable")
                expected_fields = set(fields)
            elif self.wrapped_result_fields is not None:
                expected_fields = set(self.wrapped_result_fields)
            else:
                expected_fields = set(properties) if isinstance(properties, dict) else None
            location = "$.result" if self.wrapped_result_fields is not None else "$"
            if expected_fields is None:
                raise ValueError(
                    f"DeepSeek strict transport envelope shape invalid at {location}: "
                    "expected field inventory is unavailable"
                )
            if set(value) != expected_fields:
                raise ValueError(
                    _strict_envelope_field_failure(value, expected_fields, location=location)
                )
            if self.identity.version != "3":
                value = {
                    key: item
                    for key, item in value.items()
                    if key == "result_kind" or not _deepseek_strict_union_padding_is_empty(key, item)
                }
        if kind in {"decision", "reply_only"}:
            if kind == "reply_only" and self.transport != "stream":
                raise ValueError("forced reply-only transport is unavailable")
            expected = (
                {"result_kind", "appraisal_draft", "expression_draft"}
                if self.transport == "atomic"
                else {"result_kind", "protocol", "appraisal_draft", "events"}
            )
            if set(value) != expected:
                raise ValueError("forced character transport envelope is ambiguous")
        elif kind == "recall":
            if not self.recall_allowed:
                raise ValueError("forced recall transport is unavailable")
            allowed = {
                frozenset({"result_kind", "recall_request"}),
                frozenset({"result_kind", "private_turn_state", "recall_request"}),
            }
            if self.capabilities.private_turn_state_mode == "required":
                allowed = {frozenset({"result_kind", "private_turn_state", "recall_request"})}
            if frozenset(value) not in allowed:
                raise ValueError("forced recall transport envelope is ambiguous")
        else:
            raise ValueError("forced transport result_kind is missing or invalid")
        return json.dumps(
            {key: item for key, item in value.items() if key != "result_kind"},
            ensure_ascii=False,
            separators=(",", ":"),
        )
@dataclass(frozen=True)
class InboundGateToolContract:
    capabilities: ExpressionDraftCapabilities
    recall_allowed: bool
    provider_tools: tuple[dict[str, object], ...]
    provider_tool_choice: dict[str, object]
    identity: InboundToolContractIdentity
    with_plan_management = InboundToolContract.with_plan_management
    def decode(self, raw_arguments: str) -> dict[str, object]:
        try:
            value = json.loads(
                raw_arguments,
                object_pairs_hook=_unique_compact_gate_object,
            )
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("compact gate transport must be one JSON object") from exc
        if not isinstance(value, dict):
            raise ValueError("compact gate transport must be one JSON object")
        value = _expand_compact_gate_payload(value)
        kind = value.get("result_kind")
        expected = {
            "reply_only": {
                "result_kind",
                "protocol",
                "appraisal_draft",
                "events",
            },
            "full_turn": {"result_kind", "full_turn_json"},
            "recall": {
                "result_kind",
                "private_turn_state",
                "recall_request",
            },
        }.get(str(kind))
        if expected is None or (kind == "recall" and not self.recall_allowed):
            raise ValueError("compact gate result_kind is unavailable")
        if set(value) != expected:
            raise ValueError("compact gate transport envelope is ambiguous")
        return value
class InboundToolContracts:
    def __init__(self, *, native_slim_core=False):
        if type(native_slim_core) is not bool:
            raise TypeError("native slim core flag must be a boolean")
        self._native_slim_core = native_slim_core
    def _atomic_slim_contract(
        self,
        *,
        phase: InboundToolPhase,
        capabilities: ExpressionDraftCapabilities,
        recall_allowed: bool,
        tool_name: str,
        schema_dialect: InboundToolSchemaDialect,
        version: str = "slim",
    ) -> InboundToolContract:
        kinds = ["decision", "recall"] if recall_allowed else ["decision"]
        parameters: dict[str, object] = {
            "type": "object",
            "properties": {
                "result_kind": {"type": "string", "enum": kinds},
                "payload_json": {"type": "string"},
            },
            "required": ["result_kind", "payload_json"],
            "additionalProperties": False,
        }
        if self._native_slim_core:
            from .slim_native_core import parameters as native_parameters
            parameters = native_parameters(recall_allowed=recall_allowed)
            tool_name += "_core"
        function: dict[str, object] = {
            "name": tool_name,
            "description": _atomic_slim_tool_description(
                recall_allowed=recall_allowed,
                include_stance=(version == "slim4"),
            ),
            "parameters": parameters,
        }
        if self._native_slim_core:
            function["description"] = (
                "Choose one character branch under result. Decision: author the four native core fields, "
                "plus selected optional capabilities as extras_json ({} when none). Recall: use the existing "
                "payload_json lookup envelope. Never put core fields inside extras_json. The host supplies no semantic choice."
            )
        if schema_dialect == "deepseek-strict":
            function["strict"] = True
        provider_tools = ({"type": "function", "function": function},)
        schema_digest = "sha256:" + sha256(_canonical_json(parameters).encode("utf-8")).hexdigest()
        capabilities_digest = (
            "sha256:"
            + sha256(_canonical_json(capabilities.model_dump(mode="json")).encode("utf-8")).hexdigest()
        )
        contract_digest = (
            "sha256:"
            + sha256(
                _canonical_json(
                    {
                        "phase": phase,
                        "transport": "atomic",
                        "schema_dialect": schema_dialect,
                        "recall_allowed": recall_allowed,
                        "schema_sha256": schema_digest,
                        "capabilities_sha256": capabilities_digest,
                        "tool_name": tool_name,
                    }
                ).encode("utf-8")
            ).hexdigest()
        )
        identity = InboundToolContractIdentity(
            contract_id="character-inbound-slim-atomic",
            phase=phase,
            transport="atomic",
            schema_dialect=schema_dialect,
            tool_name=tool_name,
            version=version,
            schema_sha256=schema_digest,
            capabilities_sha256=capabilities_digest,
            contract_sha256=contract_digest,
        )
        return InboundToolContract(
            phase=phase,
            transport="atomic",
            capabilities=capabilities,
            recall_allowed=recall_allowed,
            require_turn_posture=False,
            provider_tools=provider_tools,
            provider_tool_choice={"type": "function", "function": {"name": tool_name}},
            identity=identity,
            wrapped_result_fields=None,
            native_slim_core=self._native_slim_core,
        )
    def compact_gate_for(
        self,
        *,
        capabilities: ExpressionDraftCapabilities,
        recall_allowed: bool,
        response_expectation_assessment_required: bool = False,
        schema_dialect: InboundToolSchemaDialect = "standard",
    ) -> InboundGateToolContract:
        if schema_dialect not in {"standard", "deepseek-strict"}:
            raise ValueError("unsupported inbound tool schema dialect")
        if "text" not in capabilities.modalities or capabilities.max_beats < 1:
            raise ValueError("compact inbound gate requires one available text beat")
        result_kinds = ["reply_only", "full_turn", "recall"]
        parameters: dict[str, object] = {
            "type": "object",
            "properties": {
                "result_kind": {"type": "string", "enum": result_kinds},
                "payload_json": {"type": "string"},
            },
            "required": ["result_kind", "payload_json"],
            "additionalProperties": False,
        }
        tool_name = f"character_inbound_compact_gate_v{_COMPACT_GATE_CONTRACT_VERSION}"
        function: dict[str, object] = {
            "name": tool_name,
            "description": (
                "Choose the minimum sufficient branch that losslessly represents the external "
                "effect you choose. "
                + reply_only_completion_clause()
                + ". "
                + reply_only_bubble_clause()
                + " It supports a canonical "
                "appraisal and affect lifecycle: "
                "brief_rationale, behavior_tendency, stance, display_strategy, and confidence; "
                "appraise and affect are your choices. On the slim object, affect/components "
                "express your persistent Affect changes and about_us/why_us/us_deltas record how the "
                "relationship itself moved, both without leaving reply_only. It excludes "
                "interaction protocol updates, media beyond the installed immediate-photo "
                "capability, typing/reaction, turn supersession, "
                "continuation, and more text beats than the installed beat limit. "
                "If appraisal or affect is incomplete, keep a legal now, later, or silent "
                "head; the host records affect no_change only for that broken appraisal rather "
                "than inventing later or discarding silence. "
                "Choose full_turn only when the external effect you choose actually requires a "
                "capability reply_only excludes. Put the complete chosen branch object as a "
                "JSON string in payload_json: the slim object "
                "for reply_only, the full character-interior-events.1 envelope for full_turn, "
                "or private_turn_state plus recall_request for recall. "
                + compact_gate_recall_instruction()
                + "The host does not classify by topic, length, complexity, or keywords and "
                "does not choose the branch."
            ),
            "parameters": parameters,
        }
        if schema_dialect == "deepseek-strict":
            function["strict"] = True
        provider_tools = ({"type": "function", "function": function},)
        schema_digest = "sha256:" + sha256(_canonical_json(parameters).encode("utf-8")).hexdigest()
        capabilities_digest = (
            "sha256:"
            + sha256(
                _canonical_json(capabilities.model_dump(mode="json")).encode("utf-8")
            ).hexdigest()
        )
        contract_digest = (
            "sha256:"
            + sha256(
                _canonical_json(
                    {
                        "phase": "gate",
                        "transport": "stream",
                        "schema_dialect": schema_dialect,
                        "recall_allowed": recall_allowed,
                        "response_expectation_assessment_required": (
                            response_expectation_assessment_required
                        ),
                        "schema_sha256": schema_digest,
                        "capabilities_sha256": capabilities_digest,
                        "tool_name": tool_name,
                    }
                ).encode("utf-8")
            ).hexdigest()
        )
        identity = InboundToolContractIdentity(
            contract_id="character-inbound-compact-gate",
            phase="gate",
            transport="stream",
            schema_dialect=schema_dialect,
            tool_name=tool_name,
            version=_COMPACT_GATE_CONTRACT_VERSION,
            schema_sha256=schema_digest,
            capabilities_sha256=capabilities_digest,
            contract_sha256=contract_digest,
        )
        return InboundGateToolContract(
            capabilities=capabilities,
            recall_allowed=recall_allowed,
            provider_tools=provider_tools,
            provider_tool_choice={
                "type": "function",
                "function": {"name": tool_name},
            },
            identity=identity,
        )
    def contract_for(
        self,
        *,
        phase: InboundToolPhase,
        transport: InboundToolTransport = "atomic",
        capabilities: ExpressionDraftCapabilities,
        recall_allowed: bool,
        require_turn_posture: bool = False,
        response_expectation_assessment_required: bool = False,
        schema_dialect: InboundToolSchemaDialect = "standard",
        atomic_envelope_version: InboundAtomicEnvelopeVersion = "1",
        use_schema_references: bool = False,
        evidence_first_schema: bool = False,
    ) -> InboundToolContract:
        if phase not in {"initial", "after_recall", "final"}:
            raise ValueError("unsupported inbound tool phase")
        if transport not in {"atomic", "stream"}:
            raise ValueError("unsupported inbound tool transport")
        if schema_dialect not in {"standard", "deepseek-strict"}:
            raise ValueError("unsupported inbound tool schema dialect")
        if atomic_envelope_version not in {"1", "2", "3", "slim", "slim2", "slim3", "slim4"}:
            raise ValueError("unsupported atomic inbound envelope version")
        if atomic_envelope_version in {"2", "3"} and (
            transport != "atomic" or schema_dialect != "deepseek-strict"
        ):
            raise ValueError("versioned atomic transport requires the DeepSeek strict atomic dialect")
        if atomic_envelope_version in {"slim", "slim2", "slim3", "slim4"} and transport != "atomic":
            raise ValueError("atomic slim transport requires the atomic carrier")
        if atomic_envelope_version in {"slim", "slim2", "slim3", "slim4"} and (use_schema_references or evidence_first_schema):
            raise ValueError("atomic slim does not take schema-reference options")
        if type(use_schema_references) is not bool:
            raise TypeError("schema references flag must be a boolean")
        if use_schema_references and atomic_envelope_version != "3":
            raise ValueError("schema references require strict atomic v3")
        if type(evidence_first_schema) is not bool:
            raise TypeError("evidence first schema flag must be a boolean")
        if evidence_first_schema and atomic_envelope_version != "3":
            raise ValueError("evidence first schema requires strict atomic v3")
        contract_version = atomic_envelope_version
        recall_allowed = phase == "initial" and recall_allowed
        schema_includes_recall = phase == "initial" and (
            atomic_envelope_version != "3" or recall_allowed
        )
        tool_name = (
            f"character_inbound_{phase}_{atomic_envelope_version}"
            if atomic_envelope_version in {"slim", "slim2", "slim3", "slim4"} and phase in {"initial", "after_recall"}
            else f"character_inbound_{phase}_{transport}_{atomic_envelope_version}"
            if atomic_envelope_version in {"slim", "slim2", "slim3", "slim4"}
            else f"character_inbound_{phase}_v{contract_version}"
            if transport == "atomic" and phase in {"initial", "after_recall"}
            else f"character_inbound_{phase}_{transport}_v{contract_version}"
        )
        if atomic_envelope_version in {"slim", "slim2", "slim3", "slim4"}:
            return self._atomic_slim_contract(
                phase=phase, capabilities=capabilities, recall_allowed=recall_allowed,
                tool_name=tool_name, schema_dialect=schema_dialect,
                version=atomic_envelope_version,
            )
        appraisal_schema = _provider_schema(AppraisalDraftWire)
        appraisal_required = appraisal_schema.get("required")
        if not isinstance(appraisal_required, list):
            raise ValueError("AppraisalDraft canonical schema has no required fields")
        appraisal_schema["required"] = sorted({*appraisal_required, "affect"})
        appraisal_schema["anyOf"] = AppraisalDraftWire.provider_lifecycle_branches()
        expression_schema = _capability_expression_schema(
            capabilities,
            require_turn_posture=require_turn_posture,
        )
        decision_properties: dict[str, object] = {
            "result_kind": {"type": "string", "enum": ["decision"]},
            "appraisal_draft": appraisal_schema,
        }
        decision_required = ["result_kind", "appraisal_draft", "expression_draft"]
        if transport == "atomic":
            decision_properties["expression_draft"] = expression_schema
        else:
            expression_properties = expression_schema.get("properties")
            expression_required = expression_schema.get("required")
            if not isinstance(expression_properties, dict) or not isinstance(
                expression_required, list
            ):
                raise ValueError("ExpressionDraft stream schema is incomplete")
            beat_array = expression_properties.get("beats")
            if not isinstance(beat_array, dict) or not isinstance(beat_array.get("items"), dict):
                raise ValueError("ExpressionDraft stream beat schema is incomplete")
            deferred_beats = deepcopy(beat_array)
            deferred_beats["maxItems"] = capabilities.max_later_beats
            deferred_modality = deferred_beats["items"].get("properties", {}).get("modality")
            if not isinstance(deferred_modality, dict):
                raise ValueError("ExpressionDraft deferred beat modality is incomplete")
            deferred_modality["enum"] = ["text"]
            head_properties = {
                key: deepcopy(value)
                for key, value in expression_properties.items()
                if key not in {"beats", "episode_disposition"}
            }
            head_properties.update(
                {
                    "type": {"type": "string", "enum": ["head"]},
                    "beat": deepcopy(beat_array["items"]),
                    "beats": deferred_beats,
                    "leading_typing_beat": deepcopy(beat_array["items"]),
                }
            )
            beat_modality = head_properties["beat"].get("properties", {}).get("modality")
            if isinstance(beat_modality, dict):
                beat_modality["enum"] = [
                    modality for modality in capabilities.modalities if modality != "typing"
                ]
            typing_modality = (
                head_properties["leading_typing_beat"].get("properties", {}).get("modality")
            )
            if isinstance(typing_modality, dict):
                typing_modality["enum"] = ["typing"]
            head_required = [
                "type",
                *[
                    field
                    for field in expression_required
                    if field not in {"beats", "episode_disposition"}
                ],
            ]
            null_transport = {"type": "null"}
            now_head_branch = {
                "properties": {
                    "timing_choice": {"enum": ["now"]},
                    "turn_posture": {"enum": [None, "continue", "interject", "supersede"]},
                    "beat": deepcopy(beat_array["items"]),
                    "beats": null_transport,
                },
                "required": ["beat"],
            }
            later_head_branch = {
                "properties": {
                    "timing_choice": {"enum": ["later"]},
                    "turn_posture": {"enum": [None, "yield", "continue", "supersede"]},
                    "beat": null_transport,
                    "beats": deferred_beats,
                    "leading_typing_beat": null_transport,
                },
                "required": ["beats"],
            }
            silent_head_branch = {
                "properties": {
                    "timing_choice": {"enum": ["silent"]},
                    "turn_posture": {"enum": [None, "yield", "continue", "supersede"]},
                    "beat": null_transport,
                    "beats": null_transport,
                    "leading_typing_beat": null_transport,
                }
            }
            continuation = {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["beat"]},
                    "beat": deepcopy(beat_array["items"]),
                    "world_claims": deepcopy(expression_properties["world_claims"]),
                },
                "required": ["type", "beat", "world_claims"],
                "additionalProperties": False,
            }
            end = {
                "type": "object",
                "properties": {"type": {"type": "string", "enum": ["end"]}},
                "required": ["type"],
                "additionalProperties": False,
            }
            decision_properties.update(
                {
                    "protocol": {
                        "type": "string",
                        "enum": ["character-interior-events.1"],
                    },
                    "events": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": capabilities.max_beats + 2,
                        "items": {
                            "anyOf": [
                                {
                                    "type": "object",
                                    "properties": head_properties,
                                    "required": head_required,
                                    "additionalProperties": False,
                                    "anyOf": [
                                        now_head_branch,
                                        later_head_branch,
                                        silent_head_branch,
                                    ],
                                },
                                continuation,
                                end,
                            ]
                        },
                    },
                }
            )
            decision_required = [
                "result_kind",
                "protocol",
                "appraisal_draft",
                "events",
            ]
        decision_branch: dict[str, object] = {
            "type": "object",
            "properties": decision_properties,
            "required": decision_required,
            "additionalProperties": False,
        }
        branches: list[dict[str, object]] = [decision_branch]
        if transport == "stream":
            if "text" not in capabilities.modalities or capabilities.max_beats < 1:
                raise ValueError("reply-only stream requires one available text beat")
            branches.append(
                {
                    "type": "object",
                    "properties": {
                        "result_kind": {
                            "type": "string",
                            "enum": ["reply_only"],
                        },
                        "protocol": {
                            "type": "string",
                            "enum": ["character-interior-events.1"],
                        },
                        "appraisal_draft": _reply_only_appraisal_schema(),
                        "events": _reply_only_stream_events_schema(
                            response_expectation_assessment_required=(
                                response_expectation_assessment_required
                            )
                        ),
                    },
                    "required": [
                        "result_kind",
                        "protocol",
                        "appraisal_draft",
                        "events",
                    ],
                    "additionalProperties": False,
                }
            )
        if schema_includes_recall:
            recall_required = ["result_kind", "recall_request"]
            if capabilities.private_turn_state_mode == "required":
                recall_required.append("private_turn_state")
            branches.append(
                {
                    "type": "object",
                    "properties": {
                        "result_kind": {"type": "string", "enum": ["recall"]},
                        "recall_request": _legacy_recall_provider_schema(),
                        "private_turn_state": _provider_schema(PrivateTurnState),
                    },
                    "required": recall_required,
                    "additionalProperties": False,
                }
            )
        branch_local_parameters = (
            {
                "type": "object",
                "properties": {"result": {"anyOf": deepcopy(branches)}},
                "required": ["result"],
                "additionalProperties": False,
            }
            if atomic_envelope_version == "3" else None
        )
        # every property to be present; using ``type: null`` here makes the
        all_branch_properties: set[str] = set()
        for branch in branches:
            properties = branch.get("properties")
            if not isinstance(properties, dict):
                raise ValueError("inbound tool branch has no object properties")
            all_branch_properties.update(properties)
        for branch in branches:
            properties = branch["properties"]
            assert isinstance(properties, dict)
            for property_name in all_branch_properties - set(properties):
                properties[property_name] = {"type": "null"}
        # parameters schema to declare ``type: object``.  Keep the semantic
        root_properties: dict[str, object] = {}
        for branch in branches:
            branch_properties = branch.get("properties")
            if not isinstance(branch_properties, dict):
                raise ValueError("inbound tool branch has no object properties")
            for property_name, property_schema in branch_properties.items():
                if property_name != "result_kind":
                    current = root_properties.get(property_name)
                    if current is None:
                        root_properties[property_name] = deepcopy(property_schema)
                        continue
                    if not isinstance(current, dict) or not isinstance(property_schema, dict):
                        raise ValueError("inbound root property schema is not an object")
                    current_is_null = current.get("type") == "null"
                    branch_is_null = property_schema.get("type") == "null"
                    if current_is_null and not branch_is_null:
                        root_properties[property_name] = {
                            "anyOf": [deepcopy(property_schema), {"type": "null"}]
                        }
                    elif not current_is_null and branch_is_null:
                        root_properties[property_name] = {
                            "anyOf": [deepcopy(current), {"type": "null"}]
                        }
                    elif current != property_schema:
                        root_properties[property_name] = {
                            "anyOf": [deepcopy(current), deepcopy(property_schema)]
                        }
                    continue
                current = root_properties.get(property_name)
                if current is None:
                    root_properties[property_name] = deepcopy(property_schema)
                    continue
                if not isinstance(current, dict) or not isinstance(property_schema, dict):
                    raise ValueError("inbound result_kind schema is not an object")
                current_enum = current.get("enum")
                branch_enum = property_schema.get("enum")
                if not isinstance(current_enum, list) or not isinstance(branch_enum, list):
                    raise ValueError("inbound result_kind schema has no enum")
                current["enum"] = list(dict.fromkeys([*current_enum, *branch_enum]))
        parameters = {
            "type": "object",
            "properties": root_properties,
            "required": ["result_kind"],
            "additionalProperties": False,
            "anyOf": branches,
        }
        wrapped_result_fields = None
        if schema_dialect == "deepseek-strict":
            strict_parameters = deepseek_strict_tool_schema(parameters)
            if not isinstance(strict_parameters, dict):
                raise ValueError("DeepSeek strict tool parameters must be an object")
            parameters = strict_parameters
            if atomic_envelope_version == "2":
                wrapped_result_fields = tuple(parameters["properties"])
                parameters = {
                    "type": "object",
                    "properties": {"result": {"anyOf": parameters["anyOf"]}},
                    "required": ["result"],
                    "additionalProperties": False,
                }
            elif atomic_envelope_version == "3":
                wrapped_result_fields = tuple(parameters["properties"])
                parameters = deepseek_strict_tool_schema(branch_local_parameters)
        if use_schema_references:
            parameters = factor_local_schema_references(parameters)
        presentation = {}
        if evidence_first_schema:
            from .expression_schema_order import CONTRACT, evidence_first_expression_schema, ordered_schema_sha256
            parameters = evidence_first_expression_schema(parameters)
            presentation = {"schema_presentation_contract": CONTRACT,
                            "ordered_schema_sha256": ordered_schema_sha256(parameters)}
        function = {
            "name": tool_name,
            "description": (
                "Return exactly one character-owned inbound result in this one call. "
                + (
                    "Choose the minimum sufficient branch that losslessly represents the external "
                    "effect you choose. result_kind="
                    + reply_only_completion_clause()
                    + ". "
                    + reply_only_bubble_clause()
                    + " It permits "
                    "the canonical appraisal and affect lifecycle, but not a relationship or "
                    "interaction update, media, typing, reaction, or additional "
                    "beat or stream continuation. Its compact appraisal carrier lets you choose "
                    "same-turn brief_rationale, behavior_tendency, stance, display_strategy, and "
                    "confidence; appraise and affect remain your choices. Choose "
                    "result_kind=decision only when the external effect you choose actually "
                    "requires a capability reply_only does not expose. "
                    + compact_gate_recall_instruction()
                    if transport == "stream"
                    else (
                        compact_gate_recall_instruction()
                        + "Otherwise choose result_kind=decision with complete appraisal_draft "
                        "and expression_draft. "
                    )
                )
                + " The host does not classify by topic, length, complexity, or keywords and "
                "does not choose the branch."
                + " Deployment capability profile="
                + capabilities.profile_id
                + f"; max_beats={capabilities.max_beats}; "
                + f"max_later_beats={capabilities.max_later_beats}."
                + " For timing_choice=now return at least one visible beat and never choose "
                "turn_posture=yield. For timing_choice=later return at least one text beat "
                "and never choose interject. For timing_choice=silent return no beats and "
                "never choose interject."
            ),
            "parameters": parameters,
        }
        if schema_dialect == "deepseek-strict":
            function["strict"] = True
        if atomic_envelope_version == "2":
            function["description"] += (
                " Transport v2: put that entire result object under the single outer "
                "key result; preserve all inner fields and explicit null siblings."
            )
        elif atomic_envelope_version == "3":
            function["description"] += (
                " Transport v3: put the entire chosen object under the single outer "
                "key result. Include exactly that branch's fields. Do not include "
                "fields of another branch, even as null; inner draft fields retain "
                "their complete schema."
            )
        if presentation:
            function["description"] += (
                " Schema presentation " + presentation["schema_presentation_contract"]
                + ": world_claims and the other expression fields precede beats, matching the role contract. "
                "This changes no source authority or allowed role choice."
            )
        provider_tools = ({"type": "function", "function": function},)
        digest = "sha256:" + sha256(_canonical_json(parameters).encode("utf-8")).hexdigest()
        capabilities_digest = (
            "sha256:"
            + sha256(
                _canonical_json(capabilities.model_dump(mode="json")).encode("utf-8")
            ).hexdigest()
        )
        contract_digest = (
            "sha256:"
            + sha256(
                _canonical_json(
                    {
                        "phase": phase,
                        "transport": transport,
                        "schema_dialect": schema_dialect,
                        "recall_allowed": recall_allowed,
                        "require_turn_posture": require_turn_posture,
                        "response_expectation_assessment_required": (
                            response_expectation_assessment_required
                        ),
                        "schema_sha256": digest,
                        "capabilities_sha256": capabilities_digest,
                        "tool_name": tool_name,
                        **presentation,
                    }
                ).encode("utf-8")
            ).hexdigest()
        )
        identity = InboundToolContractIdentity(
            contract_id="character-inbound-forced-tool",
            phase=phase,
            transport=transport,
            schema_dialect=schema_dialect,
            tool_name=tool_name,
            version=contract_version,
            schema_sha256=digest,
            capabilities_sha256=capabilities_digest,
            contract_sha256=contract_digest,
        )
        return InboundToolContract(
            phase=phase,
            transport=transport,
            capabilities=capabilities,
            recall_allowed=recall_allowed,
            require_turn_posture=require_turn_posture,
            provider_tools=provider_tools,
            provider_tool_choice={"type": "function", "function": {"name": tool_name}},
            identity=identity,
            wrapped_result_fields=wrapped_result_fields,
        )
__all__ = [
    "CollectStickerRequest",
    "InboundGateToolContract",
    "InboundAtomicEnvelopeVersion",
    "InboundToolContract",
    "InboundToolContractIdentity",
    "InboundToolContracts",
    "InboundToolSchemaDialect",
    "InboundToolPhase",
    "InboundToolTransport",
    "extract_collect_sticker_requests_from_raw_tool_args",
    "parse_collect_sticker_requests",
]
