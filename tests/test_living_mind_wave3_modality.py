from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    _CONVERSATION_AUTHORITY,
    _CONVERSATION_FIELDS,
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
    InboundToolContracts,
    expand_atomic_slim_payload,
)
from companion_daemon.world_v2.declared_due import (
    collect_clock_wake_dues,
    select_clock_wake,
)
from companion_daemon.world_v2.deliberation import (
    DeliberationResult,
    ModelInput,
    ModelResultAudit,
    ModelRoute,
    TriggerMessage,
)
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.expression_draft import (
    ExpressionBeatDraftChoice,
    ExpressionDraft,
    QQ_NAPCAT_EXPRESSION_CAPABILITIES,
    TEXT_ONLY_EXPRESSION_CAPABILITIES,
    materialize_expression_draft,
    validate_expression_draft_capabilities,
)
from companion_daemon.world_v2.expression_plan_acceptance import (
    ExpressionPlanBudgetPolicy,
    derive_expression_plan_material,
)
from companion_daemon.world_v2.expression_plan_atomic_recorder import (
    ExpressionPlanAtomicRecorder,
)
from companion_daemon.world_v2.expression_reconsideration import (
    beat_requires_deterministic_interjection_cancel,
    expression_beat_is_gated,
    expression_reconsideration_events_for_observation,
)
from companion_daemon.world_v2.expression_reconsideration_runtime import (
    ExpressionReconsiderationRuntime,
)
from companion_daemon.world_v2.ledger import AcceptedLedgerBatchIssuer
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.platform_host import WorldV2PlatformHost
from companion_daemon.world_v2.post_send_micro_followup import (
    MICRO_FOLLOWUP_CANCEL_POLICY,
    collect_micro_followup_wake_dues,
    derive_cancellation_token_for_action,
    evaluate_micro_followup_cancellation,
)
from companion_daemon.world_v2.present_prompt import compile_slim_consider_payload
from companion_daemon.world_v2.proposal_audit import (
    ProposalAuditContext,
    ProposalAuditRecorder,
)
from companion_daemon.world_v2.proposal_envelope import ProposalEvidenceRef
from companion_daemon.world_v2.schemas import (
    BudgetAccount,
    ClaimLease,
    ExecutionReceipt,
    Observation,
    WorldEvent,
)
from companion_daemon.world_v2.sticker_vault import (
    BUILTIN_MEME_ENTRIES,
    StickerVaultEntry,
    format_sticker_palette_entry,
    select_bounded_sticker_palette,
)

NOW = datetime(2026, 11, 23, 14, 0, 0, tzinfo=UTC)
WORLD_ID = "world:wave3-modality"
CHARACTER_REF = "character:zhizhi"
USER_REF = "user:geoff"
RECIPIENT_REF = "chat:qq:user:geoff"


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _slim_envelope(inner: dict[str, object], **outer_extras: object) -> dict[str, object]:
    return {
        "result_kind": "decision",
        "payload_json": json.dumps(inner, ensure_ascii=False, separators=(",", ":")),
        **outer_extras,
    }


def _base_slim_inner(messages: list[object], **extra: object) -> dict[str, object]:
    return {
        "my_state": "心里觉得有点好笑",
        "my_stance": "顺手回一句",
        "messages": messages,
        "world_claims": [],
        **extra,
    }


def _world_event(
    *,
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    at: datetime,
    actor: str = "system:test",
    causation_id: str = "cause:wave3",
) -> WorldEvent:
    idem = (
        domain_idempotency_key(
            event_type=event_type,
            world_id=WORLD_ID,
            payload=payload,
        )
        or f"idem:{event_id}"
    )
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=WORLD_ID,
        event_type=event_type,
        logical_time=at,
        created_at=at,
        actor=actor,
        source="test:wave3-modality",
        trace_id="trace:wave3",
        causation_id=causation_id,
        correlation_id="corr:wave3",
        idempotency_key=idem,
        payload=payload,
    )


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_obs(
    *,
    observation_id: str,
    at: datetime,
    text: str,
    source_event_id: str,
    platform_message_id: str,
) -> Observation:
    return Observation(
        schema_version="world-v2.1",
        observation_id=observation_id,
        world_id=WORLD_ID,
        logical_time=at,
        created_at=at,
        trace_id=f"trace:{observation_id}",
        causation_id=source_event_id,
        correlation_id="corr:wave3",
        source="platform:qq",
        source_event_id=source_event_id,
        actor=USER_REF,
        channel="qq",
        payload_ref=f"payload:{observation_id}",
        payload_hash=_text_hash(text),
        text=text,
        received_at=at,
        reply_context={"reply_target": RECIPIENT_REF, "platform_message_id": platform_message_id},
    )


def _obs_event(event_id: str, obs: Observation) -> WorldEvent:
    payload = obs.model_dump(mode="json")
    idem = domain_idempotency_key(
        event_type="ObservationRecorded",
        world_id=WORLD_ID,
        payload=payload,
    )
    assert idem is not None
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=WORLD_ID,
        event_type="ObservationRecorded",
        logical_time=obs.logical_time,
        created_at=obs.created_at,
        actor=obs.actor,
        source=obs.source,
        trace_id=obs.trace_id,
        causation_id=obs.causation_id,
        correlation_id=obs.correlation_id,
        idempotency_key=idem,
        payload=payload,
    )


def _open_ledger(db_path: Path, *, started_at: datetime) -> SQLiteWorldLedger:
    issuer = AcceptedLedgerBatchIssuer()
    ledger = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=issuer,
    )
    account = BudgetAccount(
        account_id="account:reply",
        category="chat",
        window_id="window:wave3",
        limit=10_000,
        reserved=0,
        spent=0,
    )
    boot = (
        _world_event(
            event_id="event:boot:world-started",
            event_type="WorldStarted",
            payload={},
            at=started_at,
        ),
        _world_event(
            event_id="event:boot:budget",
            event_type="BudgetAccountConfigured",
            payload={"account": account.model_dump(mode="json")},
            at=started_at,
        ),
    )
    ledger.commit(
        boot,
        expected_world_revision=0,
        expected_deliberation_revision=0,
        commit_id="commit:boot",
    )
    return ledger


def _commit_events(
    ledger: SQLiteWorldLedger, events: tuple[WorldEvent, ...], *, commit_id: str
) -> None:
    proj = ledger.project()
    ledger.commit(
        events,
        expected_world_revision=proj.world_revision,
        expected_deliberation_revision=proj.deliberation_revision,
        commit_id=commit_id,
    )


# =============================================================================
# 3B-1: Cross-Modal Metadata Contradictions & Hidden Syntax
# =============================================================================


def test_3b1_capability_metadata_and_prompt_reconcile_later_modalities_without_contradiction() -> None:
    napcat_meta = QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value()
    assert napcat_meta["modalities"] == ("text", "reaction", "sticker", "typing")
    assert napcat_meta["later_modalities"] == ("text", "voice", "sticker")
    assert napcat_meta["qq_text_directives"] == {
        "voice": "now_or_later",
        "poke": "now_only",
        "recall": "now_only",
    }
    assert QQ_NAPCAT_EXPRESSION_CAPABILITIES.action_kinds == frozenset(
        {"reply", "followup", "proactive_message", "reaction", "sticker", "typing"}
    )

    text_only_meta = TEXT_ONLY_EXPRESSION_CAPABILITIES.prompt_value()
    assert text_only_meta["later_modalities"] == ("text",)
    assert "qq_text_directives" not in text_only_meta

    # Voice & sticker beats are valid with timing_choice="later" on NapCat
    later_draft = ExpressionDraft(
        timing_choice="later",
        delay_seconds=30,
        expires_after_seconds=90,
        beats=(
            ExpressionBeatDraftChoice(modality="text", text="[CQ:voice]（轻声）等会儿跟你说"),
            ExpressionBeatDraftChoice(modality="sticker", sticker_id="qq-face:179"),
        ),
        stance="晚点发",
        brief_rationale="手头忙完发语音和表情包",
    )
    validate_expression_draft_capabilities(
        draft=later_draft,
        capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        provider_message_id="445501",
    )

    # Poke remains now-only
    later_poke = ExpressionDraft(
        timing_choice="later",
        delay_seconds=30,
        expires_after_seconds=90,
        beats=(ExpressionBeatDraftChoice(modality="text", text="[CQ:poke]"),),
        stance="晚点戳",
        brief_rationale="不能延时戳",
    )
    with pytest.raises(ValueError, match="timing_choice='now'"):
        validate_expression_draft_capabilities(
            draft=later_poke,
            capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
            provider_message_id="445501",
        )

    # System prompt has zero contradiction & strictly obeys budget limits
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="我是沈知栀。",
        recall_available=False,
        media_request_available=True,
    )
    assert "later 仅支持文字" not in prompt
    assert "later 支持文字、语音和表情包" in prompt
    assert "afterthought" in prompt
    assert len(_CONVERSATION_AUTHORITY) <= 1_550
    assert len(_CONVERSATION_FIELDS) <= 2_550
    assert len(_CONVERSATION_AUTHORITY) + len(_CONVERSATION_FIELDS) <= 4_050


def test_3b1_slim_beat_hoist_recovers_colocated_poke_and_recall_message_id() -> None:
    compiled = compile_slim_consider_payload(
        {
            "my_state": "手滑打错了想赶紧撤回",
            "messages": [
                {"poke": True, "wants": "轻轻戳他一下"},
                {"recall_message_id": 998877, "my_stance": "赶紧撤掉刚才那句"},
                {"recall_message_id": "qq-message:998878", "come_back": {"thought": "隔半分钟补一句", "after_seconds": 30}},
            ],
            "world_claims": [],
        },
        allow_nontext=True,
    )
    assert compiled is not None
    expr = compiled["expression_draft"]
    assert expr["beats"] == [
        {"modality": "text", "text": "[CQ:poke]"},
        {"modality": "text", "text": "[CQ:recall,id=998877]"},
        {"modality": "text", "text": "[CQ:recall,id=998878]"},
    ]
    assert expr["impulse_summary"] == "轻轻戳他一下"
    assert expr["stance"] == "赶紧撤掉刚才那句"
    assert expr["revisit"]["thought"] == "隔半分钟补一句"
    assert expr["revisit"]["wait_seconds"] == 30


def test_3b1_voice_syntax_stays_visible_under_voice_inconvenient_and_collect_sticker_inlines_real_ref() -> None:
    ref_img = "qq-attachment:image:sha256:" + "8" * 64
    caps = {
        "modalities": ["text", "reaction", "sticker", "typing"],
        "reaction_options": [{"option_id": "haha", "label": "haha"}],
        "sticker_options": [
            {"option_id": "meme:cat_smug", "label": BUILTIN_MEME_ENTRIES[4].label},
            {"option_id": "qq-face:179", "label": "doge"},
        ],
    }

    # Late-night 23:50+08:00 triggers voice_inconvenient=True + voice_friction_note
    pkt_late = {
        "expression_capabilities": caps,
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-23T23:50:00+08:00"},
            "materials": {
                "lived_moment": "当下环境：在宿舍床上躺着准备睡了。",
                "recent_dialogue": [
                    {
                        "speaker": "counterpart",
                        "text": "快看这张猫图",
                        "attachment_refs": [ref_img],
                        "occurred_at": "2026-11-23T23:49:00+08:00",
                        "reply_message_id": "660001",
                    }
                ],
                "perception": [
                    {
                        "analysis_kind": "vision",
                        "accepted_at": "2026-11-23T23:49:05+08:00",
                        "text": "一只橘猫眯眼发呆",
                    }
                ],
            },
        },
        "current_trigger_message": {
            "text": "快看这张猫图",
            "reaction_target_message_id": "660001",
            "attachment_refs": [ref_img],
        },
    }
    bounded = bounded_inbound_context(pkt_late)
    pal = bounded["current_trigger_message"]["qq_expressive_palette"]
    # Voice syntax stays visible alongside the objective late-night scene fact
    assert '{"voice":"（平实语气）口语台词"}' in pal
    assert "深夜" in pal
    # Exact qq-attachment:image:* ref is inlined — never literal "<图ref>"
    assert f'"attachment_ref":"{ref_img}"' in pal
    assert "<图ref>" not in pal


# =============================================================================
# 3B-2: Optional `afterthought` Micro-Followup End-to-End Wiring
# =============================================================================


def test_3b2_afterthought_slim_compile_hoist_and_validation_boundaries() -> None:
    # 1. Valid afterthought inside payload_json
    expanded = expand_atomic_slim_payload(
        _slim_envelope(
            _base_slim_inner(
                ["行啊，明天下午有空"],
                afterthought={"message": "对了记得别又迟到十分钟", "after_seconds": 18},
            )
        ),
        recall_allowed=False,
        allow_nontext=True,
    )
    beats = expanded["expression_draft"]["beats"]
    assert beats == [
        {"modality": "text", "text": "行啊，明天下午有空"},
        {
            "modality": "text",
            "text": "对了记得别又迟到十分钟",
            "afterthought_delay_seconds": 18,
        },
    ]

    # 2. Outer envelope hoist of afterthought works cleanly
    hoisted = expand_atomic_slim_payload(
        _slim_envelope(
            _base_slim_inner(["收到啦"]),
            afterthought={"message": "顺手帮我带瓶水", "after_seconds": 45},
        ),
        recall_allowed=False,
        allow_nontext=True,
    )
    assert hoisted["expression_draft"]["beats"][-1] == {
        "modality": "text",
        "text": "顺手帮我带瓶水",
        "afterthought_delay_seconds": 45,
    }

    # 3. Omitted / null afterthought leaves beats untouched (no extra keys)
    plain = expand_atomic_slim_payload(
        _slim_envelope(_base_slim_inner(["行"], afterthought=None)),
        recall_allowed=False,
        allow_nontext=True,
    )
    assert plain["expression_draft"]["beats"] == [{"modality": "text", "text": "行"}]

    # 4. Out-of-band after_seconds (<10 or >45 or bool) rejected cleanly
    for bad_seconds in (9, 46, 0, -5, True, "15"):
        with pytest.raises(ValueError, match="afterthought"):
            expand_atomic_slim_payload(
                _slim_envelope(
                    _base_slim_inner(
                        ["行"],
                        afterthought={"message": "补一句", "after_seconds": bad_seconds},
                    )
                ),
                recall_allowed=False,
                allow_nontext=True,
            )

    # 5. Incompatible with silent or later
    with pytest.raises(ValueError, match="afterthought"):
        expand_atomic_slim_payload(
            _slim_envelope(
                _base_slim_inner(
                    [],
                    afterthought={"message": "补一句", "after_seconds": 15},
                )
            ),
            recall_allowed=False,
            allow_nontext=True,
        )
    with pytest.raises(ValueError, match="afterthought"):
        expand_atomic_slim_payload(
            _slim_envelope(
                _base_slim_inner(
                    ["晚点说"],
                    later=60,
                    afterthought={"message": "补一句", "after_seconds": 15},
                )
            ),
            recall_allowed=False,
            allow_nontext=True,
        )

    # 6. Slim4 tool contract description mentions afterthought
    contract = InboundToolContracts().contract_for(
        phase="initial",
        capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        recall_allowed=False,
        atomic_envelope_version="slim4",
    )
    assert "afterthought" in str(contract.provider_tools[0]["function"]["description"])


@pytest.mark.asyncio
async def test_3b2_afterthought_end_to_end_ledger_wake_and_interjection_cancellation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "wave3-afterthought.sqlite"
    ledger = _open_ledger(db_path, started_at=NOW)
    try:
        # 1. Record initial counterpart observation
        obs = _make_obs(
            observation_id="obs:w3:1",
            at=NOW,
            text="明天下午去不去书店？",
            source_event_id="platform:msg:w3:1",
            platform_message_id="770001",
        )
        obs_ev = _obs_event("event:obs:w3:1", obs)
        _commit_events(ledger, (obs_ev,), commit_id="commit:obs:w3:1")
        proj_after_obs = ledger.project()

        # 2. Expand slim4 payload with optional afterthought & materialize to DecisionProposal
        expanded = expand_atomic_slim_payload(
            _slim_envelope(
                _base_slim_inner(
                    ["行啊明天下午有空"],
                    afterthought={"message": "对了记得别又迟到十分钟", "after_seconds": 20},
                )
            ),
            recall_allowed=False,
            allow_nontext=True,
        )
        model_input = ModelInput(
            capsule_id="c" * 64,
            attempt_id="attempt:w3:1",
            call_id="call:w3:1",
            route=ModelRoute(tier="flash", reason_code="ordinary", router_version="router.1"),
            trigger_ref=obs_ev.event_id,
            evaluated_world_revision=proj_after_obs.world_revision,
            evaluated_deliberation_revision=proj_after_obs.deliberation_revision,
            evaluated_ledger_sequence=proj_after_obs.ledger_sequence,
            trigger_evidence=(
                ProposalEvidenceRef(
                    ref_id=obs.observation_id,
                    evidence_kind="observed_message",
                    source_world_revision=proj_after_obs.world_revision,
                    immutable_hash=f"sha256:{obs_ev.payload_hash}",
                ),
            ),
            trigger_message=TriggerMessage(
                event_ref=obs_ev.event_id,
                event_payload_hash=f"sha256:{obs_ev.payload_hash}",
                observation_ref=obs.observation_id,
                source_world_revision=proj_after_obs.world_revision,
                actor=USER_REF,
                channel="qq",
                reply_target=RECIPIENT_REF,
                platform_message_id="770001",
                text=obs.text or "",
            ),
            model_content_json=json.dumps(
                {
                    "logical_time": NOW.isoformat(),
                    "world_id": WORLD_ID,
                    "actor_ref": CHARACTER_REF,
                    "slices": {},
                },
                ensure_ascii=False,
            ),
        )
        caps = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(
            update={"private_turn_state_mode": "required"}
        )
        proposal = materialize_expression_draft(
            value=expanded["expression_draft"],
            request=model_input,
            capabilities=caps,
        )

        # Verify compiled ledger plan carries Beat 1 (reply) + Beat 2 (followup + MICRO_FOLLOWUP_CANCEL_POLICY)
        assert len(proposal.action_intents) == 2
        intent1, intent2 = proposal.action_intents
        assert intent1.kind == "reply"
        assert intent1.due_window is None
        assert intent2.kind == "followup"
        assert intent2.dependencies == (intent1.intent_id,)
        expected_not_before = NOW + timedelta(seconds=20)
        expected_expires_at = expected_not_before + timedelta(seconds=120)
        assert intent2.due_window == (expected_not_before, expected_expires_at)

        plan_payload = json.loads(proposal.proposed_changes[0].payload.canonical_json)
        beat1_draft, beat2_draft = plan_payload["beat_drafts"]
        assert beat1_draft["cancel_policy"] == "cancel-before-dispatch"
        assert beat2_draft["cancel_policy"] == MICRO_FOLLOWUP_CANCEL_POLICY
        assert beat2_draft["dependency_beat_ids"] == [beat1_draft["beat_id"]]
        assert beat2_draft["delay_window"] == {
            "not_before": expected_not_before.isoformat(),
            "expires_at": expected_expires_at.isoformat(),
        }

        # 3. Record ProposalAudit + accept ExpressionPlan atomically into real SQLite ledger
        model_call_id = "model-call:w3:1"
        response_hash = "b" * 64
        attempt_audit = ModelResultAudit(
            model_call_id=model_call_id,
            model_result_ref="model-result:"
            + _digest({"model_call_id": model_call_id, "response_hash": response_hash}),
            attempt_id="attempt:w3:1",
            route=ModelRoute(tier="flash", reason_code="ordinary", router_version="router.1"),
            model_id="fixture:w3",
            model_version="fixture:w3.1",
            request_hash="a" * 64,
            response_hash=response_hash,
            status="proposal_validated",
            input_tokens=10,
            output_tokens=20,
        )
        capsule_id = "c" * 64
        deliberation = DeliberationResult(
            result_id="deliberation:"
            + _digest(
                {
                    "capsule_id": capsule_id,
                    "proposal_hash": proposal.proposal_hash,
                    "attempt_audits": [attempt_audit.model_dump(mode="json")],
                }
            ),
            capsule_id=capsule_id,
            proposal=proposal,
            audit=attempt_audit,
            attempt_audits=(attempt_audit,),
        )
        recorded = ProposalAuditRecorder(ledger=ledger).record(
            deliberation,
            ProposalAuditContext(
                world_id=WORLD_ID,
                trigger_ref=obs_ev.event_id,
                logical_time=NOW,
                created_at=NOW,
                actor=CHARACTER_REF,
                source="test:wave3",
                trace_id="trace:wave3",
                causation_id=obs_ev.event_id,
                correlation_id="corr:wave3",
                evaluated_world_revision=proj_after_obs.world_revision,
                expected_commit_world_revision=proj_after_obs.world_revision,
                expected_deliberation_revision=proj_after_obs.deliberation_revision,
                expected_ledger_sequence=proj_after_obs.ledger_sequence,
            ),
        )
        proj_audit = ledger.project()
        audit_proj = next(
            item for item in proj_audit.proposal_audits if item.proposal_id == proposal.proposal_id
        )
        account = next(
            item for item in proj_audit.budget_accounts if item.account_id == "account:reply"
        )
        material = derive_expression_plan_material(
            audit=audit_proj,
            cursor=recorded.cursor,
            world_id=WORLD_ID,
            policy=ExpressionPlanBudgetPolicy(
                account_id="account:reply",
                amount_limit_per_action=1,
                actor=CHARACTER_REF,
                allowed_targets=(RECIPIENT_REF,),
                recovery_policy="effect_once",
            ),
            account=account,
            logical_time=NOW,
            created_at=NOW,
            trace_id="trace:wave3",
            correlation_id="corr:wave3",
            source_observation=obs,
        )
        batch = ExpressionPlanAtomicRecorder(
            batch_issuer=ledger._accepted_batch_issuer  # noqa: SLF001
        ).prepare_batch(
            acceptance_id="acceptance:w3:1",
            material=material,
            actor=CHARACTER_REF,
            source="test:wave3",
        )
        ledger.commit_accepted(batch, expected_cursor=material.cursor)

        a1_id = material.beats[0].action.action_id
        b1_id = material.beats[0].beat.beat_id
        a2_id = material.beats[1].action.action_id
        b2_id = material.beats[1].beat.beat_id
        plan_id = material.plan_id

        # Deliver Beat 1 immediately
        lease = ClaimLease(
            owner_id="worker:qq",
            attempt_id=f"attempt:{a1_id}:1",
            acquired_at=NOW,
            expires_at=NOW + timedelta(minutes=2),
        )
        receipt = ExecutionReceipt(
            receipt_id=f"receipt:{a1_id}",
            result_id=f"result:{a1_id}",
            action_id=a1_id,
            provider="qq",
            provider_ref="platform:msg:out:1",
            source_event_id="provider:event:out:1",
            receipt_kind="terminal",
            observed_state="delivered",
            is_terminal=True,
            cost_actual=1,
            received_at=NOW,
            raw_payload_hash="a" * 64,
        )
        receipt_ev = _world_event(
            event_id=f"event:receipt:{a1_id}",
            event_type="ExecutionReceiptRecorded",
            payload={"receipt": receipt.model_dump(mode="json")},
            at=NOW,
        )
        _commit_events(
            ledger,
            (
                _world_event(
                    event_id=f"event:sched:{a1_id}",
                    event_type="ActionScheduled",
                    payload={"action_id": a1_id},
                    at=NOW,
                ),
                _world_event(
                    event_id=f"event:claim:{a1_id}",
                    event_type="ActionClaimed",
                    payload={"action_id": a1_id, "claim_lease": lease.model_dump(mode="json")},
                    at=NOW,
                ),
                _world_event(
                    event_id=f"event:disp:{a1_id}",
                    event_type="ActionDispatchStarted",
                    payload={
                        "action_id": a1_id,
                        "owner_id": lease.owner_id,
                        "attempt_id": lease.attempt_id,
                        "started_at": NOW.isoformat(),
                    },
                    at=NOW,
                ),
                _world_event(
                    event_id=f"event:deliv:{a1_id}",
                    event_type="ActionDelivered",
                    payload={"action_id": a1_id},
                    at=NOW,
                ),
                receipt_ev,
                _world_event(
                    event_id=f"event:settle:{b1_id}",
                    event_type="ExpressionBeatSettled",
                    payload={
                        "acceptance_id": "acceptance:w3:1",
                        "proposal_id": proposal.proposal_id,
                        "plan_id": plan_id,
                        "beat_id": b1_id,
                        "action_id": a1_id,
                        "receipt_id": receipt.receipt_id,
                        "receipt_event_ref": receipt_ev.event_id,
                        "receipt_event_payload_hash": receipt_ev.payload_hash,
                        "terminal_action_state": "delivered",
                    },
                    at=NOW,
                ),
            ),
            commit_id=f"commit:deliver:{a1_id}",
        )

        # 4. Verify wake due collection across post_send_micro_followup, declared_due, and WorldV2PlatformHost
        proj_pending = ledger.project()
        act2 = next(item for item in proj_pending.actions if item.action_id == a2_id)
        beat2 = next(item for item in proj_pending.expression_beats if item.beat_id == b2_id)
        assert beat_requires_deterministic_interjection_cancel(beat2, act2) is True

        micro_dues = collect_micro_followup_wake_dues(proj_pending)
        assert len(micro_dues) == 1
        assert micro_dues[0].due_at == expected_not_before

        empty_computed = {
            "social.initiative.cadence": None,
            "private_impression.interval": None,
            "memory.candidate_consolidation": None,
            "world_stimulus.technical_retry": None,
            "life.ecology": None,
        }
        clock_dues = collect_clock_wake_dues(proj_pending, computed=empty_computed)
        selected_wake = select_clock_wake(
            after=NOW,
            through=NOW + timedelta(seconds=30),
            dues=clock_dues,
        )
        assert selected_wake is not None
        assert selected_wake.due_at == expected_not_before
        assert selected_wake.kind == "action.authorized_due"

        # Verify WorldV2PlatformHost clean adapter delegates micro_followup_wake_dues & micro_followup_next_due
        from companion_daemon.world_v2.production_turn_application import WorldV2TurnApplication

        app_stub = SimpleNamespace(_ledger=ledger)
        app_stub.action_due_projection = WorldV2TurnApplication.action_due_projection.__get__(
            app_stub, WorldV2TurnApplication
        )
        app_stub.micro_followup_wake_dues = WorldV2TurnApplication.micro_followup_wake_dues.__get__(
            app_stub, WorldV2TurnApplication
        )
        app_stub.micro_followup_next_due = WorldV2TurnApplication.micro_followup_next_due.__get__(
            app_stub, WorldV2TurnApplication
        )

        host = WorldV2PlatformHost(application=app_stub)  # type: ignore[arg-type]
        assert await host.micro_followup_next_due() == expected_not_before
        assert len(await host.micro_followup_wake_dues()) == 1

        # 5. Counterpart interjects at t0 + 8s -> PostSendCancellationToken immediately suppresses wake dues!
        interject_at = NOW + timedelta(seconds=8)
        _commit_events(
            ledger,
            (
                _world_event(
                    event_id="event:clock:interject",
                    event_type="ClockAdvanced",
                    payload={
                        "logical_time_from": NOW.isoformat(),
                        "logical_time_to": interject_at.isoformat(),
                    },
                    at=interject_at,
                ),
            ),
            commit_id="commit:clock:interject",
        )
        proj_pre_interject = ledger.project()
        token = derive_cancellation_token_for_action(proj_pre_interject, act2)
        assert token is not None

        interject_obs = _make_obs(
            observation_id="obs:w3:2",
            at=interject_at,
            text="我这次保证准时到！",
            source_event_id="platform:msg:w3:2",
            platform_message_id="770002",
        )
        interject_ev = _obs_event("event:obs:w3:2", interject_obs)
        reconsider_events = expression_reconsideration_events_for_observation(
            projection=proj_pre_interject,
            observation=interject_obs,
            source_event=interject_ev,
        )
        assert len(reconsider_events) == 1
        _commit_events(
            ledger,
            (interject_ev, *reconsider_events),
            commit_id="commit:obs-interject:w3:2",
        )

        proj_interjected = ledger.project()
        assert expression_beat_is_gated(projection=proj_interjected, plan_id=plan_id, beat_id=b2_id) is True
        verdict = evaluate_micro_followup_cancellation(
            projection=proj_interjected,
            token=token,
            at_logical_time=interject_at,
            not_before=expected_not_before,
            expires_at=expected_expires_at,
            followup_action_id=a2_id,
            followup_plan_id=plan_id,
            followup_beat_id=b2_id,
        )
        assert verdict.status == "cancelled"
        assert verdict.reason == "counterpart_interjected"

        # Wake dues are immediately suppressed even BEFORE ExpressionReconsiderationRuntime drains!
        assert collect_micro_followup_wake_dues(proj_interjected) == ()
        assert await host.micro_followup_next_due() is None
        post_interject_dues = collect_clock_wake_dues(proj_interjected, computed=empty_computed)
        assert select_clock_wake(
            after=interject_at,
            through=NOW + timedelta(seconds=60),
            dues=post_interject_dues,
        ) is None

        # 6. ExpressionReconsiderationRuntime deterministically cancels Beat 2 with zero LLM call
        reconsider_rt = ExpressionReconsiderationRuntime(
            ledger=ledger,
            owner_id="worker:wave3:reconsideration",
            reviewer=None,
        )
        run_res = await reconsider_rt.drain_one()
        assert run_res.status == "cancelled"
        assert run_res.disposition == "cancel"
        settled = ledger.project()
        assert next(a for a in settled.actions if a.action_id == a2_id).state == "cancelled"
        settled_hash = settled.semantic_hash
    finally:
        ledger.close()

    # Cold SQLite replay produces exact same semantic_hash
    cold = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        assert cold.project().semantic_hash == settled_hash
    finally:
        cold.close()


# =============================================================================
# 3C: Sticker Vault Anti-Matthew-Effect Rotation & Vivid Chinese Meme Captions
# =============================================================================


def test_3c_sticker_palette_eliminates_matthew_effect_and_enforces_anti_recency_cooldown() -> None:
    assert len(BUILTIN_MEME_ENTRIES) == 24
    # Simulate historical Matthew effect: meme:cat_eyeroll heavily overused
    skewed_pool = [
        replace(entry, use_count=50, last_used_at="2026-11-23T10:00:00Z")
        if entry.option_id == "meme:cat_eyeroll"
        else entry
        for entry in BUILTIN_MEME_ENTRIES
    ]

    # 1. Explicit anti-recency cooldown completely demotes recently used sticker
    for i in range(20):
        pal = select_bounded_sticker_palette(
            skewed_pool,
            rotation_seed=f"2026-11-23|cool-{i}",
            recent_used_ids=("meme:cat_eyeroll",),
            max_total=8,
        )
        assert len(pal) == 8
        assert all(item.option_id != "meme:cat_eyeroll" for item in pal)

    # 2. Without explicit recent_used_ids, heavy overuse is damped & slot #1 rotates cleanly
    slot0_ids: list[str] = []
    seen_ids: set[str] = set()
    eyeroll_appearances = 0
    for i in range(30):
        pal = select_bounded_sticker_palette(
            skewed_pool,
            rotation_seed=f"2026-11-23|turn-{i}",
            max_total=8,
        )
        assert len(pal) == 8
        slot0_ids.append(pal[0].option_id)
        seen_ids.update(item.option_id for item in pal)
        if any(item.option_id == "meme:cat_eyeroll" for item in pal):
            eyeroll_appearances += 1

    # All 24 Chinese internet memes surface across turns; no single meme locks slot #1
    assert len(seen_ids) == 24
    assert len(set(slot0_ids)) >= 8
    assert slot0_ids.count("meme:cat_eyeroll") < 10
    assert eyeroll_appearances < 20

    # 3. Anti-recency prefers older-used favorites over the most recently used high-count sticker
    multi_used_pool = [
        replace(entry, use_count=30, last_used_at="2026-11-23T12:00:00Z")
        if entry.option_id == "meme:cat_eyeroll"
        else replace(entry, use_count=2, last_used_at="2026-11-20T09:00:00Z")
        if entry.option_id == "meme:anya_heh"
        else replace(entry, use_count=1, last_used_at="2026-11-21T09:00:00Z")
        if entry.option_id == "meme:cat_smallscene"
        else entry
        for entry in BUILTIN_MEME_ENTRIES
    ]
    pal_multi = select_bounded_sticker_palette(
        multi_used_pool,
        rotation_seed="2026-11-23|anti-recency",
        max_total=8,
        max_frequent=2,
    )
    pal_multi_ids = {item.option_id for item in pal_multi}
    assert "meme:anya_heh" in pal_multi_ids
    assert "meme:cat_smallscene" in pal_multi_ids

    # 4. 100% deterministic for fixed rotation_seed + recent_used_ids (Pass 1 == Pass 2)
    p_a = select_bounded_sticker_palette(
        skewed_pool,
        rotation_seed="2026-11-23|fixed-seed",
        recent_used_ids=("meme:cat_peek",),
        max_total=8,
    )
    p_b = select_bounded_sticker_palette(
        skewed_pool,
        rotation_seed="2026-11-23|fixed-seed",
        recent_used_ids=("meme:cat_peek",),
        max_total=8,
    )
    assert p_a == p_b


def test_3c_vivid_chinese_meme_captions_preserved_and_volatile_palette_compact() -> None:
    by_id = {entry.option_id: format_sticker_palette_entry(entry) for entry in BUILTIN_MEME_ENTRIES}

    # Every single builtin entry is vivid, bounded <= 28 chars inside parens, and preserves key visual/caption cues
    for entry in BUILTIN_MEME_ENTRIES:
        formatted = by_id[entry.option_id]
        assert formatted.startswith(f"{entry.option_id}(") and formatted.endswith(")")
        desc = formatted[len(entry.option_id) + 1 : -1]
        assert 6 <= len(desc) <= 28, f"unexpected desc len for {entry.option_id}: {formatted}"
        assert "：" in desc

    assert "橘白猫" in by_id["meme:cat_eyeroll"] and "……" in by_id["meme:cat_eyeroll"]
    assert "捂住嘴巴不让自己哭出声" in by_id["meme:cat_wronged"]
    assert "给你一个笑容自己体会" in by_id["meme:anya_heh"]
    assert "弱小 可怜 又无助 但能吃" in by_id["meme:cat_weak"]
    assert "炒锅" in by_id["meme:cat_smallscene"]
    assert "吉伊卡哇" in by_id["meme:chiikawa_cry"] and "西兰花" in by_id["meme:chiikawa_cry"]
    assert "假装认真听 假装听懂了" in by_id["meme:pingu_pretend"]
    assert "柯尔鸭" in by_id["meme:stare_watch"]

    # Bounded volatile palette stays compact (~10-12 entries, NOT 21) and cools down recently sent memes
    all_stickers = [
        *[
            {
                "option_id": e.option_id,
                "label": e.label,
                "use_count": 40 if e.option_id == "meme:cat_eyeroll" else 0,
                "last_used_at": "2026-11-23T13:55:00Z" if e.option_id == "meme:cat_eyeroll" else "",
            }
            for e in BUILTIN_MEME_ENTRIES
        ],
        {"option_id": "qq-face:1", "label": "grimace"},
        {"option_id": "qq-face:5", "label": "pout"},
        {"option_id": "qq-face:6", "label": "bashful"},
        {"option_id": "qq-face:13", "label": "snicker"},
        {"option_id": "qq-face:14", "label": "smile"},
        {"option_id": "qq-face:21", "label": "cute"},
        {"option_id": "qq-face:66", "label": "heart"},
        {"option_id": "qq-face:76", "label": "thumbs_up"},
        {"option_id": "qq-face:179", "label": "doge"},
    ]
    pkt = {
        "expression_capabilities": {
            "modalities": ["text", "reaction", "sticker", "typing"],
            "reaction_options": [{"option_id": "haha", "label": "haha"}],
            "sticker_options": all_stickers,
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-23T14:05:00+08:00"},
            "materials": {
                "lived_moment": "当下环境：在宿舍书桌前摸鱼。",
                "relevant_facts": [
                    {
                        "subject_ref": "user:geoff",
                        "occurred_at": "2026-11-20T10:00:00+08:00",
                        "source_excerpt": "在成都读书",
                    }
                ],
                "recent_dialogue": [
                    {
                        "speaker": "companion",
                        "text": '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}',
                        "occurred_at": "2026-11-23T14:02:00+08:00",
                    },
                    {
                        "speaker": "counterpart",
                        "text": "哈哈哈哈干嘛无语",
                        "occurred_at": "2026-11-23T14:04:00+08:00",
                        "reply_message_id": "880001",
                    },
                ],
            },
        },
        "current_trigger_message": {
            "text": "哈哈哈哈干嘛无语",
            "reaction_target_message_id": "880001",
        },
    }
    compacted = compact_slim4_inbound_wire(bounded_inbound_context(pkt))
    assert audit_slim4_context_health(compacted).violations == ()
    pal = compacted["current_trigger_message"]["qq_expressive_palette"]
    # Extract the sticker segment (between 表情包{"sticker_id":"ID"}： and next ；)
    marker = '表情包{"sticker_id":"ID"}：'
    assert marker in pal
    sticker_segment = pal.split(marker, 1)[1].split("；", 1)[0]
    entries_shown = [item.strip() for item in sticker_segment.split(" / ") if item.strip()]
    assert 10 <= len(entries_shown) <= 12
    # Recently sent meme:cat_eyeroll is cooled out of the volatile palette
    assert not any(item.startswith("meme:cat_eyeroll(") for item in entries_shown)
    # Vivid captions / visual cues are present inside the volatile palette
    assert any("：" in item for item in entries_shown if item.startswith("meme:"))


# =============================================================================
# Wave 3.1 Regression Tests (Bug #2: 129-char QQ event_ref rotation &
#                            Bug #3: epoch2 harvested pinning / cat_eyeroll starvation)
# =============================================================================


def test_wave31_qq_expressive_palette_rotates_across_realistic_129_char_qq_event_refs() -> None:
    """Bug #2 regression: real QQ coalesced event_refs are 129 chars with an identical
    64-char prefix; full-string hashing must rotate qq_expressive_palette per turn while
    staying 100% deterministic for identical event_refs (KV cache invariant).
    """
    prefix = "event:trigger:observation:platform:qq:qq:2759284998:qq-coalesced:"
    assert len(prefix) == 65  # first 64 chars are completely identical across all turns!

    all_stickers = [
        *[
            {"option_id": e.option_id, "label": e.label, "use_count": 0, "last_used_at": ""}
            for e in BUILTIN_MEME_ENTRIES
        ],
        {"option_id": "qq-face:1", "label": "grimace"},
        {"option_id": "qq-face:5", "label": "pout"},
        {"option_id": "qq-face:6", "label": "bashful"},
        {"option_id": "qq-face:13", "label": "snicker"},
        {"option_id": "qq-face:14", "label": "smile"},
        {"option_id": "qq-face:21", "label": "cute"},
        {"option_id": "qq-face:66", "label": "heart"},
        {"option_id": "qq-face:76", "label": "thumbs_up"},
        {"option_id": "qq-face:179", "label": "doge"},
    ]

    def _build_pkt(event_ref: str) -> dict[str, object]:
        return {
            "expression_capabilities": {
                "modalities": ["text", "reaction", "sticker", "typing"],
                "reaction_options": [{"option_id": "haha", "label": "haha"}],
                "sticker_options": all_stickers,
            },
            "inner_life_snapshot": {
                "cursor": {"logical_time": "2026-11-23T14:05:00+08:00"},
                "materials": {
                    "lived_moment": "当下环境：在宿舍书桌前摸鱼。",
                    "recent_dialogue": [
                        {
                            "speaker": "counterpart",
                            "text": "哈哈哈哈",
                            "occurred_at": "2026-11-23T14:04:00+08:00",
                            "reply_message_id": "880001",
                        }
                    ],
                },
            },
            "current_trigger_message": {
                "event_ref": event_ref,
                "text": "哈哈哈哈",
                "reaction_target_message_id": "880001",
            },
        }

    refs = [prefix + hashlib.sha256(f"qq-turn-{i}".encode("utf-8")).hexdigest() for i in range(12)]
    assert all(len(r) == 129 for r in refs)
    assert len({r[:64] for r in refs}) == 1  # identical 64-char prefix!

    palettes = [
        bounded_inbound_context(_build_pkt(ref))["current_trigger_message"]["qq_expressive_palette"]
        for ref in refs
    ]
    # Must genuinely rotate per turn (NOT 1 frozen constant palette!)
    assert len(set(palettes)) >= 8
    # Determinism check: identical 129-char event_ref produces identical palette (Pass 1 == Pass 2)
    repeat_pal = bounded_inbound_context(_build_pkt(refs[0]))["current_trigger_message"]["qq_expressive_palette"]
    assert repeat_pal == palettes[0]


def test_wave31_epoch2_shaped_sticker_catalog_rotates_harvested_and_never_starves_cat_eyeroll() -> None:
    """Bug #3 regression: mimics real epoch2 catalog (7 harvested_inbound entries with
    verbose VL captions + 24 builtins with meme:cat_eyeroll at use_count=4 and newest
    last_used_at) across 30 distinct seeds. Verifies:
    - non-builtins capped at <= 2 per turn, rotate across seeds, NOT pinned to slots #1-#3,
    - meme:cat_eyeroll appears fairly (>= 3/30 and < 25/30, never starved 0/30 or pinned to slot #1),
    - all familiar builtins rotate fairly (zero 0/30 starvation),
    - long harvested VL labels extract captions or truncate cleanly without trailing commas.
    """
    usage_map = {
        "meme:cat_question": (1, "2026-11-22T14:54:58.175019+00:00"),
        "meme:cat_peek": (1, "2026-11-22T14:58:23.589172+00:00"),
        "meme:cat_bonk": (1, "2026-11-22T17:32:09.194628+00:00"),
        "meme:cat_eyeroll": (4, "2026-11-22T23:02:03.180242+00:00"),
    }
    builtins = [
        replace(entry, use_count=usage_map[entry.option_id][0], last_used_at=usage_map[entry.option_id][1])
        if entry.option_id in usage_map
        else entry
        for entry in BUILTIN_MEME_ENTRIES
    ]
    harvested = [
        StickerVaultEntry(
            option_id="meme:user_c798505e27",
            label="收存表情包[二次元动漫GIF动图：白发红瞳小萝莉角色微笑举起写着“UwU”的牌子，卖萌打招呼]",
            filename="user_c798505e27.gif",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_fcb20836f8",
            label="收存表情包[【表层画面/配文】两个黄色圆脸表情包亲密依偎，下方配字“啵～”。]",
            filename="user_fcb20836f8.png",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_e3f5821e89",
            label="收存表情包[【表层画面/配文】 一只简笔画风格的棕猫冲刺状，下方配字“来啰”。]",
            filename="user_e3f5821e89.png",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_612bb1b272",
            label="收存表情包[这是GIF动图的4帧关键画面，呈现一个圆脸小人（类似饼干或土豆头）的连贯动作： 1. 左上：正面站立]",
            filename="user_612bb1b272.gif",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_781034a56c",
            label="收存表情包[静态表情包：一只简笔画风格的猫头，下方配黑体字“好耶！”。画面线条粗犷]",
            filename="user_781034a56c.png",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_986150fa11",
            label="收存表情包[静态表情包：一只白猫面部特写，双眼圆睁、瞳孔深黑，眼尾各贴一滴蓝色“泪珠”；鼻部P上小丑鼻]",
            filename="user_986150fa11.png",
            source="harvested_inbound",
        ),
        StickerVaultEntry(
            option_id="meme:user_5e4a22d0e4",
            label="收存表情包[静态表情包：动漫角色特写，呈现震惊神态；下方配两行字幕：“这家伙在说什么呢”“何を言ってんだコイツ”]",
            filename="user_5e4a22d0e4.png",
            source="harvested_inbound",
        ),
    ]
    catalog = [*builtins, *harvested]
    harvested_ids = {e.option_id for e in harvested}

    seen_harvested: set[str] = set()
    harvested_slots: list[int] = []
    slot0_ids: list[str] = []
    familiar_counts = {oid: 0 for oid in usage_map}
    seen_builtins: set[str] = set()

    for i in range(30):
        pal = select_bounded_sticker_palette(
            catalog,
            rotation_seed=f"2026-11-23|epoch2-seed-{i:02d}",
            max_total=8,
        )
        assert len(pal) == 8
        ids = [e.option_id for e in pal]
        h_in_pal = [idx for idx, oid in enumerate(ids) if oid in harvested_ids]
        # Cap non-builtins at <= 2 per turn (leaving >= 6 builtins!)
        assert len(h_in_pal) <= 2
        assert sum(1 for e in pal if e.source == "builtin") >= 6
        seen_harvested.update(ids[idx] for idx in h_in_pal)
        harvested_slots.extend(h_in_pal)
        slot0_ids.append(ids[0])
        for oid in ids:
            if oid in familiar_counts:
                familiar_counts[oid] += 1
            if oid not in harvested_ids:
                seen_builtins.add(oid)

    # Non-builtins rotate across the 7 harvested entries (NOT stuck on the same 3!)
    assert len(seen_harvested) >= 5
    # Non-builtins are NOT permanently pinned to slots #1-#3 (0, 1, 2): they appear in slots 3..7 too!
    assert any(slot >= 3 for slot in harvested_slots)
    assert sum(1 for oid in slot0_ids if oid not in harvested_ids) >= 15

    # meme:cat_eyeroll (use_count=4) appears fairly — NOT starved 0/30 and NOT pinned to slot #1!
    assert 3 <= familiar_counts["meme:cat_eyeroll"] < 25
    assert slot0_ids.count("meme:cat_eyeroll") < 10
    # ALL 4 familiar builtins rotate fairly (zero 0/30 starvation!)
    for oid, count in familiar_counts.items():
        assert 3 <= count < 25, f"familiar builtin {oid} count={count} out of fair range"
    # Fresh builtins also surface broadly
    assert len(seen_builtins) >= 20

    # Clean VL label extraction & truncation (no noisy prefixes, no dangling commas/unclosed parens)
    rendered = {e.option_id: format_sticker_palette_entry(e) for e in harvested}
    assert rendered["meme:user_781034a56c"] == 'meme:user_781034a56c(收存:“好耶！”)'
    assert rendered["meme:user_5e4a22d0e4"] == 'meme:user_5e4a22d0e4(收存:“这家伙在说什么呢”)'
    assert "这是GIF动图" not in rendered["meme:user_612bb1b272"]
    assert not rendered["meme:user_986150fa11"].endswith("，)")
    for oid, text in rendered.items():
        inner = text[len(oid) + 1 : -1]
        assert inner.count("（") == inner.count("）"), f"unbalanced parens in {text}"
        assert not inner.endswith(("，", "、", "；", "：")), f"dangling punct in {text}"

