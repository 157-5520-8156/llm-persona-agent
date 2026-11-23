"""Inbound Author Transport, Stream Provider & Paired Materializer (`character_interior/inbound_author_transport.py`).

Extracted from `inbound_author.py` to isolate compact gate system prompts,
Postel draft normalization, `_CombinedInteriorStreamProvider`, and `_PairedExpressionMaterializer`.
"""

from __future__ import annotations
from companion_daemon.world_v2.visible_review_protocols import SUPPORTED_REVIEW_VERSIONS
import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from hashlib import sha256
import json
import logging
from typing import Any, NamedTuple, NoReturn
from companion_daemon.llm import (
    ProviderToolIdentityError,
    model_call_scope,
    model_provider_request_identity_scope,
    model_request_emission_scope,
)
from ..affect_target_bounds import AffectTargetBelowMinimumError
from ..companion_identity import (
    CompanionIdentityFrame,
    companion_identity_source_refs,
)
from ..model_completion import ChatCompletionModel
from ..shared_string_view import pack_shared_strings, unpack_shared_strings
from ..present_prompt import (
    SLIM_COME_BACK_IN_NOT_A_DURATION,
    SLIM_COME_BACK_PAIR_INCOMPLETE,
    SLIM_COMMITMENT_TRIPLET_INCOMPLETE,
    SLIM_COMMITMENT_WE_ARE_INVALID,
    SLIM_DECLARED_DISPLAY_INVALID,
    SLIM_HOW_IT_LANDED_INVALID,
    SLIM_LATER_NOT_A_DURATION,
    SLIM_LATER_REQUIRES_TEXT,
    SLIM_RELATIONSHIP_DELTAS_UNREADABLE,
    SLIM_RELATIONSHIP_RESIDUE_INCOMPLETE,
    SLIM_WAIT_NOT_A_DURATION,
    SLIM_WAIT_PAIR_INCOMPLETE,
    attach_hitchhiked_relationship_residue,
    combined_turn_system_lead,
    compact_gate_recall_instruction,
    compile_slim_consider_payload,
    forced_tool_recall_instruction,
    reply_only_bubble_clause,
    reply_only_completion_clause,
    slim_peer_specimen,
)
from ..recall_audit import CharacterRecallRequest
from ..source_closure_lane import SourceClosureReselectionLane
from .inbound_appraisal_wire import (
    _AFFECT_DIMENSIONS,
    _active_affect_heads,
    _appraisal_draft_messages,
    _proposal_from_draft as materialize_appraisal_draft,
)
from .inbound_tool_contract import InboundToolContract, InboundToolContracts
from .inbound_prompt import (
    compact_atomic_slim_system_prompt,
    compact_atomic_system_prompt,
    conversation_atomic_slim_system_prompt,
)
from .inbound_context_presentation import (
    cache_ordered_inbound_material, compact_inbound_media_rows,
)
from .single_tool_transport import resolve_single_tool_transport
from .inbound_wire import (
    _ExpressionDraftWire,
    _ProviderSubcallAuditCapture,
    _RoutedExpressionDraftWire,
    SameContractRetryForbidden,
    _ExpressionRecoveryContextStore,
    _ProviderInvocationIdentity,
    _parse_json_object,
    _split_expression_episode_disposition,
    _provider_invocation_identity,
    _proposal_from_model_text as _strict_materialize_expression_draft,
    _stream_unit_identity,
    _combine_usage,
    _compile_combined_cognition_envelope,
    parse_character_recall_request,
    rejected_role_payload_kwargs,
    is_authored_expression_draft_shape_violation,
    review_expression_with_candidate_external_coverage,
    source_closure_violation,
)
from ..deliberation import (
    AuthoredCandidateInvocationAudit,
    ModelInput,
    ModelOutput,
    ModelUsageProvenance,
    PhysicalProviderInvocationAudit,
    RecoveryCandidateFailure,
    ValidationTechnicalFailure,
    begin_validation_reselection_recovery,
    claim_secondary_provider_slot,
    expression_episode_provider_slots_active,
    fit_pre_provider_wait_timeout,
    fit_secondary_call_timeout,
    has_provider_slot_coordinator,
    mark_first_role_provider_completion,
    mark_first_role_provider_entry,
    second_candidate_is_independent,
)
from ..expression_draft import (
    ExpressionBeatDraftChoice,
    ExpressionDraft,
    ExpressionDraftCapabilities,
    SourceRefAliasTable,
    TEXT_ONLY_EXPRESSION_CAPABILITIES,
    build_source_ref_alias_table,
    request_requires_response_expectation_assessment,
    validate_expression_private_turn_state,
)
from ..json_wire_repair import loads_one_json_object
from ..isolated_source_closure_trace import (
    SourceClosureTraceStage,
    emit_source_closure_trace,
)
from ..interaction_act_identity import interaction_act_overlapping_occurrence_count
from ..model_facing_context import compact_chat_model_facing_context
from ..production_reliability_metrics import (
    record_failsafe,
)
from ..private_turn_state import PrivateTurnState, validate_authored_impression_retention
from ..proposal_envelope import (
    DecisionProposal,
    MinimalProposal,
    ProposalEvidenceRef,
    validate_proposal_envelope,
)
from ..recall_index import RecallCursor
from ..recall_runtime import (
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
from .author_identity import character_semantic_author_identity

_MAX_PENDING_DRAFTS = 64
_CONTEXTUAL_FAILSAFE_TIMEOUT_SECONDS = 3.0
_CONTEXTUAL_FAILSAFE_VERSION = "contextual-failure-recovery.1"
_ATOMIC_PADDING_MARKER = "\nRequired explicit null padding paths by result_kind:\n"
_ATOMIC_BRANCH_MARKER = "\nExact result fields by available result_kind:\n"
_CHOICE_BEARING_MATERIALS = frozenset(
    {"moments_i_can_share", "shareable_photos", "selected_recall"}
)
def _shared_string_snapshot(snapshot: object) -> object:
    if not isinstance(snapshot, dict):
        return snapshot
    materials = snapshot.get("materials")
    if not isinstance(materials, dict) or not materials:
        return snapshot
    packable = {
        key: value for key, value in materials.items()
        if key not in _CHOICE_BEARING_MATERIALS
    }
    if not packable:
        return snapshot
    try:
        packed = pack_shared_strings(packable)
    except ValueError:
        return snapshot
    if not packed.get("strings"):
        return snapshot
    restored = packed["value"]
    for key in _CHOICE_BEARING_MATERIALS:
        if key in materials:
            restored[key] = materials[key]
    if unpack_shared_strings(packed) != materials:
        return snapshot
    return {**snapshot, "materials": packed}
def _atomic_branch_instruction(contract: InboundToolContract) -> str:
    return _ATOMIC_BRANCH_MARKER + json.dumps(
        contract.result_branch_fields(),
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
def _refresh_atomic_branch_instruction(
    messages: list[dict[str, str]], contract: InboundToolContract,
) -> None:
    if not messages or messages[0].get("role") != "system":
        raise ValueError("atomic v3 branch instruction requires its system message")
    prefix, marker, old_table = messages[0]["content"].rpartition(_ATOMIC_BRANCH_MARKER)
    if not marker:
        raise ValueError("atomic v3 branch instruction is unavailable")
    try:
        if not isinstance(json.loads(old_table), dict):
            raise ValueError("atomic v3 branch table must be an object")
    except json.JSONDecodeError as exc:
        raise ValueError("atomic v3 branch table must be the complete system suffix") from exc
    messages[0] = {**messages[0], "content": prefix + _atomic_branch_instruction(contract)}
def _atomic_padding_instruction(contract: InboundToolContract) -> str:
    return _ATOMIC_PADDING_MARKER + json.dumps(
        contract.required_null_padding_paths(),
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
def _refresh_atomic_padding_instruction(
    messages: list[dict[str, str]], contract: InboundToolContract,
) -> None:
    if not messages or messages[0].get("role") != "system":
        raise ValueError("atomic v2 padding instruction requires its system message")
    prefix, marker, old_table = messages[0]["content"].rpartition(_ATOMIC_PADDING_MARKER)
    if not marker:
        raise ValueError("atomic v2 padding instruction is unavailable")
    try:
        if not isinstance(json.loads(old_table), dict):
            raise ValueError("atomic v2 padding table must be an object")
    except json.JSONDecodeError as exc:
        raise ValueError("atomic v2 padding table must be the complete system suffix") from exc
    messages[0] = {
        **messages[0], "content": prefix + _atomic_padding_instruction(contract),
    }
_CLAIM_REPAIR_TIMEOUT_SECONDS = 8.0
logger = logging.getLogger(__name__)
_EXPRESSION_DRAFT_KNOWN_KEYS = frozenset(ExpressionDraft.model_fields) | {
    "beat",
    "beats",
    "episode_disposition",
    "leading_typing_beat",
    "messages",
    "photo",
    "type",
}
_EXPRESSION_BEAT_KNOWN_KEYS = frozenset(ExpressionBeatDraftChoice.model_fields)
_NULL_PADDING_EXPRESSION_KEYS = frozenset(
    {
        "delay_seconds",
        "episode_disposition",
        "expires_after_seconds",
        "impulse_summary",
        "leading_typing_beat",
        "media_source_refs",
        "response_expectation",
        "response_expectation_assessment",
        "revisit",
        "turn_posture",
        "variation_profile",
        "world_claims",
    }
)
_VIOLATION_ZH_PREFIXES: tuple[tuple[str, str], ...] = (
    (
        "authored ExpressionDraft is missing explicit fields:",
        "你这次的表达草稿漏了必须由你亲口写明的字段。空数组也要写出来，不要省略键。缺的字段：",
    ),
    (
        "media request requires an immediate expression",
        "media_request 只有配 timing_choice=now 才能执行；later 或 silent 不能带照片。",
    ),
    (
        "Input should be an object",
        "有个字段写成了字符串，但契约要的是对象。常见是 response_expectation：要么省略，要么写成带 hoped_response / wait_seconds 的对象，不要写 awaiting_reply 这种单词。",
    ),
    (
        "Extra inputs are not permitted",
        "有字段契约不认。常见是 beats 里多写了 note 这类键；每个 beat 只留 modality 和对应内容（text / reaction_id / sticker_id）。",
    ),
    (
        "unknown source-ref alias:",
        "attended_source_refs 里的短名在当前钉住的 Context 对不上。请只用快照里出现过的 source_ref，没有就写成 []。",
    ),
    (
        "media request source lacks immutable event authority",
        "你点的照片来源在当前钉住的 Context 里没有不可变事件权威。这轮可以先发文字：media_request 写成 none，media_source_refs 写成 []。若真要动媒体，只用快照里已打开、带事件权威的候选。",
    ),
    (
        "reply_only slim payload exceeds text-only capability",
        "reply_only 这轮装不下你写的字段形状。常见是 later/沉默还带了 photo，"
        "或者气泡数超了。发图意图本身可以写在 reply_only 上：photo 写成 true "
        "（或写可用候选的 source_ref），并配非空 messages、现在发；"
        "later 或 silent 不能带 photo。互动协议、表情/贴图、续写仍要用 full_turn。",
    ),
    (
        "visible span must occur exactly once",
        "关系承诺或互动动作里的 visible_text_span 必须在你发出的某一句原话里完整出现一次。",
    ),
    (
        "combined cognition must contain exactly appraisal_draft and expression_draft",
        "这一轮需要完整的 appraisal_draft 和 expression_draft；full_turn 请用 protocol/appraisal_draft/events，reply_only 可用 messages。",
    ),
    (
        "compact gate carrier payload_json is invalid",
        "payload_json 不是一层合法 JSON。常见原因是末尾多了一个 }，或字符串里有未转义的英文双引号。"
        "请把 payload_json 写成一个对象，或只包一层合法 JSON 字符串；引用别人的话用“”或单引号 ''。",
    ),
    (
        "compact gate carrier payload has a duplicate field",
        "payload_json 里出现了重复字段。每个键只写一次；改完的完整对象覆盖旧的，不要并排写两个同名键。",
    ),
    (
        "compact gate carrier has a duplicate field",
        "投递对象里出现了重复字段。每个键只写一次。",
    ),
    (
        "yield posture cannot authorize an immediate expression",
        "turn_posture=yield 表示这轮不说话，不能配 timing_choice=now。",
    ),
    (
        "silent expression cannot smuggle visible beats",
        "timing_choice=silent 时 beats 必须是空数组，不能夹带可见内容，且 delay_seconds、expires_after_seconds 与 response_expectation（waiting_for/wait）均须为空（如想过会儿再考虑要不要发消息，可配 revisit/come_back）。",
    ),
    (
        "immediate expression cannot select a due window",
        "timing_choice=now 时不要写 delay_seconds 或 expires_after_seconds。",
    ),
    (
        "later expression requires a relative due window",
        "timing_choice=later 时必须同时写 delay_seconds 和 expires_after_seconds。",
    ),
    (
        "visible expression requires at least one beat",
        "要开口时 beats 至少要有一条可见内容；沉默请明确写 timing_choice=silent 且 beats=[]。",
    ),
)
def _compact_slim_peer_specimen() -> dict[str, object]:
    base = slim_peer_specimen()
    return {
        "meaning_of_this": base["meaning_of_this"],
        "my_state": base["my_state"],
        "wants": None,
        **{k: v for k, v in base.items() if k not in {"meaning_of_this", "my_state"}},
    }
def _compact_gate_character_decision_brief() -> str:
    return (
        "\n你是上方身份中的她，正在用 QQ 和一个熟人说话。动机、感受、语气、"
        "说不说、何时说、说几条、追不追问或沉默都由你决定；没有维持对话或提供帮助的任务。"
        "内心状态、生活记录、关系、记忆和提醒供你理解当前处境，不是每轮必报的清单。"
        "recent_dialogue 中 current_turn / pending_interaction 表示尚无后续可见回应的对方报告，你自己判断哪些在意。\n"
        "可见文字中的具体外部人物、地点、行动、身体情况、当下生活或过往经历，"
        "以及关于具体人物的习惯或频率主张，都必须逐条列入 world_claims，填写匹配的 scope 和 "
        "source_refs，并使用 expression_hard_boundaries（或 context_window.citable_memory_shortcuts）中精确的来源；"
        "每项字段名必须且只能是 claim_text、scope、source_refs；事实正文写在 claim_text，不要写成 text。"
        "按来源的实际时间选 current_world 或 past_world。没有来源就不要说成已发生的事实，"
        "程序创建前的空白也不能靠想象补成亲身经历。空 world_claims 不是无事实证明。"
        "此刻的感受、想法、愿望、印象和未定猜测属于你，不需世界来源，也不能反过来证明事件。"
        "你的态度、调侃、卖关子或拒绝属于性格与表达，不是外部事实主张。"
        "开放问题和假设不声称可能答案；若问题本身预设了具体外部事实，该事实仍需来源。"
        "可以自然复述对方刚报告的内容，但它仍只是对方的报告，不能变成你的经历或客观事实。\n"
        "meaning_of_this、my_state 与 wants 先于台词形成；内心态度如何体现在语气、长短、追问或沉默上，由你决定。"
        "waiting_for 写你在等什么的短句，wait 必须是 30 到 86400 的整数秒（例如 3600），与 pressure_bp、importance_bp 一起写才留下可定时唤醒的期待。"
        "active_affect_heads 中的未完结情绪由你决定何时通过 affect='update' 调整或 affect='resolve'(配 episode_id+resolution_summary) 消解。"
        "messages 每项是一条气泡；需要后续回想或追发时可写 come_back（1..160字）和 come_back_in（5..86400 整数秒）；留存整体印象同写 stuck_with_me+keep_impression=true。"
        "life_intent 仅表达能力允许的自我执行未来意图，不写未授权人物、地点或结果。"
        "moments_i_can_share 有可用候选或当前可拍时，可设 photo=true 触发媒体尝试（messages 不写占位符，也不声称已送达）；配 declared_display 可选 'sexual_suggestive'|'explicit_adult'。"
        "范本里的占位文字不是话术；依照身份自然表达。\n"
    )
def _compact_gate_system_content(
    *,
    identity_instruction: str,
    reply_only_specimen: dict[str, object],
    reply_only_rules: dict[str, object],
    full_turn_specimen: dict[str, object],
    full_turn_rules: dict[str, object],
) -> str:
    identity = identity_instruction.strip()
    lead = (identity + "\n\n") if identity else ""
    affect_dimensions = ", ".join(sorted(_AFFECT_DIMENSIONS))
    return (
        lead
        + "Ordinary QQ private chat on this pinned turn. Stay the person in the "
        "identity above; answer the current message the way she would in QQ—short "
        "or longer as she feels, not as a helpdesk ticket, not as a compliance form, "
        "and not as a task assistant. Motive, tone, whether to reply, how many "
        "bubbles, silence, and wording stay yours.\n\n"
        "持续情绪仍由你决定要不要留下；不想留下持续情绪时省略 affect 和 components。"
        "只要这轮对话让你心里泛起真实的开心/好笑（joy）、心里一暖（warmth）、担心紧张（anxiety）、"
        "烦躁不爽（anger/resentment）、委屈（hurt）或失落（sadness/loneliness），"
        "在 reply_only 的 slim 顶层可写 affect=\"open\" 和 components=[{\"dimension\":\"joy\",\"target_intensity_bp\":2800}]；"
        "只有你选择 open/update/supersede 才写 components；每项都要给出 dimension 和整数 "
        "target_intensity_bp（1..10000，不低于 minimum_target_intensity_bp）。"
        "dimension 是固定追踪轴，不是自由填写的感受词，"
        f"维度名不是自由词，只能从 {affect_dimensions} 中选择。"
        "不要把行为、人格特质或关系判断造作维度；"
        "没有合适的轴就不声明这次持续情绪，不要让宿主替你映射。\n\n"
        "Return transport only (not a speech script): call the required function "
        "once. Choose result_kind and put the complete chosen inner object in "
        "payload_json as one JSON string. "
        "result_kind="
        + reply_only_completion_clause()
        + ". "
        + reply_only_bubble_clause()
        + " "
        "reply_only may still carry appraisal and affect fields you choose: "
        "brief_rationale, behavior_tendency, stance, display_strategy, and "
        "confidence; appraise and affect remain your choices. On the slim object, "
        "meaning_of_this and my_state keep your reading of the situation separate "
        "from your own present feeling, and optional "
        "about_us/why_us/us_deltas are how the relationship itself moves, both "
        "without leaving reply_only. Optional we_are/calling_it/said_as is how one "
        "visible line you choose declares the relationship stage, also without "
        "leaving reply_only. It excludes interaction protocol updates, "
        "typing/reaction, turn supersession, continuation, and more text "
        "beats than the installed beat limit. Media intent (photo / "
        "media_request) is allowed on reply_only when you send text now; "
        "later or silent still cannot carry media. If appraisal or affect is incomplete, keep a legal "
        "now, later, or silent head; the host records affect no_change only for that "
        "broken appraisal rather than inventing later or discarding silence. Choose "
        "result_kind=full_turn only when the external effect you choose actually "
        "requires a capability reply_only excludes. "
        "For every branch, payload_json is the slim object for reply_only, the "
        "full character-interior-events.1 envelope for full_turn, or the exact "
        "private_turn_state plus recall_request object for recall. "
        + compact_gate_recall_instruction()
        + _compact_gate_character_decision_brief()
        + "\n\nREPLY_ONLY SLIM PAYLOAD_JSON SPECIMEN JSON:\n"
        + json.dumps(
            _compact_slim_peer_specimen(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\nEND REPLY_ONLY SLIM PAYLOAD_JSON SPECIMEN JSON.\n"
        "messages、meaning_of_this、my_state、later、waiting_for 同级。"
        "messages 为空数组就是这一轮不回（silent）。"
        "later 是已经想好的话延后多少秒。"
        "waiting_for 是你在等什么的短句；wait 是秒数。只有你真的想留下可定时唤醒的盼头时，"
        "waiting_for、wait、pressure_bp、importance_bp 四项必须一起写；"
        "wait 是 5..86400 的整数秒，后两项是 0..10000 的整数基点。"
        "只写 waiting_for 不会保存盼头或定时唤醒；不期待回话就四项都省略；宿主不会补值。"
        "关系真的变化时 about_us、why_us、us_deltas 三项必须齐全，"
        "why_us 写原因，us_deltas 是六轴带符号整数（closeness_bp/trust_bp/respect_bp/mutuality_bp/reliability_bp/repair_confidence_bp，单轴-1200..1200）；没有关系变化就三项都省略。"
        "宿主绝不从 messages 台词推断关系承诺：只在气泡里说『算朋友/认知己/在一起』不会更新关系账本，台词亲口确认关系阶段时必须同写 we_are(acquaintance|friend|close_friend|ambiguous|lover，按当前阶段递进)、calling_it、said_as(完全等于某句messages)。"
        "不要把 later 和空 messages 一起写。"
        "Replace every marker with your own scalar, object, or null; never copy "
        "marker text, and a literal null is absence you chose, never a default "
        "the host substitutes for you.\n"
        "Only recall transfers control; a full_turn payload contains the complete "
        "decision now. Take the branch your own external effect needs: slim "
        "reply_only for ordinary text (and for photo/media_request on a now send), "
        "full_turn when you also need the interaction protocol, typing/reaction, "
        "continuation, or the full affect lifecycle surface. The host "
        "validates payload_json and the hard boundaries; it never classifies by "
        "topic, length or keywords, never chooses the branch, never prefers "
        "reply_only as a calm default, and never writes your wording.\n"
        "\nREPLY_ONLY PAYLOAD_JSON CANONICAL SPECIMEN JSON:\n"
        + json.dumps(
            reply_only_specimen,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\nEND REPLY_ONLY PAYLOAD_JSON CANONICAL SPECIMEN JSON.\n"
        "For result_kind=reply_only, if you instead author the "
        "character-interior-events envelope, the decoded payload_json object copies "
        "this specimen's exact root and events transport skeleton. Its root has "
        "exactly protocol, appraisal_draft, and events, and events has exactly one "
        "head followed by one exact end. The head is the text beats you choose now "
        "or later, or silence with beat null.\n"
        "\nREPLY_ONLY PAYLOAD_JSON INSTRUCTION METADATA JSON:\n"
        + json.dumps(
            reply_only_rules,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\nEND REPLY_ONLY PAYLOAD_JSON INSTRUCTION METADATA JSON.\n"
        + "\n\nFULL_TURN PAYLOAD_JSON CANONICAL SPECIMEN JSON:\n"
        + json.dumps(
            full_turn_specimen,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\nEND FULL_TURN PAYLOAD_JSON CANONICAL SPECIMEN JSON.\n"
        "full_turn 的 events[].private_turn_state 里，contract / inner_state_summary / "
        "attended_source_refs 之外的 null 或省略都表示本轮不用；看见键名不是建议你填写。"
        "declared_display 在 reply_only 写在 slim 顶层，在 full_turn 写在 private_turn_state；"
        "收件人由宿主绑定，不要自己写 recipient_ref。\n"
        "For result_kind=full_turn, the decoded payload_json object copies this "
        "specimen's exact root and events transport skeleton. Its root has exactly "
        "protocol, appraisal_draft, and events; a root field named contract is "
        "invalid, and protocol is the required character-interior-events.1 field.\n"
        "\nFULL_TURN PAYLOAD_JSON INSTRUCTION METADATA JSON:\n"
        + json.dumps(
            full_turn_rules,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\nEND FULL_TURN PAYLOAD_JSON INSTRUCTION METADATA JSON.\n"
        "Neither instruction metadata block is part of payload_json; do not copy "
        "grammar_id or any other instruction-metadata field into it. "
        "This required compact function is the sole outer return transport.\n"
        + _compact_gate_voice_close()
    )
def _compact_gate_voice_close() -> str:
    return (
        "\n以上都是投递格式，不是说话方式。\n"
        "你现在是在 QQ 上回一个人的消息。怎么说、说几条、说多长、要不要说，"
        "都按你此刻真实的想法；说话习惯以最前面的人设为准。\n"
        "长度和条数跟着你真正想说的东西走：没什么要说就短，心里有话就说透，"
        "不想说就不说；不用每条都完整、都圆满，也不用每条都反问。\n"
        "说出去的话这一轮就过去了（宿主绝不从台词推断关系阶段或慢变量），只有你写下的内心状态（affect/components、matters_bp、stuck_with_me+keep_impression、about_us/why_us/us_deltas、waiting_for+wait+pressure_bp+importance_bp、come_back 和 come_back_in、later、we_are+calling_it+said_as、photo、declared_display）会按上方契约留到下一次；都不写也行，那就是这一轮什么都没留下。\n"
        "payload_json 里那些可见文字就是你要发出去的原话。"
        "如果 payload_json 是字符串，引用别人的原话请用“”或单引号 ''，"
        "不要在字符串里直接打英文双引号——那会把这一层投递弄坏。"
        "宿主仍会尽量读出你的意思，但那不是让你少写字段。"
    )
def _pydantic_error_join(exc: BaseException) -> str:
    errors_fn = getattr(exc, "errors", None)
    if not callable(errors_fn):
        return ""
    try:
        items = errors_fn()
    except Exception:
        return ""
    parts: list[str] = []
    for item in list(items)[:6]:
        if not isinstance(item, dict):
            continue
        location = ".".join(str(part) for part in item.get("loc") or ())
        parts.append(
            f"{location}:{item.get('type', '')}:{str(item.get('msg', ''))[:120]}"
        )
    return " | ".join(parts)
def _expression_contract_log_detail(exc: BaseException) -> str:
    joined = _pydantic_error_join(exc)
    if joined:
        return joined[:1_000]
    text = str(exc).strip().split("\n", 1)[0]
    if "input_value" in str(exc) or len(text) > 240:
        return (type(exc).__name__ + (": " + text if text else ""))[:240]
    return (text or type(exc).__name__)[:1_000]
def _role_readable_expression_violation(violation: object) -> str:
    text = str(violation).strip()
    joined = (
        _pydantic_error_join(violation) if isinstance(violation, BaseException) else ""
    )
    if not text:
        text = joined or "表达草稿没通过结构校验，原因记录是空的；请按当前契约重写完整结果。"
    for stem in (
        SLIM_RELATIONSHIP_RESIDUE_INCOMPLETE,
        SLIM_RELATIONSHIP_DELTAS_UNREADABLE,
        SLIM_WAIT_PAIR_INCOMPLETE,
        SLIM_WAIT_NOT_A_DURATION,
        SLIM_COME_BACK_PAIR_INCOMPLETE,
        SLIM_COME_BACK_IN_NOT_A_DURATION,
        SLIM_COMMITMENT_TRIPLET_INCOMPLETE,
        SLIM_COMMITMENT_WE_ARE_INVALID,
        SLIM_DECLARED_DISPLAY_INVALID,
        SLIM_HOW_IT_LANDED_INVALID,
        SLIM_LATER_NOT_A_DURATION,
        SLIM_LATER_REQUIRES_TEXT,
    ):
        if stem in text:
            return text.split("\n", 1)[0][:640]
    for prefix, chinese in _VIOLATION_ZH_PREFIXES:
        if prefix in text:
            if prefix == "authored ExpressionDraft is missing explicit fields:":
                fields = text.split(":", 1)[-1].strip()
                return chinese + fields
            return chinese
    if joined:
        return "结构校验没过：" + joined[:640]
    return "结构校验没过：" + text.split("\n", 1)[0][:640]
def _role_failure_payload_kwargs(raw: str, violation: object) -> dict[str, str]:
    kwargs = dict(rejected_role_payload_kwargs(raw if isinstance(raw, str) else "", violation))
    kwargs["failure_detail"] = _role_readable_expression_violation(violation)[:4_000]
    return kwargs
_UNEXPLAINED_RESELECTION_DETAIL = (
    "结构校验没过，但宿主没记下具体原因。请按当前契约重写一份完整结果。"
)
def _ensure_reselection_detail(kwargs: dict[str, Any]) -> dict[str, Any]:
    detail = kwargs.get("failure_detail")
    if not isinstance(detail, str) or not detail.strip():
        kwargs["failure_detail"] = _UNEXPLAINED_RESELECTION_DETAIL
    return kwargs
def _postel_compact_gate_carrier(value: dict[str, Any]) -> dict[str, Any]:
    payload = value.get("payload_json")
    if isinstance(payload, dict) or not isinstance(payload, str) or not payload.strip():
        return value
    loaded: object
    try:
        loaded = json.loads(payload)
    except json.JSONDecodeError:
        try:
            loaded = loads_one_json_object(payload)
        except (TypeError, ValueError):
            return value
    if not isinstance(loaded, dict):
        return value
    repaired = dict(value)
    repaired["payload_json"] = loaded
    return repaired
def _coerce_media_request(value: object) -> str | object:
    if value is True:
        return "consider_available_candidate"
    if value is False or value is None:
        return "none"
    if isinstance(value, str):
        stripped = value.strip()
        lowered = stripped.lower()
        if lowered in {"", "none", "false", "no"}:
            return "none"
        if lowered in {"true", "photo", "yes", "consider_available_candidate"}:
            return "consider_available_candidate"
    return value
def _postel_expression_draft(value: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, item in value.items():
        if key not in _EXPRESSION_DRAFT_KNOWN_KEYS:
            continue
        if item is None and key in _NULL_PADDING_EXPRESSION_KEYS:
            continue
        cleaned[key] = item
    photo = cleaned.pop("photo", None)
    if "media_request" not in cleaned:
        if photo is True or (
            isinstance(photo, str) and photo.strip().lower() in {"true", "yes", "photo"}
        ):
            cleaned["media_request"] = "consider_available_candidate"
        else:
            cleaned["media_request"] = "none"
    else:
        cleaned["media_request"] = _coerce_media_request(cleaned["media_request"])
    if "media_source_refs" not in cleaned:
        if isinstance(photo, str) and photo.strip() not in {"", "true", "false", "none", "yes", "photo"}:
            cleaned["media_source_refs"] = [photo.strip()]
        else:
            cleaned["media_source_refs"] = []
    elif cleaned["media_source_refs"] is None:
        cleaned["media_source_refs"] = []
    if "world_claims" not in cleaned or cleaned["world_claims"] is None:
        cleaned["world_claims"] = []
    if "cadence" not in cleaned or cleaned["cadence"] is None:
        cleaned["cadence"] = "conversational"
    for key in (
        "response_expectation",
        "response_expectation_assessment",
        "revisit",
        "leading_typing_beat",
    ):
        item = cleaned.get(key)
        if item is not None and not isinstance(item, dict):
            cleaned.pop(key, None)
    if "messages" in cleaned and "beats" not in cleaned:
        messages = cleaned.get("messages")
        if (
            isinstance(messages, list)
            and messages
            and all(isinstance(item, str) and item.strip() for item in messages)
        ):
            cleaned["beats"] = [
                {"modality": "text", "text": item.strip()} for item in messages
            ]
            cleaned.pop("messages", None)
    beats = cleaned.get("beats")
    if isinstance(beats, list):
        cleaned["beats"] = [
            (
                {key: item[key] for key in item if key in _EXPRESSION_BEAT_KNOWN_KEYS}
                if isinstance(item, dict)
                else item
            )
            for item in beats
        ]
    return cleaned
def _postel_expression_raw(raw: str) -> str:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return raw
    if not isinstance(value, dict):
        return raw
    wrapped = value.get("expression_draft")
    if set(value) == {"expression_draft"} and isinstance(wrapped, dict):
        return json.dumps(
            {"expression_draft": _postel_expression_draft(wrapped)},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return json.dumps(
        _postel_expression_draft(value),
        ensure_ascii=False,
        separators=(",", ":"),
    )
def materialize_expression_draft(
    *,
    raw: str,
    request: ModelInput,
    capabilities: ExpressionDraftCapabilities,
    quick_recovery: bool,
    stable_identity_source_refs: frozenset[str] = frozenset(),
    private_state_context_json: str | None = None,
    source_ref_aliases: SourceRefAliasTable | None = None,
    require_explicit_authored_decision_fields: bool = False,
    prehistory_source_authority_context_json: str | None = None,
) -> dict[str, object]:
    return _strict_materialize_expression_draft(
        raw=_postel_expression_raw(raw) if isinstance(raw, str) else raw,
        request=request,
        capabilities=capabilities,
        quick_recovery=quick_recovery,
        stable_identity_source_refs=stable_identity_source_refs,
        private_state_context_json=private_state_context_json,
        source_ref_aliases=source_ref_aliases,
        prehistory_source_authority_context_json=prehistory_source_authority_context_json,
        require_explicit_authored_decision_fields=require_explicit_authored_decision_fields,
    )
def _role_result_correction_instruction(
    correction: Mapping[str, object], *, detail_in_coordinate: bool = False,
) -> str:
    failure_code = correction.get("failure_code")
    if not isinstance(failure_code, str) or not failure_code:
        raise ValueError("character interior role correction is malformed")
    detail = correction.get("failure_detail")
    if not isinstance(detail, str) or not detail.strip():
        detail = "上一轮结果没通过校验，但宿主没把具体原因写清楚。请按当前契约重写一份完整结果。"
    if detail_in_coordinate:
        detail = "见同一对象 coordinate.failure_detail 的完整失败原因；该诊断不是新的世界证据。"
    wait_guidance = ""
    if "wait" in detail and "秒" in detail:
        wait_guidance = (
            "若你仍选择定时等待，wait 请写成 30 到 86400 的整数秒（例如 3600），"
            "并同时写 waiting_for；若不选择定时等待，两项都省略。宿主不会推断或代填时长。"
        )
    return (
        "\n\n上一轮结果未通过校验，请按同一份钉住的 Context 和能力重写一份完整结果。"
        f"失败码 {failure_code}。具体原因：{detail} "
        + wait_guidance
        + "校验失败不替你决定要不要说话、说什么、或什么心情。"
    )
def _append_atomic_v3_correction(
    messages: list[dict[str, str]], correction: Mapping[str, object],
) -> None:
    user = json.loads(messages[1]["content"])
    snapshot = user.get("inner_life_snapshot") if isinstance(user, dict) else None
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("role_result_correction") != correction
        or "role_result_correction" in user
    ):
        raise ValueError("atomic v3 correction lacks its original wire coordinate")
    coordinate = snapshot.pop("role_result_correction")
    user["role_result_correction"] = {
        "instruction": _role_result_correction_instruction(correction, detail_in_coordinate=True),
        "coordinate": coordinate,
    }
    messages[1] = {
        "role": "user",
        "content": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }
PRIVATE_TURN_STATE_OPTIONAL_SPECIMEN_KEYS = (
    "keep_impression",
    "stuck_with_me",
    "noticed",
    "about_us",
    "why_us",
    "we_are",
    "calling_it",
    "said_as",
    "declared_display",
)
def _private_turn_state_shape_specimen() -> dict[str, object]:
    specimen: dict[str, object] = {
        "contract": "private-turn-state.1",
        "inner_state_summary": "<role:private_state_text>",
        "attended_source_refs": [],
    }
    for key in PRIVATE_TURN_STATE_OPTIONAL_SPECIMEN_KEYS:
        specimen[key] = None
    return specimen
def _compact_event_payload_grammar(
    *, response_expectation_assessment_required: bool, reply_only: bool,
) -> dict[str, object]:
    return {
        "encoding": "one JSON object serialized as the payload_json string",
        "exact_root_fields": ["protocol", "appraisal_draft", "events"],
        "additional_root_fields_allowed": False,
        "root_field_named_contract_allowed": False,
        "shape_only_nonsemantic_specimen": {
            "protocol": "character-interior-events.1",
            "appraisal_draft": {
                "appraise": True,
                "affect": "no_change",
                "brief_rationale": "<role:text>",
                "behavior_tendency": "<role:text>",
                "stance": "<role:text>",
                "display_strategy": "<role:text>",
                "confidence": "<role:confidence_bp>",
                "meanings": [
                    {
                        "meaning": "<role:text>",
                        "confidence": "<role:confidence_bp>",
                    }
                ],
                "attribution": "<role:choose:attribution>",
                "severity": "<role:severity_bp>",
            },
            "events": [
                {
                    "type": "head",
                    "private_turn_state": _private_turn_state_shape_specimen(),
                    "timing_choice": ("<role:choose:reply_only_timing>" if reply_only else "<role:choose:timing_choice>"),
                    "turn_posture": ("<role:choose:reply_only_turn_posture>" if reply_only else "<role:choose:turn_posture>"),
                    "cadence": "<role:choose:cadence>",
                    "beat": {
                        "modality": ("text" if reply_only else "<role:choose:visible_modality>"),
                        "text": "<role:visible_text>",
                    },
                    "stance": "<role:text>",
                    "brief_rationale": "<role:text>",
                    "confidence": "<role:confidence_bp>",
                    "response_expectation": ("<role:response_expectation_or_null>"),
                    "revisit": ("<role:revisit_or_null>"),
                    "response_expectation_assessment": (
                        {
                            "status": ("<role:choose:response_expectation_assessment_status>"),
                            "reason": "<role:text>",
                        }
                        if response_expectation_assessment_required
                        else "<role:response_expectation_assessment_or_null>"
                    ),
                    "world_claims": [],
                    "media_request": "<role:choose:media_request>",
                    "media_source_refs": [],
                },
                {"type": "end"},
            ],
        },
    }
def _compact_full_turn_transport_grammar(
    *,
    capabilities: ExpressionDraftCapabilities,
    response_expectation_assessment_required: bool,
) -> dict[str, object]:
    visible_modalities = [item for item in capabilities.modalities if item != "typing"]
    return {
        "grammar_id": "compact-full-turn-transport.2",
        "applies_to_result_kind": "full_turn",
        "wrapper_metadata_is_payload": False,
        "decoded_payload_json": _compact_event_payload_grammar(
            response_expectation_assessment_required=response_expectation_assessment_required,
            reply_only=False,
        ),
        "semantic_contract_references": {
            "appraisal_draft": "role-authored; host validates wire",
            "events": "role-authored; host validates wire",
        },
        "event_rules": {
            "order": "one head, zero or more beat, one exact end",
            "maximum_total_authored_beats": capabilities.max_beats,
            "head_projection": (
                "complete chosen ExpressionDraft fields except beats and "
                "episode_disposition; carry the first beat as beat"
            ),
            "continuation": {
                "exact_fields": ["type", "beat", "world_claims"],
                "type": "beat",
            },
            "end": {"type": "end"},
        },
        "domains": {
            "affect": ["no_change", "open", "update", "resolve", "supersede"],
            "attribution": [
                "user",
                "companion",
                "npc",
                "situation",
                "third_party",
                "unknown",
            ],
            "timing_choice": ["now", "later", "silent"],
            "turn_posture": ["continue", "interject", "supersede", "yield"],
            "cadence": ["conversational", "rapid", "hesitant", "escalating"],
            "response_expectation_assessment_status": [
                "fulfilled",
                "superseded",
                "still_pending",
                "uncertain",
            ],
            "visible_modality": visible_modalities,
            "media_request": ["none"]
            + (
                ["consider_available_candidate"]
                if capabilities.media_request_mode != "unavailable"
                else []
            ),
        },
        "response_expectation_assessment_required": (response_expectation_assessment_required),
        "marker_rule": (
            "Replace <role:...> type/domain placeholders with your own values; never copy them. "
            "Lifecycle, media, response-expectation, timing, typing, reaction, sticker and "
            "continuation fields follow their contracts. You choose whether to assert an "
            "external fact; if you do, its matching world_claim and source refs are required."
        ),
    }
def _compact_reply_only_transport_grammar(
    *,
    response_expectation_assessment_required: bool,
) -> dict[str, object]:
    return {
        "grammar_id": "compact-reply-only-transport.1",
        "applies_to_result_kind": "reply_only",
        "wrapper_metadata_is_payload": False,
        "decoded_payload_json": _compact_event_payload_grammar(
            response_expectation_assessment_required=response_expectation_assessment_required,
            reply_only=True,
        ),
        "semantic_contract_references": {
            "appraisal_draft": "role-authored; host validates wire",
            "events": "role-authored; host validates wire",
        },
        "domains": {
            "affect": ["no_change", "open", "update", "resolve", "supersede"],
            "attribution": [
                "user",
                "companion",
                "npc",
                "situation",
                "third_party",
                "unknown",
            ],
            "reply_only_timing": ["now", "later", "silent"],
            "reply_only_turn_posture": [None, "continue", "interject"],
            "cadence": ["conversational", "rapid", "hesitant", "escalating"],
            "media_request": ["none", "consider_available_candidate"],
            "response_expectation_assessment_status": [
                "fulfilled",
                "superseded",
                "still_pending",
                "uncertain",
            ],
        },
        "events": {
            "exact_sequence": ["head", "end"],
            "head_is_immediate_text_only": False,
            "head_allows_now_later_or_silent": True,
            "head_allows_media_request_on_now": True,
            "continuation_allowed": False,
        },
        "appraisal_carrier": {
            "canonical": True,
            "cross_turn_social_effect_fields_allowed": False,
            "affect_lifecycle_fields": (
                "add only those required by the role-chosen affect operation under the "
                "APPRAISAL SEMANTIC CONTRACT"
            ),
            "appraise_true_fields": (
                "when appraise is true, meanings, attribution and severity are "
                "required; the specimen already shows the complete true shape"
            ),
            "appraise_false_fields": (
                "when appraise is false, affect must be no_change and omit "
                "meanings, attribution, severity, components, episode_id and "
                "resolution_summary"
            ),
        },
        "marker_rule": (
            "Replace <role:...> type/domain placeholders with your own values; never copy them. "
            "Appraisal affect-lifecycle, attention and response-expectation fields follow their "
            "contracts. You choose whether to assert an external fact; if you do, its matching "
            "world_claim and source refs are required."
        ),
    }
class _CompactGateInvocationAudit(NamedTuple):
    provider_identity: _ProviderInvocationIdentity
    result_kind: str
    response_hash: str
    usage: ModelUsageProvenance | None
    model_id: str
    model_version: str
    pinned_input_hash: str
    cursor: tuple[int, int, int]
class _InboundRecallRequested(RuntimeError):
    def __init__(
        self,
        *,
        query: str,
        model_id: str,
        model_version: str,
        model_call_id: str,
        request_hash: str,
        response_hash: str,
        usage: ModelUsageProvenance | None,
        private_turn_state: PrivateTurnState | None,
        recall_parameters: CharacterRecallRequest | None = None,
    ) -> None:
        super().__init__("character interior recall requested")
        self.query = query
        self.recall_parameters = recall_parameters
        self.model_id = model_id
        self.model_version = model_version
        self.model_call_id = model_call_id
        self.request_hash = request_hash
        self.response_hash = response_hash
        self.usage = usage
        self.private_turn_state = private_turn_state
def _trace_source_closure_rejection(
    *,
    stage: SourceClosureTraceStage,
    raw: str,
    review: Any,
) -> None:
    emit_source_closure_trace(
        stage=stage,
        raw_candidate=raw,
        ci=tuple(review.unsupported_claim_indexes),
        v=tuple(review.visible_text_failures),
        p=tuple(review.private_turn_state_failures),
        visible_findings=tuple(review.visible_findings),
        discourse_resolved_visible_finding_indexes=tuple(
            review.discourse_resolved_visible_finding_indexes
        ),
    )
def _cache_key(request: ModelInput) -> tuple[str, ...]:
    trigger = request.trigger_message
    if trigger is None:
        raise ValueError("single-call inbound cognition requires a verified current message")
    return (request.trigger_ref, trigger.observation_ref, trigger.event_payload_hash)
def _model_input_request_hash(request: ModelInput) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return sha256(canonical.encode()).hexdigest()
def _with_visible_recall_traces(
    request: ModelInput,
    *traces: TrustedRecallTrace | None,
) -> ModelInput:
    expected = (
        request.evaluated_world_revision,
        request.evaluated_deliberation_revision,
        request.evaluated_ledger_sequence,
    )
    ordered: list[TrustedRecallTrace] = []
    seen: set[tuple[str, str, str]] = set()
    for trace in (*request.visible_source_recall_traces, *traces):
        if trace is None:
            continue
        audit = verify_trusted_recall_trace(trace)
        cursor = audit.evaluated_cursor or audit.index_cursor
        if (
            audit.trigger_ref != request.trigger_ref
            or (cursor.world_revision, cursor.deliberation_revision, cursor.ledger_sequence)
            != expected
        ):
            continue
        identity = (audit.trigger_ref, audit.result_hash, audit.embedding_version)
        if identity in seen:
            continue
        seen.add(identity)
        ordered.append(trace)
    return request.model_copy(update={"visible_source_recall_traces": tuple(ordered[-2:])})
def _failed_cache_key(request: ModelInput) -> tuple[str, ...]:
    return (
        *_cache_key(request),
        request.call_id,
        str(request.evaluated_world_revision),
        str(request.evaluated_deliberation_revision),
        str(request.evaluated_ledger_sequence),
        request.capsule_id,
        _model_input_request_hash(request),
    )
def _rejected_call_pin(request: ModelInput) -> str:
    content = json.loads(request.model_content_json)
    snapshot = content.get("inner_life_snapshot") if isinstance(content, dict) else None
    correction = snapshot.get("role_result_correction") if isinstance(snapshot, dict) else None
    if not isinstance(correction, dict) or (
        correction.get("contract") != "character-interior-role-result-correction.1"
        or correction.get("task") != "return_one_fresh_complete_role_result"
    ):
        return _model_input_request_hash(request)
    snapshot.pop("role_result_correction")
    normalized = request.model_copy(
        update={
            "model_content_json": json.dumps(
                content, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ),
        },
    )
    return _model_input_request_hash(normalized)
def _merge_rejected_call_audits(
    *groups: tuple[AuthoredCandidateInvocationAudit, ...],
) -> tuple[AuthoredCandidateInvocationAudit, ...]:
    by_call: dict[str, AuthoredCandidateInvocationAudit] = {}
    for group in groups:
        for audit in group:
            previous = by_call.get(audit.model_call_id)
            if previous is not None and previous != audit:
                raise ValueError("rejected author invocation changed its audit identity")
            by_call[audit.model_call_id] = audit
    if len(by_call) > 8:
        raise ValueError("rejected author invocation audit limit exceeded")
    return tuple(by_call.values())
def _provider_runtime_resource_ids(provider: object | None) -> frozenset[int]:
    if provider is None:
        return frozenset()
    resources: set[int] = set()
    visited: set[int] = set()
    def visit(candidate: object | None) -> None:
        if candidate is None or id(candidate) in visited:
            return
        visited.add(id(candidate))
        for attribute in ("client", "capacity_gate", "circuit_breaker"):
            value = getattr(candidate, attribute, None)
            if value is not None:
                resources.add(id(value))
        visit(getattr(candidate, "primary", None))
        visit(getattr(candidate, "fallback", None))
    visit(provider)
    return frozenset(resources)
class _PendingExpression:
    __slots__ = (
        "raw",
        "model_id",
        "route_tier",
        "usage",
        "private_state_context_json",
        "prehistory_source_authority_context_json",
        "source_ref_aliases",
        "origin_call_id",
        "origin_request_hash",
        "origin_world_revision",
        "origin_deliberation_revision",
        "origin_ledger_sequence",
        "winning_model_call_id",
        "winning_request_hash",
        "author_provider",
        "episode_disposition",
        "recall_trace",
        "prefetch_trace",
        "presented_prefetch_traces",
    )
    def __init__(
        self,
        *,
        raw: str,
        model_id: str,
        route_tier: str,
        usage: ModelUsageProvenance | None,
        private_state_context_json: str,
        prehistory_source_authority_context_json: str,
        source_ref_aliases: SourceRefAliasTable,
        origin_call_id: str,
        origin_request_hash: str,
        origin_world_revision: int,
        origin_deliberation_revision: int,
        origin_ledger_sequence: int,
        winning_model_call_id: str,
        winning_request_hash: str,
        author_provider: ChatCompletionModel,
        episode_disposition: str | None = None,
        recall_trace: TrustedRecallTrace | None = None,
        prefetch_trace: TrustedRecallTrace | None = None,
        presented_prefetch_traces: tuple[PresentedPrefetchTrace, ...] = (),
    ) -> None:
        self.raw = raw
        self.model_id = model_id
        self.route_tier = route_tier
        self.usage = usage
        self.private_state_context_json = private_state_context_json
        self.prehistory_source_authority_context_json = prehistory_source_authority_context_json
        self.source_ref_aliases = source_ref_aliases
        self.origin_call_id = origin_call_id
        self.origin_request_hash = origin_request_hash
        self.origin_world_revision = origin_world_revision
        self.origin_deliberation_revision = origin_deliberation_revision
        self.origin_ledger_sequence = origin_ledger_sequence
        self.winning_model_call_id = winning_model_call_id
        self.winning_request_hash = winning_request_hash
        self.author_provider = author_provider
        self.episode_disposition = episode_disposition
        self.recall_trace = recall_trace
        self.prefetch_trace = prefetch_trace
        self.presented_prefetch_traces = presented_prefetch_traces
class _CombinedInteriorStreamProvider:
    def __init__(
        self,
        *,
        request: ModelInput,
        provider: ChatCompletionModel,
        stream_adapter: _ExpressionDraftWire,
        temperature: float,
        model_version: str,
    ) -> None:
        self.model = str(getattr(provider, "model", "character-interior-stream"))
        self.reports_exact_request_emission = bool(
            getattr(provider, "reports_exact_request_emission", False)
        )
        self.supports_required_tool_choice = bool(
            getattr(provider, "supports_required_tool_choice", False)
        )
        self.supports_strict_tool_choice = bool(
            getattr(provider, "supports_strict_tool_choice", False)
        )
        self.single_tool_selection_mode = getattr(provider, "single_tool_selection_mode", "forced")
        self.single_tool_response_carrier = getattr(provider, "single_tool_response_carrier", "native")
        self._request = request
        self._provider = provider
        self._stream_adapter = stream_adapter
        self._temperature = temperature
        self._model_version = model_version
        self._generation = stream_adapter._stream_generation(request)  # noqa: SLF001
        self._provider_identity: _ProviderInvocationIdentity | None = None
        self._messages: list[dict[str, str]] | None = None
        self._head_raw: str | None = None
        self._head_requested = False
        self._retirement: PhysicalProviderInvocationAudit | None = None
    @property
    def provider_identity(self) -> _ProviderInvocationIdentity:
        if self._provider_identity is None:
            raise RuntimeError("character interior stream has no provider identity")
        return self._provider_identity
    @property
    def head_raw(self) -> str:
        if self._head_raw is None:
            raise RuntimeError("character interior stream has no head")
        return self._head_raw
    @property
    def retirement(self) -> PhysicalProviderInvocationAudit | None:
        return self._retirement
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
        tool_contract_identity: dict[str, str] | None = None,
    ) -> str:
        if self._head_requested:
            self._retire_predecessor()
            return await self._delegate_completion(
                messages,
                temperature=temperature,
                tools=tools,
                tool_choice=tool_choice,
            )
        self._head_requested = True
        identity = _provider_invocation_identity(
            parent_call_id=self._request.call_id,
            purpose="paired_cognition_initial",
            messages=messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            tool_contract_identity=tool_contract_identity,
        )
        self._provider_identity = identity
        self._messages = messages
        raw, _usage, returned_identity, _complete = await self._stream_adapter._unit_stream_result(  # noqa: SLF001
            request=self._request,
            messages=messages,
            temperature=temperature,
            part="head",
            provider_identity=identity,
            stream_generation=self._generation,
            tools=tools,
            tool_choice=tool_choice,
        )
        if returned_identity != identity:
            raise RuntimeError("character interior stream changed provider identity")
        self._head_raw = raw
        return raw
    async def complete_json_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> tuple[str, object]:
        self._retire_predecessor()
        return await self._delegate_metered_completion(
            messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            json_mode=True,
        )
    async def complete_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
    ) -> tuple[str, object]:
        self._retire_predecessor()
        return await self._delegate_metered_completion(
            messages,
            temperature=temperature,
            json_mode=False,
        )
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
        tool_contract_identity: dict[str, str] | None = None,
    ) -> str:
        return await self.complete_json(
            messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            tool_contract_identity=tool_contract_identity,
        )
    async def tail(
        self,
        request: ModelInput,
    ) -> tuple[str, ModelUsageProvenance | None, str]:
        messages = self._messages
        if messages is None:
            raise RuntimeError("character interior stream tail preceded its head")
        raw, usage_raw, identity, complete_raw = await self._stream_adapter._unit_stream_result(  # noqa: SLF001
            request=request,
            messages=messages,
            temperature=self._temperature,
            part="tail",
            provider_identity=self.provider_identity,
            stream_generation=self._generation,
        )
        if identity != self.provider_identity or complete_raw is None:
            raise RuntimeError("character interior stream tail lost physical identity")
        usage = ModelUsageProvenance.model_validate(usage_raw) if usage_raw is not None else None
        return raw, usage, complete_raw
    async def consume_control_transfer(
        self,
    ) -> tuple[ModelUsageProvenance | None, str]:
        (
            usage_raw,
            complete_raw,
        ) = await self._stream_adapter._consume_completed_unit_stream_control_transfer(  # noqa: SLF001
            request=self._request,
            provider_identity=self.provider_identity,
            stream_generation=self._generation,
        )
        usage = ModelUsageProvenance.model_validate(usage_raw) if usage_raw is not None else None
        return usage, complete_raw
    def cancel(self) -> None:
        self._stream_adapter._cancel_unit_stream_for(self._request)  # noqa: SLF001
    def _retire_predecessor(self) -> None:
        if self._head_requested and self._retirement is None:
            self._retirement = self.retirement_audit(
                model_id=str(getattr(self._provider, "model", self.model)),
                model_version=self._model_version,
            )
    def retirement_audit(
        self,
        *,
        model_id: str,
        model_version: str,
    ) -> PhysicalProviderInvocationAudit:
        key = self._stream_adapter._unit_stream_key(self._request)  # noqa: SLF001
        session = self._stream_adapter._unit_stream_sessions.get(key)  # noqa: SLF001
        complete_raw: str | None = None
        usage: ModelUsageProvenance | None = None
        cancellation_confirmed = bool(session is not None and session.completed.cancelled())
        if session is not None and session.completed.done() and not session.completed.cancelled():
            try:
                _head, _tail, usage_raw, complete_raw = session.completed.result()
            except BaseException:
                complete_raw = None
            else:
                if usage_raw is not None:
                    usage = ModelUsageProvenance.model_validate(usage_raw)
        provider_identity = self.provider_identity
        head_identity = _stream_unit_identity(provider_identity, "head")
        tail_identity = _stream_unit_identity(provider_identity, "tail")
        self.cancel()
        completed = complete_raw is not None
        outcome = (
            "completed" if completed else "cancelled" if cancellation_confirmed else "unresolved"
        )
        return PhysicalProviderInvocationAudit(
            model_call_id=provider_identity.model_call_id,
            request_hash=provider_identity.request_hash,
            model_id=model_id,
            model_version=model_version,
            outcome=outcome,
            failure_code=(
                None
                if completed
                else "stream_reselected"
                if cancellation_confirmed
                else "stream_reselection_unresolved"
            ),
            response_hash=(
                sha256(complete_raw.encode("utf-8")).hexdigest()
                if complete_raw is not None
                else None
            ),
            usage_status=(
                "provider_reported"
                if usage is not None
                else "unresolved"
                if completed or not cancellation_confirmed
                else "cancelled"
            ),
            usage=usage,
            semantic_model_call_ids=(
                head_identity.model_call_id,
                tail_identity.model_call_id,
            ),
        )
    async def _delegate_completion(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str:
        operation = getattr(self._provider, "complete_json", None) if tools is not None else None
        if not callable(operation):
            operation = getattr(self._provider, "complete", None)
        if not callable(operation):
            raise RuntimeError("character interior correction provider is unavailable")
        return await operation(
            messages,
            temperature=temperature,
            **({"tools": tools, "tool_choice": tool_choice} if tools is not None else {}),
        )
    async def _delegate_metered_completion(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
        json_mode: bool,
    ) -> tuple[str, object]:
        operation = (
            getattr(self._provider, "complete_json_with_usage", None)
            if json_mode
            else getattr(self._provider, "complete_with_usage", None)
        )
        if not callable(operation):
            operation = getattr(self._provider, "complete_with_usage", None)
        if not callable(operation):
            raise RuntimeError("metered character interior correction is unavailable")
        result = await operation(
            messages,
            temperature=temperature,
            **({"tools": tools, "tool_choice": tool_choice} if tools is not None else {}),
        )
        if not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[0], str):
            raise ValueError("metered character correction must return (text, usage)")
        return result
    def __getattr__(self, name: str) -> object:
        return getattr(self._provider, name)
def _retired_stream_candidate_audits(
    retirement: PhysicalProviderInvocationAudit | None,
) -> tuple[AuthoredCandidateInvocationAudit, ...]:
    if retirement is None or retirement.outcome != "completed":
        return ()
    if retirement.response_hash is None:
        return ()
    return (
        AuthoredCandidateInvocationAudit(
            purpose="paired_cognition_stream",
            model_call_id=retirement.model_call_id,
            request_hash=retirement.request_hash,
            response_hash=retirement.response_hash,
            model_id=retirement.model_id,
            model_version=retirement.model_version,
            outcome="validation_rejected",
            usage=retirement.usage,
        ),
    )
class _FailedExpressionDetail:
    __slots__ = (
        "raw",
        "violation",
        "origin_call_id",
        "origin_request_hash",
        "origin_world_revision",
        "origin_deliberation_revision",
        "origin_ledger_sequence",
    )
    def __init__(
        self,
        *,
        raw: str,
        violation: str,
        origin_call_id: str,
        origin_request_hash: str,
        origin_world_revision: int,
        origin_deliberation_revision: int,
        origin_ledger_sequence: int,
    ) -> None:
        self.raw = raw
        self.violation = violation
        self.origin_call_id = origin_call_id
        self.origin_request_hash = origin_request_hash
        self.origin_world_revision = origin_world_revision
        self.origin_deliberation_revision = origin_deliberation_revision
        self.origin_ledger_sequence = origin_ledger_sequence
class _BoundedKeySet:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._items: OrderedDict[tuple[str, ...], None] = OrderedDict()
    def add(self, key: tuple[str, ...]) -> None:
        self._items.pop(key, None)
        self._items[key] = None
        while len(self._items) > self._limit:
            self._items.popitem(last=False)
    def discard(self, key: tuple[str, ...]) -> None:
        self._items.pop(key, None)
    def __contains__(self, key: object) -> bool:
        return key in self._items
def _merge_evidence(
    *groups: tuple[ProposalEvidenceRef, ...],
) -> tuple[ProposalEvidenceRef, ...]:
    by_ref: dict[str, ProposalEvidenceRef] = {}
    for group in groups:
        for evidence in group:
            previous = by_ref.get(evidence.ref_id)
            if previous is not None and previous != evidence:
                raise ValueError("inbound cognition changed one evidence binding")
            by_ref[evidence.ref_id] = evidence
    return tuple(by_ref.values())
def _merge_cognition_outputs(
    *, appraisal: ModelOutput | None, expression: ModelOutput
) -> ModelOutput:
    expression_proposal = validate_proposal_envelope(expression.raw_proposal)
    if appraisal is None:
        return expression
    appraisal_proposal = validate_proposal_envelope(appraisal.raw_proposal)
    if not isinstance(appraisal_proposal, DecisionProposal):
        raise ValueError("inbound appraisal did not return a DecisionProposal")
    state_changes = _cognition_state_changes(appraisal_proposal)
    if not state_changes:
        return expression
    _validate_cognition_visible_spans(
        state_changes=state_changes,
        expression_proposal=expression_proposal,
    )
    evidence = _merge_evidence(
        appraisal_proposal.evidence_refs,
        expression_proposal.evidence_refs,
    )
    expression_changes = expression_proposal.proposed_changes
    if isinstance(expression_proposal, DecisionProposal):
        merged = expression_proposal.model_copy(
            update={
                "schema_registry_version": appraisal_proposal.schema_registry_version,
                "evidence_refs": evidence,
                "proposed_changes": (*state_changes, *expression_changes),
                "appraisals": appraisal_proposal.appraisals,
                "affect_tendencies": appraisal_proposal.affect_tendencies,
                "affect_decision": appraisal_proposal.affect_decision,
            }
        )
        merged = DecisionProposal.model_validate(merged.model_dump(mode="python"))
    elif isinstance(expression_proposal, MinimalProposal):
        merged = DecisionProposal(
            schema_registry_version=appraisal_proposal.schema_registry_version,
            proposal_id=expression_proposal.proposal_id,
            trigger_ref=expression_proposal.trigger_ref,
            evaluated_world_revision=expression_proposal.evaluated_world_revision,
            evidence_refs=evidence,
            proposed_changes=(*state_changes, *expression_changes),
            action_intents=expression_proposal.action_intents,
            confidence=expression_proposal.confidence,
            brief_rationale=expression_proposal.brief_rationale,
            private_turn_state=expression_proposal.private_turn_state,
            appraisals=appraisal_proposal.appraisals,
            affect_tendencies=appraisal_proposal.affect_tendencies,
            affect_decision=appraisal_proposal.affect_decision,
            behavior_tendency=appraisal_proposal.behavior_tendency,
            stance=expression_proposal.stance,
            display_strategy=appraisal_proposal.display_strategy,
            timing_choice=(
                "silent"
                if not expression_proposal.proposed_changes
                and not expression_proposal.action_intents
                else "later"
                if len(expression_proposal.action_intents) == 1
                and expression_proposal.action_intents[0].kind == "followup"
                else "now"
            ),
            response_expectation_assessment=(expression_proposal.response_expectation_assessment),
        )
    else:
        raise ValueError("inbound expression returned an unsupported proposal kind")
    return expression.model_copy(update={"raw_proposal": merged.model_dump(mode="json")})
def _cognition_state_changes(appraisal_proposal: DecisionProposal) -> tuple[Any, ...]:
    return tuple(
        change
        for change in appraisal_proposal.proposed_changes
        if change.kind
        in {
            "appraisal_transition",
            "life_intent",
        "world_plan_response",
            "affect_transition",
            "relationship_signal",
            "relationship_commitment",
            "interaction_act",
        }
    )
def _validate_cognition_visible_spans(
    *,
    state_changes: tuple[Any, ...],
    expression_proposal: object,
) -> None:
    visible_texts = _expression_inline_texts(expression_proposal)
    for change in state_changes:
        payload = change.payload.value()
        spans: tuple[object, ...] = ()
        if change.kind == "relationship_commitment":
            spans = (payload.get("visible_text_span"),)
        elif (
            change.kind == "interaction_act"
            and payload.get("source_scope") == "delivered_expression"
        ):
            spans = (payload.get("source_text_span"), payload.get("object_label"))
        for span in spans:
            if span is None:
                continue
            if (
                not isinstance(span, str)
                or sum(
                    interaction_act_overlapping_occurrence_count(
                        source_text=text,
                        selected_text=span,
                    )
                    for text in visible_texts
                )
                != 1
            ):
                raise ValueError(
                    f"{change.kind} visible span must occur exactly once in the expression"
                )
def _validate_materialized_cognition_visible_spans(
    *,
    appraisal_proposal: object,
    expression_proposal: object,
) -> None:
    appraisal = validate_proposal_envelope(appraisal_proposal)
    if not isinstance(appraisal, DecisionProposal):
        raise ValueError("inbound appraisal did not return a DecisionProposal")
    expression = validate_proposal_envelope(expression_proposal)
    _validate_cognition_visible_spans(
        state_changes=_cognition_state_changes(appraisal),
        expression_proposal=expression,
    )
def _expression_inline_texts(proposal: object) -> tuple[str, ...]:
    changes = getattr(proposal, "proposed_changes", ())
    expression_changes = tuple(
        change
        for change in changes
        if change.kind == "expression_plan_transition" and change.transition == "accept"
    )
    if len(expression_changes) != 1:
        return ()
    drafts = expression_changes[0].payload.value().get("beat_drafts")
    if not isinstance(drafts, list):
        return ()
    texts: list[str] = []
    for item in drafts:
        if not isinstance(item, dict):
            continue
        text = item.get("inline_text")
        if isinstance(text, str) and text:
            texts.append(text)
    return tuple(texts)
class _PairedAppraisalMaterializer:
    supports_immediate_emotion = True
    def __init__(self, owner: "_InboundCharacterAuthor") -> None:
        self._owner = owner
    def has_hedge_provider(self, _request: ModelInput) -> bool:
        return False
    def source_closure_review_enabled(self) -> bool:
        return False
    def shadow_observer_provider_available(self, _request: ModelInput) -> bool:
        return self._owner._expression_episode_observer is not None
    async def propose_shadow_observer(self, request: ModelInput) -> ModelOutput:
        return await self._owner._propose_shadow_episode_candidate(request)
    def accept_candidate(self, request: ModelInput) -> None:
        self._owner._accept_candidate_pending(request)
    def discard_candidate(self, request: ModelInput) -> None:
        self._owner._discard_candidate_pending(request)
    async def propose(self, request: ModelInput) -> ModelOutput:
        return await self._owner._propose_appraisal(request)
class _PairedExpressionMaterializer:
    def __init__(self, owner: "_InboundCharacterAuthor") -> None:
        self._owner = owner
    def has_hedge_provider(self, _request: ModelInput) -> bool:
        return False
    def source_closure_review_enabled(self) -> bool:
        return self._owner._source_closure_reviewer is not None
    def stream_provider_available(self, _request: ModelInput) -> bool:
        adapter = self._owner._routed_expression
        available = getattr(adapter, "stream_provider_available", None)
        if callable(available):
            return bool(available(_request))
        available = getattr(adapter, "expression_unit_stream_available", None)
        return bool(callable(available) and available())
    def shadow_observer_provider_available(self, _request: ModelInput) -> bool:
        return self._owner._expression_episode_observer is not None
    def install_recall_coordinator(self, coordinator: RecallCoordinator) -> None:
        self._owner.install_recall_coordinator(coordinator)
    def delegate_recall_to_character_interior(self) -> None:
        self._owner.delegate_recall_to_character_interior()
    def character_interior_owns_recall(self) -> bool:
        return self._owner._character_interior_recall_delegate and self._owner._recall is None
    async def propose_stream_head(self, request: ModelInput) -> ModelOutput:
        return await self._owner._routed_expression.propose_stream_head(request)
    async def propose_stream_tail(self, request: ModelInput) -> ModelOutput:
        return await self._owner._routed_expression.propose_stream_tail(request)
    def advance_expression_attention(self, attention_ref: str) -> None:
        self._owner._routed_expression.advance_expression_attention(attention_ref)
    async def propose_shadow_observer(self, request: ModelInput) -> ModelOutput:
        return await self._owner._propose_shadow_episode_candidate(request)
    def accept_candidate(self, request: ModelInput) -> None:
        self._owner._routed_expression.accept_candidate(request)
    def discard_candidate(self, request: ModelInput) -> None:
        self._owner._routed_expression.discard_candidate(request)
    def bind_same_call_paired_request(self, request: ModelInput) -> ModelInput:
        key = _cache_key(request)
        candidate = self._owner._candidate_pending.pop((key, request.call_id), None)
        if candidate is not None:
            self._owner._pending[key] = candidate
            self._owner._pending.move_to_end(key)
            while len(self._owner._pending) > _MAX_PENDING_DRAFTS:
                self._owner._pending.popitem(last=False)
            if not second_candidate_is_independent():
                self._owner._discard_other_candidate_pending(key)
        pending = self._owner._pending.get(key)
        if pending is None:
            return request
        if pending.recall_trace is not None or pending.prefetch_trace is not None:
            raise RuntimeError("paired inbound recall must be owned by CharacterInterior")
        return request.model_copy(update={"model_content_json": pending.private_state_context_json})
    async def propose(self, request: ModelInput) -> ModelOutput:
        key = _cache_key(request)
        pending = self._owner._pending.pop(key, None)
        if pending is None:
            failed_key = _failed_cache_key(request)
            if key in self._owner._terminal_authored_expression_combined:
                stored = self._owner._failed_details.get(failed_key)
                extra = (
                    _role_failure_payload_kwargs(stored.raw, stored.violation)
                    if stored is not None
                    else {"failure_detail": "表达草稿第二次仍没通过结构校验。"}
                )
                raise ValidationTechnicalFailure(
                    "authored_expression_reselection_invalid",
                    **_ensure_reselection_detail(extra),
                )
            if failed_key in self._owner._failed_combined:
                stored = self._owner._failed_details.get(failed_key)
                self._owner._failed_combined.discard(failed_key)
                repaired = await self._owner._resume_failed_expression(
                    request,
                    failed_key,
                )
                if repaired is not None:
                    return repaired
                extra = (
                    _role_failure_payload_kwargs(stored.raw, stored.violation)
                    if stored is not None
                    else {
                        "failure_detail": (
                            "表达草稿没通过结构校验，且没有留下可核对的失败原因。"
                        )
                    }
                )
                raise ValidationTechnicalFailure(
                    "paired_expression_reselection_invalid",
                    attempted_model_id=self._owner._model_id_for(request),
                    attempted_model_version=self._owner.VERSION,
                    **_ensure_reselection_detail(extra),
                )
            raise ValidationTechnicalFailure(
                "paired_expression_missing",
                attempted_model_id=self._owner._model_id_for(request),
                attempted_model_version=self._owner.VERSION,
                failure_detail="这一轮没有可用的表达草稿；请按当前契约重写一份完整结果。",
            )
        carried_recall_trace = pending.recall_trace
        carried_prefetch_trace = pending.prefetch_trace
        carried_presented_prefetch_traces = pending.presented_prefetch_traces
        target_cursor = RecallCursor(
            world_revision=request.evaluated_world_revision,
            deliberation_revision=request.evaluated_deliberation_revision,
            ledger_sequence=request.evaluated_ledger_sequence,
        )
        if carried_recall_trace is not None:
            if self._owner._recall is None:
                raise ValueError("paired recall runtime is unavailable")
            carried_recall_trace = self._owner._recall.carry_forward(
                carried_recall_trace,
                evaluated_cursor=target_cursor,
                trigger_ref=request.trigger_ref,
            )
        if carried_prefetch_trace is not None:
            if self._owner._recall is None:
                raise ValueError("paired prefetch runtime is unavailable")
            carried_prefetch_trace = self._owner._recall.carry_forward(
                carried_prefetch_trace,
                evaluated_cursor=target_cursor,
                trigger_ref=request.trigger_ref,
            )
        if carried_presented_prefetch_traces:
            if self._owner._recall is None:
                raise ValueError("paired prefetch presentation runtime is unavailable")
            carried_presented_prefetch_traces = tuple(
                presentation.model_copy(
                    update={
                        "trace": self._owner._recall.carry_forward(
                            presentation.trace,
                            evaluated_cursor=target_cursor,
                            trigger_ref=request.trigger_ref,
                        )
                    }
                )
                for presentation in carried_presented_prefetch_traces
            )
        model_content_json = pending.private_state_context_json
        for trace in (carried_prefetch_trace, carried_recall_trace):
            if trace is not None:
                model_content_json = augment_model_content_with_recall(
                    model_content_json,
                    verify_trusted_recall_trace(trace),
                )
        if carried_prefetch_trace is not None or carried_recall_trace is not None:
            model_content_json = mark_recall_budget_consumed(model_content_json)
        expression_request = _with_visible_recall_traces(
            request,
            carried_prefetch_trace,
            carried_recall_trace,
        ).model_copy(update={"model_content_json": model_content_json})
        expression_request_hash = _model_input_request_hash(expression_request)
        origin_identity_changed = (
            pending.origin_call_id != expression_request.call_id
            or pending.origin_request_hash != expression_request_hash
        )
        if origin_identity_changed:
            raise ValidationTechnicalFailure(
                "paired_expression_origin_changed",
                model_call_id=pending.winning_model_call_id,
                request_hash=pending.winning_request_hash,
                attempted_model_id=pending.model_id,
                attempted_model_version=self._owner.VERSION,
                usage=pending.usage,
                failure_detail=(
                    "这一轮的表达草稿和当时一起写的 appraisal 对不上号了。"
                    "请按当前钉住的 Context 重写一份完整结果。"
                ),
            )
        usage = pending.usage
        winning_model_call_id = pending.winning_model_call_id
        winning_request_hash = pending.winning_request_hash
        winning_model_id = pending.model_id
        winning_episode_disposition = pending.episode_disposition
        try:
            proposal = materialize_expression_draft(
                raw=pending.raw,
                request=expression_request,
                capabilities=self._owner._capabilities,
                quick_recovery=False,
                stable_identity_source_refs=self._owner._stable_identity_source_refs,
                private_state_context_json=pending.private_state_context_json,
                source_ref_aliases=pending.source_ref_aliases,
                prehistory_source_authority_context_json=(
                    pending.prehistory_source_authority_context_json
                ),
                require_explicit_authored_decision_fields=(
                    self._owner._require_explicit_authored_decision_fields
                ),
            )
        except (TypeError, ValueError) as exc:
            raise ValidationTechnicalFailure(
                "paired_expression_materialization_changed",
                model_call_id=pending.winning_model_call_id,
                request_hash=pending.winning_request_hash,
                attempted_model_id=pending.model_id,
                attempted_model_version=self._owner.VERSION,
                usage=pending.usage,
                **_role_failure_payload_kwargs(pending.raw, exc),
            ) from exc
        reviewer = self._owner._source_closure_reviewer
        if reviewer is not None:
            review_result = await review_expression_with_candidate_external_coverage(
                reviewer=reviewer,
                inventory_model=None,
                report_relative_reviewer=self._owner._report_relative_reviewer,
                request=expression_request,
                raw=pending.raw,
                identity_frame=self._owner._identity_frame,
                model_visible_context_json=pending.private_state_context_json,
                source_ref_aliases=pending.source_ref_aliases,
                review_claim_free_candidates=self._owner._review_claim_free_candidates,
            )
            if review_result.usage is not None:
                usage = _combine_usage(
                    usage,
                    review_result.usage,
                    expression_request.call_id,
                )
            review = review_result.review
            if review is not None and review.decision == "unsupported":
                _trace_source_closure_rejection(
                    stage="initial_rejection",
                    raw=pending.raw,
                    review=review,
                )
            if review is not None and review.decision == "unsupported":
                violation = source_closure_violation(review)
                if not begin_validation_reselection_recovery():
                    _trace_source_closure_rejection(
                        stage="reselection_not_attempted",
                        raw=pending.raw,
                        review=review,
                    )
                    raise ValueError(violation)
                repair_timeout = fit_secondary_call_timeout(_CLAIM_REPAIR_TIMEOUT_SECONDS)
                if repair_timeout is None:
                    _trace_source_closure_rejection(
                        stage="reselection_not_attempted",
                        raw=pending.raw,
                        review=review,
                    )
                    raise ValueError(violation)
                self._owner._reject_source_reselection(
                    request=expression_request, provider=pending.author_provider,
                    raw=pending.raw, review=review,
                )
        if winning_episode_disposition is not None:
            proposal = {
                **proposal,
                "episode_disposition": winning_episode_disposition,
            }
        return ModelOutput(
            model_id=winning_model_id,
            model_version=self._owner.VERSION,
            raw_proposal=proposal,
            input_tokens=usage.input_tokens if usage is not None else None,
            output_tokens=usage.output_tokens if usage is not None else None,
            usage=usage,
            winning_model_call_id=winning_model_call_id,
            winning_request_hash=winning_request_hash,
            episode_disposition=winning_episode_disposition,
            recall_trace=carried_recall_trace,
            prefetch_trace=carried_prefetch_trace,
            presented_prefetch_traces=carried_presented_prefetch_traces,
        )

def _visible_expression_shape(value: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in sorted(value)[:16]:
        item = value[key]
        if isinstance(item, list):
            item_types = ",".join(type(child).__name__ for child in item[:8])
            kind = f"list[{item_types}]"
        else:
            kind = type(item).__name__
        parts.append(f"{key}:{kind}")
    if len(value) > 16:
        parts.append(f"+{len(value) - 16}-keys")
    return ";".join(parts)
def _parse_combined(raw: str) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, str):
        raise ValueError("combined cognition model did not return text")
    candidate = raw.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) < 3 or not lines[-1].strip().startswith("```"):
            raise ValueError("combined cognition model returned an unclosed JSON fence")
        candidate = "\n".join(lines[1:-1]).strip()
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        try:
            value = loads_one_json_object(candidate)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "combined cognition model did not return one JSON object"
            ) from exc
    if not isinstance(value, dict):
        raise ValueError("combined cognition model must return an object")
    value = _postel_compact_gate_carrier(value)
    if len(value) == 2:
        aliases: dict[str, object] = {}
        for key, item in value.items():
            normalized = "".join(character for character in key.lower() if character.isalpha())
            if normalized in {"appraisal", "appraisaldraft"}:
                canonical = "appraisal_draft"
            elif normalized in {"expression", "expressiondraft"}:
                canonical = "expression_draft"
            else:
                break
            if canonical in aliases:
                break
            aliases[canonical] = item
        if set(aliases) == {"appraisal_draft", "expression_draft"}:
            value = aliases
    compiled = _compile_combined_cognition_envelope(value)
    if compiled is not None:
        value = compiled
    authored = value
    slim = compile_slim_consider_payload(value, allow_nontext=True)
    if slim is not None:
        value = slim
    if set(value) != {"appraisal_draft", "expression_draft"}:
        raise ValueError(
            "combined cognition must contain exactly appraisal_draft and expression_draft"
        )
    if not all(isinstance(value[key], dict) for key in value):
        raise ValueError("combined cognition drafts must be objects")
    value = attach_hitchhiked_relationship_residue(value, authored=authored)
    private_state = value["expression_draft"].get("private_turn_state")
    if isinstance(private_state, dict):
        validate_authored_impression_retention(private_state, appraisal=value["appraisal_draft"])
    return value  # type: ignore[return-value]
