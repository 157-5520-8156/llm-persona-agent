"""Regression tests for the Inside-Out Continuous Subject architecture."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.character_interior.background_route import (
    BACKGROUND_CHARACTER_PURPOSES,
)
from companion_daemon.world_v2.character_interior.contracts import (
    LIVED_MOMENT_MATERIAL_KEY,
    chat_disclosure_ledger_scope,
    compile_chat_disclosure_ledger,
)
from companion_daemon.world_v2.character_interior.inbound_author import (
    _InboundCharacterAuthor as InboundCharacterAuthor,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.snapshot_compiler import (
    compile_inner_life_snapshot,
)
from companion_daemon.world_v2.character_interior.world_stimulus import (
    CharacterInteriorWorldStimulusRuntime,
)
from companion_daemon.world_v2.deliberation import TriggerMessage
from companion_daemon.world_v2.model_context_reading import (
    present_context_evidence,
    split_lived_moment_clauses,
)
from companion_daemon.world_v2.ordinary_text_observation import eligible_text
from companion_daemon.world_v2.private_impression_producer import (
    compile_paid_private_impression_draft,
)
from companion_daemon.world_v2.proposal_envelope import validate_proposal_envelope
from companion_daemon.world_v2.qq_ingress_policy import (
    MemoryQQIngressStore,
    QQIngressFragment,
)


def test_activity_lifecycle_choice_stays_on_primary_character_model() -> None:
    assert "activity_lifecycle_choice" not in BACKGROUND_CHARACTER_PURPOSES
    assert "life_development_choice" not in BACKGROUND_CHARACTER_PURPOSES
    assert "media_selection" not in BACKGROUND_CHARACTER_PURPOSES


def test_compile_chat_disclosure_ledger_builds_continuous_inner_stream() -> None:
    speaking_inbound_proposal = {
        "private_turn_state": {
            "inner_state_summary": "这句话只在当轮发言审计里，不应越过边界变成下轮事实权限。",
        },
        "action_intents": [{"action_id": "act:1", "kind": "send_message"}],
    }
    silent_proactive_proposal = {
        "appraisals": [
            {
                "summary": "台阶已经递过了，这会儿再追着问反而显得我沉不住气，先刷会儿题等他开口。"
            }
        ],
        "action_intents": [],
    }
    silent_inbound_long_proposal = {
        "private_turn_state": {
            "inner_state_summary": (
                "看到他发来半截话明显还在敲字，我先盯着屏幕等他把后半句憋出来，"
                + "先别急着插嘴打断他，" * 15
            ),
        },
        "action_intents": [],
    }
    projection = SimpleNamespace(
        execution_receipts=(),
        proposal_audits=(
            SimpleNamespace(
                proposal_id="proposal:expression:1",
                proposal_json=json.dumps(speaking_inbound_proposal, ensure_ascii=False),
            ),
            SimpleNamespace(
                proposal_id="proposal:proactive:2",
                proposal_json=json.dumps(silent_proactive_proposal, ensure_ascii=False),
            ),
            SimpleNamespace(
                proposal_id="proposal:expression:3",
                proposal_json=json.dumps(silent_inbound_long_proposal, ensure_ascii=False),
            ),
        ),
    )

    ledger = compile_chat_disclosure_ledger(projection)
    assert len(ledger.recent_inner_stream) == 2
    assert all("不应越过边界" not in item for item in ledger.recent_inner_stream)
    assert ledger.recent_inner_stream[0].startswith("[未开口]台阶已经递过了")
    assert ledger.recent_inner_stream[1].startswith("[未开口]看到他发来半截话")
    assert len(ledger.recent_inner_stream[1]) <= 95

    snapshot = compile_inner_life_snapshot(
        {
            "world_id": "world:stream-test",
            "actor_ref": "agent:companion",
            "world_revision": 3,
            "deliberation_revision": 2,
            "ledger_sequence": 5,
            "logical_time": "2026-08-16T21:00:00+08:00",
            "slices": {
                "memory_understandings": {
                    "availability": "available",
                    "items": [
                        {
                            "item_ref": "understanding:rel-1",
                            "privacy_class": "private",
                            "value": {
                                "facet": "relational_habit",
                                "summary": "他吐槽烦心事的时候不喜欢听大道理，顺着他一起骂两句他反而松快。",
                                "status": "active",
                            },
                        }
                    ],
                },
                "relationship_slice": {
                    "availability": "available",
                    "items": [
                        {
                            "item_ref": "rel:1",
                            "privacy_class": "shared_with_counterpart",
                            "value": {
                                "stage": "close_friend",
                                "variables": {"trust_bp": 6400, "closeness_bp": 6800},
                                "recent_authored_signals": [
                                    {
                                        "signal_code": "嘴上常互损但心里挺护短",
                                        "rationale_code": "前两天熬夜陪我改表",
                                        "confidence_bp": 7000,
                                    }
                                ],
                            },
                        }
                    ],
                },
            },
        }
    )
    with chat_disclosure_ledger_scope(ledger, world_id="world:stream-test"):
        view = snapshot.model_view()
        lived = view["materials"][LIVED_MOMENT_MATERIAL_KEY]
        assert "刚刚延续的心绪：" in lived
        assert "[未开口]台阶已经递过了" in lived
        assert "我们平时的相处默契：他吐槽烦心事的时候不喜欢听大道理" in lived

        bounded = bounded_inbound_context({"inner_life_snapshot": view})
        atlas = bounded["context_window"]["core_life_atlas"]
        milestones = atlas.get("shared_history_and_relationship_milestones", [])
        assert any("嘴上常互损但心里挺护短" in item for item in milestones)
        assert any("不喜欢听大道理" in item for item in milestones)


def test_split_lived_moment_clauses_preserves_internal_semicolons_and_readings() -> None:
    lived = (
        "今天已经过的：上午去图书馆还了书；中午吃了牛肉面。"
        "平时对他的了解与喜好印象：嘴硬心软｜不爱喝甜腻奶茶。"
        "我们平时的相处默契：遇到烦心事先同仇敌忾。"
        "刚刚延续的心绪：刚看他发来吐槽 ➔ [未开口]先等他把话说完。"
    )
    clauses = split_lived_moment_clauses(lived)
    assert clauses[0] == "今天已经过的：上午去图书馆还了书；中午吃了牛肉面"
    assert "平时对他的了解与喜好印象：嘴硬心软｜不爱喝甜腻奶茶" in clauses
    assert "我们平时的相处默契：遇到烦心事先同仇敌忾" in clauses
    assert "刚刚延续的心绪：刚看他发来吐槽 ➔ [未开口]先等他把话说完" in clauses

    presented = present_context_evidence(
        {
            "inner_life_snapshot": {
                "contract": "inner-life-snapshot.1",
                "materials": {
                    "memory_understandings": [
                        {
                            "understanding_id": "u:1",
                            "source_ref": "understanding:u:1",
                            "facet": "counterpart_portrait",
                            "summary": "嘴硬心软",
                        }
                    ],
                    "relevant_facts": [
                        {"fact_id": "f:1", "source_ref": "fact:f:1", "text": "不爱喝甜腻奶茶"}
                    ],
                    "lived_moment": lived,
                },
            }
        }
    )
    current_moment = presented["inner_life_snapshot"]["materials"]["lived_moment"]["current_moment"]
    assert "平时对他的了解与喜好印象：嘴硬心软｜不爱喝甜腻奶茶" in current_moment
    assert "我们平时的相处默契：遇到烦心事先同仇敌忾" in current_moment
    assert "刚刚延续的心绪：" in current_moment
    assert "今天已经过的：" not in current_moment


def test_silence_appraisal_opportunity_checks_opened_at_not_old_receipt_time(monkeypatch) -> None:
    monkeypatch.setenv("WORLD_V2_PRIVATE_IMPRESSION_MIN_INTERVAL_SECONDS", "60")
    sent_at = datetime(2026, 8, 16, 10, 0, tzinfo=UTC)
    opened_at = sent_at + timedelta(hours=4)
    now = opened_at + timedelta(minutes=15)

    world_id = "world:silence-test"
    trigger_id = "silence-stage:act-1:4h"
    digest_hex = hashlib.sha256(
        json.dumps(
            {"world_id": world_id, "trigger_id": trigger_id},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    opened_event_id = f"event:silence-appraisal:opened:{digest_hex}"

    from companion_daemon.world_v2.character_interior.run_result import (
        CausalOpportunityPolicy,
    )

    receipt_event = SimpleNamespace(
        event_id="event:receipt:1",
        event_type="ExecutionReceiptRecorded",
        correlation_id="corr:1",
        logical_time=sent_at,
    )
    opened_event = SimpleNamespace(
        event_id=opened_event_id,
        event_type="WorldEventCommitted",
        correlation_id="corr:2",
        logical_time=opened_at,
    )
    process = SimpleNamespace(
        process_kind="silence_appraisal",
        trigger_id=trigger_id,
    )
    projection = SimpleNamespace(
        world_id=world_id,
        committed_world_event_refs=(receipt_event, opened_event),
    )
    policy = CausalOpportunityPolicy(merge_window_seconds=60, expiry_seconds=86_400)
    runtime = object.__new__(CharacterInteriorWorldStimulusRuntime)
    runtime._world_id = world_id
    runtime._opportunity_runtime = SimpleNamespace(is_expired=lambda *args, **kwargs: False)
    assert not runtime._opportunity_is_expired(
        source_events=(receipt_event,),
        at=now,
        policy=policy,
        processes=(process,),
        projection=projection,
    )
    assert runtime._opportunity_is_expired(
        source_events=(receipt_event,),
        at=opened_at + timedelta(hours=3),
        policy=policy,
        processes=(process,),
        projection=projection,
    )


def test_eligible_text_allows_life_intent_and_relationship_commitment() -> None:
    from companion_daemon.world_v2.proposal_envelope import DecisionProposal

    class _MockDecisionProposal(DecisionProposal):
        pass

    base_payload = SimpleNamespace(
        value=lambda: {"beat_drafts": [{"content_type": "text/plain", "inline_text": "好呀"}]}
    )
    proposal = object.__new__(_MockDecisionProposal)
    object.__setattr__(
        proposal,
        "action_intents",
        (SimpleNamespace(kind="reply", layer="external_action"),),
    )
    object.__setattr__(
        proposal,
        "proposed_changes",
        (
            SimpleNamespace(kind="expression_plan_transition", payload=base_payload),
            SimpleNamespace(kind="life_intent", payload=SimpleNamespace()),
            SimpleNamespace(kind="relationship_commitment", payload=SimpleNamespace()),
        ),
    )
    assert eligible_text(proposal)

    disallowed = object.__new__(_MockDecisionProposal)
    object.__setattr__(
        disallowed,
        "action_intents",
        (SimpleNamespace(kind="reply", layer="external_action"),),
    )
    object.__setattr__(
        disallowed,
        "proposed_changes",
        (
            SimpleNamespace(kind="expression_plan_transition", payload=base_payload),
            SimpleNamespace(kind="fact_transition", payload=SimpleNamespace()),
        ),
    )
    assert not eligible_text(disallowed)


def test_paid_private_impression_draft_uses_durable_confidence() -> None:
    draft = compile_paid_private_impression_draft(
        reflection_summary="他每次遇到加班破事都先拿玩笑垫一句。",
        offered_source_refs=("appraisal:a1:h1",),
        keep_impression=True,
        confidence_bp=6_800,
    )
    assert draft is not None
    assert draft.confidence_bp == 6_800


def test_multi_bubble_qq_ingress_exposes_inbound_bubbles() -> None:
    now = datetime(2026, 8, 16, 12, 0, tzinfo=UTC)
    store = MemoryQQIngressStore()
    store.submit(
        QQIngressFragment(
            source_event_id="m1",
            recipient_id="10001",
            observed_at=now,
            content_shape="text",
            text="我刚打完密室出来",
        ),
        received_at=now,
    )
    store.submit(
        QQIngressFragment(
            source_event_id="m2",
            recipient_id="10001",
            observed_at=now + timedelta(milliseconds=300),
            content_shape="text",
            text="腿都跑软了",
        ),
        received_at=now + timedelta(milliseconds=300),
    )
    batch = store.claim_due(now=now + timedelta(seconds=10))
    assert batch is not None
    assert batch.metadata.get("inbound_bubbles") == ["我刚打完密室出来", "腿都跑软了"]

    trig = TriggerMessage(
        event_ref="event:obs:1",
        event_payload_hash="sha256:" + "a" * 64,
        observation_ref="obs:1",
        source_world_revision=1,
        actor="user:1",
        channel="qq_c2c",
        reply_target="10001",
        text="我刚打完密室出来\n腿都跑软了",
        inbound_bubbles=("我刚打完密室出来", "腿都跑软了"),
    )
    dumped = trig.model_dump(mode="json")
    assert dumped["inbound_bubbles"] == ["我刚打完密室出来", "腿都跑软了"]


@pytest.mark.asyncio
async def test_multi_head_affect_update_resolves_latest_matching_head_by_dimension() -> None:
    from companion_daemon.world_v2.deliberation import ModelInput, ModelRoute
    from companion_daemon.world_v2.proposal_envelope import ProposalEvidenceRef

    class _TwoHeadUpdateProvider:
        model = "two-head-update-test"

        async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
            del messages, temperature
            return json.dumps(
                {
                    "appraisal_draft": {
                        "appraise": True,
                        "affect": "update",
                        "brief_rationale": "Hearing he got home safely eases the newer worry.",
                        "behavior_tendency": "relieved",
                        "stance": "softened",
                        "display_strategy": "model_owned",
                        "confidence": 7000,
                        "meanings": [{"meaning": "relieved_he_is_home", "confidence": 7000}],
                        "attribution": "user",
                        "severity": 4000,
                        "components": [
                            {"dimension": "anxiety", "target_intensity_bp": 3000},
                            {"dimension": "warmth", "target_intensity_bp": 5500},
                        ],
                    },
                    "expression_draft": {
                        "timing_choice": "now",
                        "beats": [{"modality": "text", "text": "到家就好，早点歇着吧。"}],
                        "stance": "warm",
                        "brief_rationale": "Respond warmly.",
                        "confidence": 7000,
                        "world_claims": [],
                    },
                },
                ensure_ascii=False,
            )

    req_context = {
        "world_revision": 4,
        "inner_life_snapshot": {
            "materials": {
                "affect": [
                    {
                        "episode_id": "affect:older",
                        "source_ref": "affect:older",
                        "status": "active",
                        "entity_revision": 1,
                        "opened_at": "2026-08-16T10:00:00Z",
                        "components": [
                            {
                                "component_id": "component:anx-1",
                                "dimension": "anxiety",
                                "intensity_bp": 4500,
                                "residue_bp": 500,
                                "decay_profile": {"floor_bp": 300},
                            }
                        ],
                    },
                    {
                        "episode_id": "affect:newer",
                        "source_ref": "affect:newer",
                        "status": "active",
                        "entity_revision": 1,
                        "opened_at": "2026-08-16T11:30:00Z",
                        "components": [
                            {
                                "component_id": "component:anx-2",
                                "dimension": "anxiety",
                                "intensity_bp": 5200,
                                "residue_bp": 500,
                                "decay_profile": {"floor_bp": 300},
                            }
                        ],
                    },
                ]
            },
            "source_inventory": [
                {
                    "scope": "affect",
                    "source_ref": "affect:older",
                    "entity_revision": 1,
                    "direct_source_refs": ["event:affect:1"],
                },
                {
                    "scope": "affect",
                    "source_ref": "affect:newer",
                    "entity_revision": 1,
                    "direct_source_refs": ["event:affect:2"],
                },
            ],
        },
    }
    req = ModelInput(
        call_id="call:two-head-update",
        attempt_id="attempt:two-head-update",
        route=ModelRoute(tier="flash", reason_code="ordinary", router_version="test.1"),
        capsule_id="a" * 64,
        trigger_ref="event:observation:1",
        evaluated_world_revision=4,
        model_content_json=json.dumps(req_context),
        trigger_evidence=(
            ProposalEvidenceRef(
                ref_id="observation:1",
                evidence_kind="observed_message",
                source_world_revision=4,
                immutable_hash="sha256:" + "b" * 64,
            ),
        ),
        trigger_message=TriggerMessage(
            event_ref="event:observation:1",
            event_payload_hash="sha256:" + "b" * 64,
            observation_ref="observation:1",
            source_world_revision=4,
            actor="user:primary",
            channel="qq_c2c",
            reply_target="qq:user:1",
            text="我安全到家啦",
        ),
    )
    cognition = InboundCharacterAuthor(flash_model=_TwoHeadUpdateProvider())
    result = await cognition._appraisal_materializer.propose(req)
    proposal = (
        result.raw_proposal
        if isinstance(result.raw_proposal, dict)
        else json.loads(result.raw_proposal)
    )
    affect_changes = [
        c for c in proposal["proposed_changes"] if "affect" in c["kind"]
    ]
    assert len(affect_changes) == 1
    affect_change_json = json.dumps(affect_changes[0], ensure_ascii=False)
    assert "affect:newer" in affect_change_json
    assert "affect:older" not in affect_change_json


def test_sociometer_coordinates_open_curiosity_and_slow_evolving_survive_inbound_window() -> None:
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.memory_consolidation_contract import (
        HOST_SOURCE_BINDING,
        UNDERSTANDING_CONTRACT,
        tool_contract,
    )

    consolidation = tool_contract(
        capability_payload={
            "world_id": "world:test",
            "offered_tokens": ["m0"],
            "understanding_tokens": [],
            "understanding_source_tokens": ["m0"],
            "understanding_contract": UNDERSTANDING_CONTRACT,
            "source_binding": HOST_SOURCE_BINDING,
        },
        source_refs=("mem:1",),
        recall_allowed=False,
        compact_synthesis_transport=True,
        named_choices=True,
        quote_handles=True,
    )
    assert "open_curiosity" in consolidation.provider_tools[0]["function"]["description"]

    logical_time = datetime.fromisoformat("2026-11-10T21:30:00+08:00")
    materials = {
        "stable_self": [
            {
                "source_ref": "character-core:1",
                "slow_evolving": {
                    "attachment_tendency": "balanced",
                    "autonomy_style": "self_directed",
                    "conflict_style": "deliberative",
                    "coordinate_catalog_digest": "sha256:" + "f" * 64,
                    "coordinate_catalog_version": "core-v1",
                },
            }
        ],
        "memory_understandings": [
            {
                "understanding_id": "u:curiosity:1",
                "source_ref": "understanding:curiosity:1",
                "facet": "open_curiosity",
                "status": "active",
                "summary": "一直好奇他毕业设计到底选了哪个方向，看他平时熬夜又不太主动细讲。",
            },
            {
                "understanding_id": "u:self:1",
                "source_ref": "understanding:self:1",
                "facet": "private_self",
                "status": "active",
                "summary": "最近手头紧加上社团杂事多，不想在别人面前露怯讨同情。",
            },
        ],
        "relationship": [
            {
                "subject_ref": "user:geoff",
                "stage": "friend",
                "variables": {
                    "closeness_bp": 1835,
                    "trust_bp": 1380,
                    "mutuality_bp": 1115,
                    "respect_bp": 1575,
                    "reliability_bp": 0,
                    "repair_confidence_bp": 375,
                },
                "recent_authored_signals": [
                    {
                        "signal_code": "能聊到一块儿但还没到什么都交底的地步",
                        "rationale_code": "平时贫嘴挺多，真遇到事各留半分",
                        "confidence_bp": 7800,
                    }
                ],
            }
        ],
    }

    moment = _rendered_lived_moment(materials, logical_time)
    assert moment is not None
    assert "心里悬着的好奇/未挑明念头：一直好奇他毕业设计到底选了哪个方向" in moment
    assert "近期活法与心气：最近手头紧加上社团杂事多" in moment
    assert "一直好奇他毕业设计" not in moment.split("心里悬着的好奇/未挑明念头：")[0]
    assert "能聊到一块儿但还没到什么都交底的地步" in moment
    assert "客观关系坐标：亲近1835bp、信任1380bp、靠谱度0bp、修复信心375bp、双向对等1115bp、尊重1575bp" in moment

    presented = present_context_evidence(
        {
            "inner_life_snapshot": {
                "contract": "inner-life-snapshot.1",
                "materials": {**materials, "lived_moment": moment},
            }
        }
    )
    assert (
        "心里悬着的好奇/未挑明念头："
        in presented["inner_life_snapshot"]["materials"]["lived_moment"]["current_moment"]
    )

    bounded = bounded_inbound_context(
        {
            "current_trigger_message": {"text": "今晚风好大"},
            "inner_life_snapshot": {
                "contract": "inner-life-snapshot.1",
                "materials": {**materials, "lived_moment": moment},
            },
        }
    )
    kept_slow = bounded["inner_life_snapshot"]["materials"]["stable_self"][0]["slow_evolving"]
    assert kept_slow == {
        "attachment_tendency": "balanced",
        "autonomy_style": "self_directed",
        "conflict_style": "deliberative",
    }
    assert "心里悬着的好奇/未挑明念头：" in bounded["current_trigger_message"]["current_inner_moment"]
    milestones = bounded["context_window"]["core_life_atlas"]["shared_history_and_relationship_milestones"]
    assert any("体感底色：" in m and "双向对等偏低" in m and "bp" not in m for m in milestones)
    assert any("open_curiosity" in m for m in milestones)


def test_deterministic_attention_spotlight_and_contrastive_preference_preserve_prefix_cache() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        dialogue_tail_inbound_material,
    )
    from companion_daemon.world_v2.character_interior.inbound_prompt import (
        conversation_atomic_slim_system_prompt,
    )

    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀角色身份。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=False,
    )
    assert "人际主体性与表里空间" in prompt
    assert "my_stance" in prompt
    assert "趁2分钟撤回窗还在" in prompt
    for banned_bias in (
        "掉价",
        "上赶着",
        "吃醋",
        "欲擒故纵",
        "暧昧试探",
        "摒弃两种一阶失真",
        "树洞顾问",
        "知心姐姐",
        "顺嘴损一句",
        "毒舌",
    ):
        assert banned_bias not in prompt

    base_materials = {
        "stable_self": [{"source_ref": "core:1", "slow_evolving": {"autonomy_style": "self_directed"}}],
        "recent_self_experiences": {
            "items": [
                {
                    "source_ref": "exp:club-poster",
                    "text": "下午去文印店取社团海报，老板把色差印偏了一大截还得重排",
                    "shared_in_chat": False,
                }
            ]
        },
        "perception": [
            {
                "influence_id": "perc:bili:1",
                "title": "【高校吐槽】室友半夜外放语音怎么破",
                "summary": "弹幕全在支损招",
            }
        ],
        "memory_understandings": [
            {
                "facet": "open_curiosity",
                "status": "active",
                "summary": "他遇到室友闹别扭到底是直接硬刚还是闷声搬出去住",
            }
        ],
        "relationship": [
            {
                "stage": "friend",
                "variables": {
                    "closeness_bp": 1835,
                    "trust_bp": 1380,
                    "mutuality_bp": 1115,
                    "respect_bp": 1575,
                },
            }
        ],
    }
    boundaries = {
        "source_ref_aliases": {
            "S01": "exp:club-poster",
            "S02": "perc:bili:1",
        },
        "world_claim_source_refs": {
            "current_world": ["S01", "S02"],
            "past_world": ["S01", "S02"],
        },
    }

    spotlights: list[dict[str, object] | None] = []
    serialized_turns: list[str] = []
    for i in range(40):
        packet = {
            "expression_capabilities": {"modalities": ["text"]},
            "inner_life_snapshot": {
                "contract": "inner-life-snapshot.1",
                "snapshot_id": "inner-life-snapshot:sha256:fixed-snap",
                "materials": json.loads(json.dumps(base_materials, ensure_ascii=False)),
            },
            "expression_hard_boundaries": boundaries,
            "request": {"trigger_ref": f"event:inbound:{i}"},
            "current_trigger_message": {"text": f"测试消息{i}"},
        }
        first = bounded_inbound_context(packet)
        replay = bounded_inbound_context(packet)
        assert first == replay
        spotlights.append(first["context_window"].get("attention_spotlight"))
        tailed = dialogue_tail_inbound_material(first)
        serialized_turns.append(json.dumps(tailed, ensure_ascii=False, separators=(",", ":")))

    active_count = sum(1 for sp in spotlights if sp is not None)
    # Neither muted (0%) nor forced every turn (100%)
    assert 10 <= active_count <= 32
    seen_kinds = {sp["focus_kind"] for sp in spotlights if isinstance(sp, dict)}
    assert len(seen_kinds) >= 2
    for sp in spotlights:
        if isinstance(sp, dict):
            assert "上赶着" not in str(sp.get("mind_foreground", ""))

    # Prefix before context_window (including inner_life_snapshot) stays byte-identical across turns
    import os

    common_prefix = os.path.commonprefix(serialized_turns)
    assert '"inner_life_snapshot"' in common_prefix
    assert '"attention_spotlight"' not in common_prefix


def test_two_step_my_state_and_my_stance_separate_impulse_from_display_strategy() -> None:
    from companion_daemon.world_v2.present_prompt import compile_slim_consider_payload

    compiled = compile_slim_consider_payload(
        {
            "my_state": "挺好奇对方刚才提的那场聚会都有谁，但还没熟到能直接打听隐私",
            "my_stance": "保持普通朋友的体面分寸，不直问名单，顺手借刚看的八卦吐槽旁敲侧击看对方怎么接",
            "messages": ["哈哈听着挺热闹，我刚正好刷到个聚会冷场的吐槽贴笑死"],
            "photo": False,
        }
    )
    assert compiled is not None
    app = compiled["appraisal_draft"]
    exp = compiled["expression_draft"]
    assert "挺好奇对方刚才提的那场聚会" in app["behavior_tendency"]
    assert app["stance"] == "保持普通朋友的体面分寸，不直问名单，顺手借刚看的八卦吐槽旁敲侧击看对方怎么接"
    assert app["display_strategy"] == app["stance"]
    assert app["behavior_tendency"] != app["display_strategy"]
    assert exp["stance"] == app["stance"]


def test_solo_world_stimulus_secondary_stance_reaches_continuous_inner_stream() -> None:
    solo_elaborated = {
        "proposed_changes": [{"kind": "appraisal_transition", "payload": {}}],
        "action_intents": [],
        "brief_rationale": "刷到异地朋友冷战的帖子，顺带想起还不清楚对方平时遇到分歧是冷处理还是直说",
        "behavior_tendency": "有点好奇对方对这事的看法",
        "stance": "还不至于专门拿感情问题去审问对方，留着当个闲聊由头就行",
        "display_strategy": "不直问，回头聊起日常时顺嘴拿这帖子的槽点探探口风",
    }
    solo_no_change = {
        "proposed_changes": [],
        "action_intents": [],
        "brief_rationale": "普通通知没触动",
        "behavior_tendency": "no_change",
        "stance": "no_change",
        "display_strategy": "No outward change.",
    }
    projection = SimpleNamespace(
        execution_receipts=(),
        proposal_audits=(
            SimpleNamespace(
                proposal_id="proposal:character-interior-world-stimulus:1",
                proposal_json=json.dumps(solo_no_change, ensure_ascii=False),
            ),
            SimpleNamespace(
                proposal_id="proposal:character-interior-world-stimulus:2",
                proposal_json=json.dumps(solo_elaborated, ensure_ascii=False),
            ),
        ),
    )
    ledger = compile_chat_disclosure_ledger(projection)
    assert len(ledger.recent_inner_stream) == 1
    assert ledger.recent_inner_stream[0].startswith("[独处闪念]")
    assert "分寸：不直问" in ledger.recent_inner_stream[0]


@pytest.mark.asyncio
async def test_world_stimulus_appraisal_allows_cross_domain_resonance() -> None:
    from test_brief_interior_and_runtime_readings import BriefRole, _runtime

    model = BriefRole(decision="activate", include_affect=True)
    runtime, _, _ = _runtime(model=model)
    result = await runtime.drain_one()
    assert result.work_status == "accepted"
    packet = json.loads(model.messages[0][1]["content"])
    instruction = packet["reflection_scope"]["instruction"]
    assert "本次评估对象仅限" not in instruction
    assert "联想到与对方的未解好奇" in instruction
    assert "display_strategy" in instruction
    assert "猜测不构成对方已经做过或想过的外部事实" in instruction


def test_corrupted_bpe_impression_quarantined_and_relationship_stage_visible() -> None:
    from companion_daemon.world_v2.character_interior.contracts import (
        _walking_in_impression,
        _walking_in_relational_tension,
    )
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    corrupted = (
        "我今天到底不是真给气硬的撂电话,是我到这心定了这个手位:"
        "每天回我那句没,那这句老说以是等四天不亲的事,我也认了对他多少喜欢,但不低头;让狗血"
    )
    clean = "名单里写我名字那会儿我还想往好处看，今天分活就成了这口软刀子。"
    walked = _walking_in_impression(
        [
            {"status": "active", "reflection_summary": corrupted},
            {"status": "active", "reflection_summary": clean},
        ]
    )
    assert walked is not None
    assert "让狗血" not in walked
    assert "软刀子" in walked

    tension = _walking_in_relational_tension(
        {
            "stage": "friend",
            "variables": {
                "closeness_bp": 1835,
                "trust_bp": 1380,
                "reliability_bp": 0,
                "repair_confidence_bp": 375,
                "mutuality_bp": 1115,
                "respect_bp": 1575,
            },
            "recent_authored_signals": [
                {"signal_code": "平时能聊到一块，但还没熟到能越界管闲事"}
            ],
        }
    )
    assert tension is not None
    assert "普通朋友(friend)" in tension

    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "turns": [
                        {
                            "speaker": "counterpart",
                            "text": "忙完啦",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-11-11T09:00:00Z",
                        }
                    ]
                },
                "private_impressions": [
                    {
                        "source_ref": "imp:corrupt",
                        "subject_ref": "agent:companion",
                        "expiry_condition": "until_counter_evidence",
                        "first_seen": "2026-11-11T08:00:00Z",
                        "last_supported": "2026-11-11T08:00:00Z",
                        "reflection_summary": corrupted,
                    },
                    {
                        "source_ref": "imp:clean",
                        "subject_ref": "agent:companion",
                        "expiry_condition": "until_counter_evidence",
                        "first_seen": "2026-11-11T08:10:00Z",
                        "last_supported": "2026-11-11T08:10:00Z",
                        "reflection_summary": clean,
                    },
                ],
                "relationship": {
                    "stage": "friend",
                    "variables": {
                        "closeness_bp": 1835,
                        "trust_bp": 1380,
                        "mutuality_bp": 1115,
                        "respect_bp": 1575,
                    },
                    "recent_authored_signals": [
                        {"signal_code": "聊得来但还是普通朋友分寸"}
                    ],
                },
            }
        }
    }
    bounded = bounded_inbound_context(packet)
    kept = bounded["inner_life_snapshot"]["materials"]["private_impressions"]
    assert [item["source_ref"] for item in kept] == ["imp:clean"]
    atlas_shared = bounded["context_window"]["core_life_atlas"][
        "shared_history_and_relationship_milestones"
    ]
    assert any("公开阶段=普通朋友" in line for line in atlas_shared)


def test_elastic_scratchpad_speaking_subtext_carryover_and_slim4_spotlight() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.present_prompt import compile_slim_consider_payload

    long_state = (
        "四天没音信突然冒出来说跟实验室师妹拼恐怖密室，心里其实是有点膈应和好奇那个师妹是谁的，"
        + "但我们现在只是普通朋友阶段，我肯定不能像查户口一样追问，" * 5
    )
    long_stance = (
        "把对师妹的好奇压在水面下，绝不直问是谁，先顺着手边社团搭档的事或刚刷到的内容拐个弯试探一下，"
        + "面上保持轻松随便不露底，" * 5
    )
    compiled = compile_slim_consider_payload(
        {
            "my_state": long_state,
            "my_stance": long_stance,
            "messages": ["哈哈嗓子都喊劈了是有多吓人"],
            "photo": False,
        }
    )
    assert compiled is not None
    assert len(compiled["expression_draft"]["stance"]) <= 128
    inner_sum = compiled["expression_draft"]["private_turn_state"]["inner_state_summary"]
    assert len(inner_sum) <= 480
    assert "（分寸：" in inner_sum

    two_step_speaking = {
        "private_turn_state": {"inner_state_summary": inner_sum},
        "stance": compiled["expression_draft"]["stance"],
        "behavior_tendency": compiled["appraisal_draft"]["behavior_tendency"],
        "action_intents": [{"action_id": "act:2", "kind": "send_message"}],
    }
    projection = SimpleNamespace(
        execution_receipts=(),
        proposal_audits=(
            SimpleNamespace(
                proposal_id="proposal:expression:spk1",
                proposal_json=json.dumps(two_step_speaking, ensure_ascii=False),
            ),
        ),
    )
    ledger = compile_chat_disclosure_ledger(projection)
    assert ledger.recent_inner_stream == ()

    silent_projection = SimpleNamespace(
        execution_receipts=(),
        proposal_audits=(
            SimpleNamespace(
                proposal_id="proposal:expression:sil1",
                proposal_json=json.dumps({**two_step_speaking, "action_intents": []}, ensure_ascii=False),
            ),
        ),
    )
    silent_ledger = compile_chat_disclosure_ledger(silent_projection)
    assert len(silent_ledger.recent_inner_stream) == 1
    assert silent_ledger.recent_inner_stream[0].startswith("[未开口]")
    assert "师妹" in silent_ledger.recent_inner_stream[0]

    # Verify slim4 request shape (pinned_turn_id without top-level trigger_ref) activates spotlight
    fired_count = 0
    for idx in range(12):
        pkt = {
            "request": {"pinned_turn_id": f"pinned-turn-{idx}"},
            "current_trigger_message": {"message_id": f"m-{idx}", "text": "在干嘛"},
            "inner_life_snapshot": {
                "snapshot_id": f"snap-{idx}",
                "materials": {
                    "perception": [
                        {
                            "influence_id": "perc:1",
                            "accepted_at": "2026-11-11T08:00:00Z",
                            "headline": "AI独立科幻短片花絮",
                        }
                    ],
                    "relationship": {
                        "stage": "friend",
                        "variables": {"closeness_bp": 1835, "trust_bp": 1380, "mutuality_bp": 1115},
                    },
                },
            },
            "expression_hard_boundaries": {
                "source_ref_aliases": {"S01": "perc:1"},
                "world_claim_source_refs": {"current_world": ["S01"]},
            },
        }
        out = bounded_inbound_context(pkt)
        spot = out["context_window"].get("attention_spotlight")
        if spot is not None:
            fired_count += 1
    assert fired_count >= 4


def test_counterpart_prior_claims_and_proactive_sideways_pretext_spotlight() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        _build_proactive_attention_spotlight,
    )

    # 1. Inbound core_life_atlas surfaces counterpart's own prior claims alongside his new message
    pkt = {
        "request": {"pinned_turn_id": "turn-contrast-1"},
        "current_trigger_message": {
            "message_id": "m-99",
            "text": "昨晚陪社团师妹改海报改到十二点",
        },
        "inner_life_snapshot": {
            "snapshot_id": "snap-contrast-1",
            "materials": {
                "relevant_facts": [
                    {
                        "fact_id": "fact:busy-claim",
                        "source_ref": "fact:busy-claim",
                        "subject_ref": "user:geoff",
                        "summary": "他前天说这周赶开题报告忙得连喘气吃饭的时间都没有",
                    }
                ],
                "relationship": {
                    "stage": "friend",
                    "variables": {"closeness_bp": 2400, "trust_bp": 2100, "mutuality_bp": 1900},
                },
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "fact:busy-claim"},
            "world_claim_source_refs": {"shared_history": ["S01"]},
        },
    }
    out = bounded_inbound_context(pkt)
    atlas = out["context_window"]["core_life_atlas"]
    assert "counterpart_recent_claims_and_facts" in atlas
    assert any("喘气吃饭" in line and "[S01]" in line for line in atlas["counterpart_recent_claims_and_facts"])

    # 2. Proactive attention spotlight deterministically pairs open_curiosity + unshared Bilibili/roommate pretext
    paired_spots = []
    for idx in range(12):
        spot = _build_proactive_attention_spotlight(
            snapshot={
                "snapshot_id": f"proactive-snap-{idx}",
                "materials": {
                    "memory_understandings": [
                        {
                            "status": "active",
                            "facet": "open_curiosity",
                            "summary": "他上周提过周末跟组里人去崇明岛团建，当时没好意思细问都有谁",
                            "source_ref": "mu:curiosity:1",
                        }
                    ],
                    "perception": [
                        {
                            "source_ref": "perc:bili:1",
                            "subjective_summary": "刷到一个吐槽实验室团建修罗场的搞笑视频",
                        }
                    ],
                },
            },
            trigger_ref=f"proactive-trig-{idx}",
            citeable_sources={
                "items": [
                    {"id": "s0", "ref": "mu:curiosity:1"},
                    {"id": "s1", "ref": "perc:bili:1"},
                ]
            },
        )
        if spot is not None:
            # Verify 100% deterministic replay for same snapshot_id + trigger_ref
            spot_again = _build_proactive_attention_spotlight(
                snapshot={
                    "snapshot_id": f"proactive-snap-{idx}",
                    "materials": {
                        "memory_understandings": [
                            {
                                "status": "active",
                                "facet": "open_curiosity",
                                "summary": "他上周提过周末跟组里人去崇明岛团建，当时没好意思细问都有谁",
                                "source_ref": "mu:curiosity:1",
                            }
                        ],
                        "perception": [
                            {
                                "source_ref": "perc:bili:1",
                                "subjective_summary": "刷到一个吐槽实验室团建修罗场的搞笑视频",
                            }
                        ],
                    },
                },
                trigger_ref=f"proactive-trig-{idx}",
                citeable_sources={
                    "items": [
                        {"id": "s0", "ref": "mu:curiosity:1"},
                        {"id": "s1", "ref": "perc:bili:1"},
                    ]
                },
            )
            assert spot == spot_again
            paired_spots.append(spot)

    assert len(paired_spots) >= 5
    sample = paired_spots[0]
    assert sample["focus_kind"] == "open_curiosity"
    assert "崇明岛团建" in sample["mind_foreground"]
    assert "团建修罗场" in sample["peripheral_material"]
    assert sample["peripheral_citeable_id"] == "s1"


def test_slim4_zero_amnesia_wire_dedup_cross_day_counterpart_claims_and_sore_spots() -> None:
    """Verify:
    1. compact_slim4_inbound_wire eliminates duplicate host echoes & raw bp spreadsheets
       with zero memory loss while preserving Qwen explicit KV-cache breakpoints;
    2. Recalled counterpart utterances (canonical `event:observation:...` / `dialogue-episode:...`)
       and `prospective_concern` understandings populate `counterpart_recent_claims_and_facts`;
    3. `personal_taste`, `prospective_concern`, and solo-life `own_sore_spot` surface cleanly
       without raw `xxxxbp` telemetry.
    """
    import json
    from datetime import datetime
    from companion_daemon.llm import apply_qwen_explicit_cache_breakpoints
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        cache_ordered_inbound_material,
        compact_slim4_inbound_wire,
        dialogue_tail_inbound_material,
    )
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    from companion_daemon.world_v2.reference_wire import (
        expand_reference_view,
        prepare_reference_view,
    )

    logical_time = datetime.fromisoformat("2026-11-12T21:30:00+08:00")
    materials = {
        "biographical_context": [
            {
                "season": "autumn",
                "active_life_arcs": [
                    {
                        "arc_id": "arc:scholarship",
                        "context_summary": "国奖答辩名单刚公示，自己熬了两周的课题差一名落选，心里正憋着股不服气的暗火",
                        "shared_in_chat": False,
                        "privacy_class": "private",
                    }
                ],
                "settled_biographical_coordinates": [
                    {
                        "coordinate_ref": "coord:dorm",
                        "category": "residence",
                        "summary": "大二住东师闵行四人间宿舍",
                        "privacy_class": "personal",
                    }
                ],
            }
        ],
        "affect": {
            "stable_entries": [
                {
                    "episode_id": "affect:ep:1",
                    "status": "active",
                    "summary": "评优差一名落选后一直窝着火",
                    "components": [
                        {"dimension": "hurt", "intensity_bp": 4200},
                        {"dimension": "resentment", "intensity_bp": 3900},
                    ],
                }
            ]
        },
        "relationship": [
            {
                "subject_ref": "user:geoff",
                "stage": "close_friend",
                "variables": {
                    "closeness_bp": 4800,
                    "trust_bp": 4100,
                    "mutuality_bp": 2100,
                    "respect_bp": 4600,
                    "reliability_bp": 3500,
                    "repair_confidence_bp": 3600,
                },
                "recent_authored_signals": [
                    {
                        "signal_code": "平时挺聊得来，但偶尔觉得他嘴上说忙却抓不住准话",
                        "rationale_code": "前几天刚推说组里忙到飞起",
                        "confidence_bp": 8000,
                    }
                ],
            }
        ],
        "memory_understandings": [
            {
                "understanding_id": "mu:prospective:1",
                "source_ref": "mu:prospective:1",
                "facet": "prospective_concern",
                "status": "active",
                "summary": "他提过周五下午要交中期开题报告，完事想问问过没过",
            },
            {
                "understanding_id": "mu:taste:1",
                "source_ref": "mu:taste:1",
                "facet": "personal_taste",
                "status": "active",
                "summary": "极度嫌弃网红甜腻芝士奶盖，只喝三分糖纯茶或冰美式",
            },
        ],
        "automatic_prefetch": {
            "items": [
                {
                    "source_ref": "event:observation:day1-excuse",
                    "epistemic_scope": "counterpart_report_only",
                    "occurred_from": "2026-11-09T20:15:00+08:00",
                    "occurred_to": "2026-11-09T20:16:00+08:00",
                    "text": "一段聊天：\n他：这周组里赶结题忙到飞起，游戏碰都不敢碰，最烦排队买网红奶茶\n我：那你先忙正事吧别熬太狠",
                    "episode_navigation": {"window": "verbose-internal-plumbing" * 8},
                    "reading_scope": "internal_scope_blob" * 5,
                    "authority_world_revision": 42,
                }
            ]
        },
        "recent_self_experiences": {
            "items": [
                {
                    "source_ref": "exp:print-fail",
                    "what_happened": "傍晚去学院楼补交材料被干事挑刺格式打回来重改",
                    "shared_in_chat": False,
                    "occurrence_entity_revision": 7,
                    "world_planning": {"internal": "plumbing" * 12},
                }
            ]
        },
        "since_he_last_spoke": {
            "last_counterpart_at": "2026-11-12T18:00:00+08:00",
            "prior_silence_human": "3小时30分钟",
            "silence_before_return_human": "3小时30分钟",
        },
        "conversation": ["他：旧镜像重复文本" * 25],
        "recent_dialogue": {
            "stable_turns": [
                {
                    "dialogue_id": "dialogue:99",
                    "speaker": "counterpart",
                    "text": "今天天气还行",
                    "occurred_at": "2026-11-12T18:00:00+08:00",
                    "continuity_reasons": ["recent"],
                    "acknowledges_observation_event_refs": ["event:obs:98"],
                }
            ],
            "volatile_last_turn": {
                "dialogue_id": "dialogue:100",
                "speaker": "counterpart",
                "text": "刚陪隔壁组新来的研一师妹排了四十分钟喜茶，顺便带她双排了两把金铲铲",
                "occurred_at": "2026-11-12T21:30:00+08:00",
            },
        },
    }
    moment = _rendered_lived_moment(materials, logical_time)
    assert moment is not None
    assert "平时自己的审美偏见与看法：极度嫌弃网红甜腻芝士奶盖" in moment
    assert "心里记挂他的近况：他提过周五下午要交中期开题报告" in moment

    raw_packet = {
        "expression_capabilities": {"modalities": ["text"]},
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "snapshot_id": "snap:test:slim4",
            "logical_time": "2026-11-12T21:30:00+08:00",
            "faculties": {f"faculty_{i}": {"material_keys": ["recent_dialogue"] * 6} for i in range(8)},
            "source_refs": [f"event:long-source-ref:{i}" for i in range(30)],
            "materials": {**materials, "lived_moment": moment},
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "event:observation:day1-excuse",
                "S02": "exp:print-fail",
            },
            "world_claim_source_refs": {
                "shared_history": ["S01"],
                "past_world": ["S02"],
            },
        },
        "request": {
            "call_id": "call:slim4:1",
            "trigger_ref": "event:inbound:slim4:1",
            "plan_response_input": {"huge_echo": "x" * 2200},
            "model_content_json": "y" * 600,
            "trigger_evidence": {"raw": "z" * 300},
        },
        "current_trigger_message": {
            "text": "刚陪隔壁组新来的研一师妹排了四十分钟喜茶，顺便带她双排了两把金铲铲",
        },
    }

    bounded = bounded_inbound_context(raw_packet)
    presented = present_context_evidence(bounded)
    ordered = cache_ordered_inbound_material(presented)
    raw_wire_len = len(json.dumps(ordered, ensure_ascii=False, separators=(",", ":")))

    compacted = compact_slim4_inbound_wire(ordered)
    ref_view, ref_bindings = prepare_reference_view(compacted)
    final_view = dialogue_tail_inbound_material(ref_view)
    slim_wire_json = json.dumps(final_view, ensure_ascii=False, separators=(",", ":"))

    # 1) Significant wire reduction with zero amnesia
    assert len(slim_wire_json) < raw_wire_len * 0.72
    assert expand_reference_view(ref_view, ref_bindings) == compacted
    assert list(final_view)[-1] == "current_trigger_message"
    assert list(final_view).index("inner_life_snapshot") < list(final_view).index("request")
    assert "plan_response_input" not in final_view["request"]
    assert "faculties" not in final_view["inner_life_snapshot"]
    assert "conversation" not in final_view["inner_life_snapshot"]["materials"]
    assert "prior_silence_human" not in final_view["inner_life_snapshot"]["materials"]["since_he_last_spoke"]
    assert "variables" not in final_view["inner_life_snapshot"]["materials"]["relationship"][0]
    assert "bp" not in final_view["current_trigger_message"]["current_inner_moment"]
    assert "平时自己的审美偏见与看法：" in final_view["current_trigger_message"]["current_inner_moment"]

    # 2) Cross-day recalled `event:observation:...` counterpart claim + prospective concern in core_life_atlas
    atlas = final_view["context_window"]["core_life_atlas"]
    claims = atlas["counterpart_recent_claims_and_facts"]
    assert any("[S01][3天前" in c and "游戏碰都不敢碰，最烦排队买网红奶茶" in c for c in claims)
    assert any("[记挂他近况]" in c and "周五下午要交中期开题报告" in c for c in claims)
    arcs = atlas["active_life_arcs_and_recent_clusters"]
    assert any("国奖答辩名单刚公示" in a for a in arcs)
    assert any("[个人审美偏见]" in a and "芝士奶盖" in a for a in arcs)

    # 3) Solo-life sore spot & counterpart prior claim eligible in attention_spotlight without raw bp
    sore_hits = 0
    for idx in range(25):
        probe_pkt = json.loads(json.dumps(raw_packet, ensure_ascii=False))
        probe_pkt["request"]["trigger_ref"] = f"event:sore-probe:{idx}"
        b = bounded_inbound_context(probe_pkt)
        spot = b.get("context_window", {}).get("attention_spotlight")
        if spot is not None:
            assert "bp" not in json.dumps(spot, ensure_ascii=False)
            if spot.get("focus_kind") == "own_sore_spot":
                sore_hits += 1
                assert "委屈受挫" in spot["mind_foreground"] or "闷气郁结" in spot["mind_foreground"]
    assert sore_hits >= 1

    # 4) Explicit Qwen KV-cache 4-breakpoint split still finds `,"since_he_last_spoke":` cleanly
    padded_packet = json.loads(json.dumps(raw_packet, ensure_ascii=False))
    padded_packet["inner_life_snapshot"]["materials"]["stable_self"] = [
        {"source_ref": "core:1", "identity_summary": "沈知栀长期性格与生平坐标。" * 400}
    ]
    padded_wire_json = json.dumps(
        dialogue_tail_inbound_material(
            prepare_reference_view(
                compact_slim4_inbound_wire(
                    cache_ordered_inbound_material(
                        present_context_evidence(bounded_inbound_context(padded_packet))
                    )
                )
            )[0]
        ),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    msgs = [
        {"role": "system", "content": "system prompt " * 400},
        {"role": "user", "content": padded_wire_json},
    ]
    cached_msgs = apply_qwen_explicit_cache_breakpoints(msgs)
    assert len(cached_msgs) == 3
    assert cached_msgs[1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert cached_msgs[1]["content"][0]["text"] + cached_msgs[2]["content"] == padded_wire_json


def test_semantic_association_seeds_uses_prepared_dense_index_without_literal_overlap() -> None:
    """`RecallCoordinator.semantic_association_seeds` prepares dense embeddings via
    `self._semantic_index` so zero-literal-overlap prehistory and scrolled-out
    counterpart contrast episodes surface cleanly even though `context.snapshot`
    itself uses the lexical-only base index.
    """
    import math
    from datetime import UTC, datetime

    from companion_daemon.world_v2.prehistory_memory_source import PrehistoryMemoryReading
    from companion_daemon.world_v2.recall_index import (
        InMemoryRecallIndex,
        RecallCursor,
        RecallDocument,
        RecallSourceBinding,
    )
    from companion_daemon.world_v2.recall_runtime import RecallCoordinator

    class ZeroBaseEmbedding:
        version = "zero.1"
        dimensions = 2

        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            return tuple((0.0, 0.0) for _ in texts)

    class SemanticIsomorphicEmbedding:
        version = "iso-dense.1"
        dimensions = 2
        dense_match_threshold_bp = 4200

        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            out: list[tuple[float, ...]] = []
            for t in texts:
                if "客厅公放球赛" in t or "房间里的声音拌过嘴" in t:
                    out.append((0.96, math.sqrt(1 - 0.96**2)))
                elif "网红奶茶" in t or "多肉葡萄" in t:
                    out.append((math.sqrt(1 - 0.95**2), 0.95))
                else:
                    out.append((0.5, math.sqrt(0.75)))
            return tuple(out)

    cursor = RecallCursor(ledger_sequence=42, world_revision=18, deliberation_revision=5)
    now = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    pre_doc = RecallDocument(
        document_id="doc:pre:roommate-noise",
        actor_ref="agent:celia",
        subject_refs=("agent:celia",),
        memory_kind="episodic",
        source_item_ref="prehistory-window:celia-10:0",
        source_slice="active_memory_candidates",
        source_refs=("event:archive:1", "event:record:10"),
        source_bindings=(
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type="CharacterPrehistoryArchiveAccepted",
                ref="event:archive:1",
                source_world_revision=1,
                immutable_hash="a" * 64,
            ),
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type="CharacterPrehistoryRecordImported",
                ref="event:record:10",
                source_world_revision=2,
                immutable_hash="b" * 64,
            ),
        ),
        source_world_revision=2,
        text="沈知栀和大学室友有次因为夜里房间里的声音拌过嘴，第二天商量了戴耳机和关灯时间。",
        link_refs=("memory:prehistory:celia-10",),
        occurred_from=datetime(2024, 10, 1, tzinfo=UTC),
        occurred_to=datetime(2024, 10, 31, tzinfo=UTC),
        status="active",
        privacy_class="personal",
        epistemic_scope="character_prehistory",
        prehistory=PrehistoryMemoryReading(
            actor_ref="agent:celia",
            occurred_from=datetime(2024, 10, 1, tzinfo=UTC),
            occurred_until=datetime(2024, 10, 31, tzinfo=UTC),
            time_precision="month",
            timezone_name="Asia/Shanghai",
            world_started_at=datetime(2026, 9, 1, tzinfo=UTC),
            participant_refs=(),
            location_ref=None,
            related_record_refs=(),
            entities=(),
            archive_event_ref="event:archive:1",
            archive_world_revision=1,
            archive_payload_hash="a" * 64,
        ),
    )
    cp_doc = RecallDocument(
        document_id="doc:ep:day1-milktea",
        actor_ref="agent:celia",
        subject_refs=("agent:celia", "user:1"),
        memory_kind="episodic",
        source_item_ref="dialogue-episode:1",
        source_slice="recent_dialogue",
        source_refs=("event:obs:day1-1",),
        source_bindings=(
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type="ObservationRecorded",
                ref="event:obs:day1-1",
                source_world_revision=3,
                immutable_hash="c" * 64,
            ),
        ),
        source_world_revision=3,
        text="他：我平时最烦排队买甜腻的网红奶茶了，纯纯浪费时间。",
        link_refs=("conversation:qq_private_1",),
        occurred_from=datetime(2026, 11, 9, 12, 0, tzinfo=UTC),
        occurred_to=datetime(2026, 11, 9, 12, 1, tzinfo=UTC),
        status="active",
        privacy_class="personal",
        authority="dialogue_record",
        epistemic_scope="counterpart_report_only",
    )

    base_index = InMemoryRecallIndex(embedding=ZeroBaseEmbedding())
    base_index.rebuild(cursor=cursor, documents=(pre_doc, cp_doc))
    coord = RecallCoordinator.from_built_index(
        index=base_index,
        cursor=cursor,
        actor_ref="agent:celia",
        subject_refs=("agent:celia", "user:1"),
        logical_time=now,
        semantic_embedding=SemanticIsomorphicEmbedding(),
        trigger_ref="event:obs:now",
    )
    try:
        # Query 1: Zero literal noun overlap with `pre_doc`, pure dense isomorphism
        pre_ids, _ = coord.semantic_association_seeds(
            expected_cursor=cursor,
            trigger_ref="event:obs:now",
            actor_ref="agent:celia",
            query_text="刚跟合租那哥们儿闹僵了，大半夜客厅公放球赛吵得根本睡不着",
        )
        assert pre_ids == ("memory:prehistory:celia-10",)

        # Query 2: Zero literal noun overlap with `网红奶茶`, pure dense contrast recall
        _, cp_refs = coord.semantic_association_seeds(
            expected_cursor=cursor,
            trigger_ref="event:obs:now",
            actor_ref="agent:celia",
            query_text="刚陪研一师妹排了四十分钟多肉葡萄芝士",
        )
        assert cp_refs == ("dialogue-episode:1",)
    finally:
        coord.close()

    # Wire token hygiene: stray `[S112]` in visible `messages` is stripped while `claims` keeps `"S112"`
    from companion_daemon.world_v2.reference_wire import expand_inbound_arguments

    cleaned_raw = expand_inbound_arguments(
        json.dumps(
            {
                "messages": ["刚刷到个巨傻的视频，笑得我肚子疼😂", "[S112]"],
                "claims": [{"scope": "current_world", "source_refs": ["S112"]}],
                "my_state": "刚看完灭霸早操视频乐坏了[S112]",
            },
            ensure_ascii=False,
        ),
        {"contract": "opaque-reference-bindings.2", "prefix": "@r:", "entries": {"@r:0": "event:" + "a" * 64}},
    )
    cleaned_obj = json.loads(cleaned_raw)
    assert cleaned_obj["messages"] == ["刚刷到个巨傻的视频，笑得我肚子疼😂"]
    assert cleaned_obj["claims"] == [{"scope": "current_world", "source_refs": ["S112"]}]
    assert "[S112]" not in cleaned_obj["my_state"]


def test_dialogue_contrast_anchor_promotion_and_prehistory_header_stripping() -> None:
    """Verify:
    1. When automatic prefetch falls back to local scoring (`embeddings=None`), a
       `dialogue-episode:` matched by `query.link_refs` (`dialogue_contrast_anchor`)
       is promoted to the front of `remaining` and survives `limit=6` even against
       6 newer lexical-matching filler episodes;
    2. Verbose `[记录时段 ...][事件发生时间 ...]` ISO8601 archive prefixes are condensed
       to `[YYYY-MM]` so `prehistory_story_clusters` exposes the actual lived story;
    3. Multi-line `dialogue-episode:` extracts substantive `他：...` lines and sorts
       cross-day (`3天前`) claims ahead of today's items in `counterpart_recent_claims_and_facts`.
    """
    from datetime import UTC, datetime
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.recall_index import (
        InMemoryRecallIndex,
        RecallCursor,
        RecallDocument,
        RecallQuery,
        RecallSourceBinding,
    )

    class ZeroEmbedding:
        version = "zero.v1"
        dimensions = 2

        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            return tuple((0.0, 0.0) for _ in texts)

    cursor = RecallCursor(ledger_sequence=80, world_revision=30, deliberation_revision=9)
    now = datetime(2026, 11, 12, 13, 30, tzinfo=UTC)

    day1_doc = RecallDocument(
        document_id="doc:ep:day1-contrast",
        actor_ref="agent:celia",
        subject_refs=("agent:celia", "user:1"),
        memory_kind="episodic",
        source_item_ref="dialogue-episode:day1",
        source_slice="recent_dialogue",
        source_refs=("event:obs:day1-milktea",),
        source_bindings=(
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type="ObservationRecorded",
                ref="event:obs:day1-milktea",
                source_world_revision=3,
                immutable_hash="c" * 64,
            ),
        ),
        source_world_revision=3,
        text="一段聊天：\n他：最烦排半小时队买那种甜腻网红奶茶，这周赶实验游戏碰都不敢碰",
        link_refs=("event:obs:day1-milktea",),
        occurred_from=datetime(2026, 11, 9, 12, 15, tzinfo=UTC),
        occurred_to=datetime(2026, 11, 9, 12, 16, tzinfo=UTC),
        status="active",
        privacy_class="personal",
        authority="dialogue_record",
        epistemic_scope="counterpart_report_only",
    )
    filler_docs = tuple(
        RecallDocument(
            document_id=f"doc:ep:filler-{idx}",
            actor_ref="agent:celia",
            subject_refs=("agent:celia", "user:1"),
            memory_kind="episodic",
            source_item_ref=f"dialogue-episode:filler-{idx}",
            source_slice="recent_dialogue",
            source_refs=(f"event:obs:filler-{idx}",),
            source_bindings=(
                RecallSourceBinding(
                    source_kind="committed_event",
                    authority_type="ObservationRecorded",
                    ref=f"event:obs:filler-{idx}",
                    source_world_revision=10 + idx,
                    immutable_hash=f"{idx}" * 64,
                ),
            ),
            source_world_revision=10 + idx,
            text=f"一段聊天：\n他：今天排了四十分钟队刚回实验室第{idx}次",
            link_refs=(f"event:obs:filler-{idx}",),
            occurred_from=datetime(2026, 11, 11, 10 + idx, 0, tzinfo=UTC),
            occurred_to=datetime(2026, 11, 11, 10 + idx, 5, tzinfo=UTC),
            status="active",
            privacy_class="personal",
            authority="dialogue_record",
            epistemic_scope="counterpart_report_only",
        )
        for idx in range(1, 8)
    )

    idx_engine = InMemoryRecallIndex(embedding=ZeroEmbedding())
    idx_engine.rebuild(cursor=cursor, documents=(day1_doc, *filler_docs))
    fallback_res = idx_engine.search(
        RecallQuery(
            query_text="刚排了四十分钟队买多肉葡萄奶盖",
            lexical_text="刚排了四十分钟队",
            cursor=cursor,
            actor_ref="agent:celia",
            subject_refs=("agent:celia", "user:1"),
            viewer_privacy_ceiling="private",
            at=now,
            link_refs=("event:obs:day1-milktea",),
            limit=6,
            accessibility_seed="test-local-fallback",
        )
    )
    hit_ids = [h.document.document_id for h in fallback_res.hits]
    assert "doc:ep:day1-contrast" in hit_ids
    assert hit_ids[0] == "doc:ep:day1-contrast"

    # Now verify boilerplate stripping + multi-line counterpart extraction + cross-day ordering
    long_episode_text = (
        "一段聊天：\n"
        + "\n".join(f"我：普通日常闲聊填充第{i}句，今天食堂阿姨手挺稳的" for i in range(8))
        + "\n他：嗯\n"
        + "他：最烦排半小时队买甜得发腻的网红奶茶，这周赶结题游戏碰都不敢碰\n"
        + "我：那你先忙正事吧"
    )
    prehistory_verbose = (
        "[记录时段 2021-01-01T00:00:00+08:00 至 2021-12-31T23:59:59.999999+08:00："
        "该角色的经历或获知过程；其中转述往事的发生时间以正文为准。]\n"
        "[事件发生时间 2024-10-15T23:30:00+08:00 至 2024-10-16T01:30:00+08:00] "
        "大二住四人寝那会儿，对床室友半夜连麦打排位吼到两点，第二天两人把耳机和熄灯规矩摊开说清了。"
    )
    pkt = {
        "request": {"pinned_turn_id": "turn-day4-verify", "logical_time": "2026-11-12T21:30:00+08:00"},
        "current_trigger_message": {
            "message_id": "m-day4",
            "text": "刚跟隔壁组新来的研一师妹排了四十分钟喜茶多肉葡萄，顺便带她双排了两把金铲铲",
        },
        "inner_life_snapshot": {
            "snapshot_id": "snap-day4-verify",
            "logical_time": "2026-11-12T21:30:00+08:00",
            "materials": {
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "dialogue-episode:today-chat",
                            "epistemic_scope": "counterpart_report_only",
                            "occurred_from": "2026-11-12T12:10:00+08:00",
                            "occurred_to": "2026-11-12T12:12:00+08:00",
                            "text": "一段聊天：\n他：中午在食堂吃了个猪脚饭",
                        },
                        {
                            "source_ref": "dialogue-episode:day1",
                            "epistemic_scope": "counterpart_report_only",
                            "occurred_from": "2026-11-09T20:15:00+08:00",
                            "occurred_to": "2026-11-09T20:18:00+08:00",
                            "text": long_episode_text,
                        },
                        {
                            "source_ref": "prehistory-record:dorm-noise",
                            "occurred_from": "2024-10-15T00:00:00+08:00",
                            "occurred_to": "2024-10-16T00:00:00+08:00",
                            "shared_in_chat": False,
                            "text": prehistory_verbose,
                        },
                    ]
                }
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "dialogue-episode:today-chat",
                "S02": "dialogue-episode:day1",
                "S03": "prehistory-record:dorm-noise",
            },
            "world_claim_source_refs": {
                "shared_history": ["S01", "S02"],
                "past_world": ["S03"],
            },
        },
    }
    out = bounded_inbound_context(pkt)
    atlas = out["context_window"]["core_life_atlas"]
    pre_clusters = atlas["prehistory_story_clusters"]
    assert any("对床室友半夜连麦打排位" in line and "[2024-10]" in line for line in pre_clusters)
    assert all("该角色的经历或获知过程" not in line for line in pre_clusters)

    cp_claims = atlas["counterpart_recent_claims_and_facts"]
    assert len(cp_claims) >= 2
    # Cross-day `[3天前...]` recalled claim must sit at index 0 ahead of `[今天...]` and retain mid-episode text
    assert "[S02]" in cp_claims[0] and "3天前" in cp_claims[0]
    assert "网红奶茶" in cp_claims[0] and "碰都不敢碰" in cp_claims[0]








