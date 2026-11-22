from __future__ import annotations

import json
import pytest

from companion_daemon.config import Settings
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
    expand_atomic_slim_payload,
)
from companion_daemon.world_v2.character_interior.nl_first_wire import (
    NlFirstFormatError,
    NlFirstUngroundedClaimError,
    append_nl_first_correction,
    conversation_nl_first_system_prompt,
    extract_nl_first_slim_envelope,
    parse_nl_first_response,
)
from companion_daemon.world_v2.plugins.memory_atlas import _citable_memory_shortcuts


def _sample_packet() -> dict:
    return {
        "expression_capabilities": {
            "modalities": ["text", "sticker", "reaction", "voice", "poke", "typing"],
            "max_beats": 8,
            "media_request_mode": "candidate_only",
            "sticker_options": [
                {"option_id": "qq-face:5", "label": "流泪"},
                {"option_id": "meme:cat_smug", "label": "得意猫"},
            ],
            "reaction_options": [
                {"option_id": "qq-face:76", "label": "赞"},
            ],
        },
        "current_trigger_message": {
            "dialogue_id": "d_cur",
            "source_ref": "d_cur",
            "text": "在干嘛呢",
            "current_inner_moment": "此刻时间：21:15（晚上）；眼前环境余光：校内宿舍起居空间",
        },
        "inner_life_snapshot": {
            "materials": {
                "lived_moment": "此刻在宿舍窝着",
                "relevant_facts": [
                    {
                        "source_ref": "fact:1",
                        "subject_ref": "user:geoff",
                        "source_excerpt": "我在成都理工读软件工程，开学大四",
                    }
                ],
            }
        },
        "context_window": {
            "citable_memory_shortcuts": [
                {
                    "alias": "S01",
                    "scopes": ["counterpart_history", "shared_history"],
                    "slice": "relevant_facts",
                    "subject_ref": "user:geoff",
                    "preview": "【对方本人自述】我在成都理工读软件工程，开学大四",
                }
            ],
            "recallable_own_messages": [{"message_id": "msg_own_1"}],
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "fact:1"},
            "world_claim_source_refs": {
                "counterpart_history": ["S01"],
                "shared_history": ["S01"],
                "current_world": ["S01"],
            },
        },
        "appraisal_affect_hard_boundaries": {"active_affect_heads": []},
    }


def test_nl_first_prompt_omits_json_bureaucracy_and_anchors_reality() -> None:
    prompt = conversation_nl_first_system_prompt(
        identity_instruction="沈知栀，华东师大中文系大三。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert "PAYLOAD_JSON" not in prompt
    assert "系统会自动核对" not in prompt
    assert "current_trigger_message.current_inner_moment" in prompt
    assert "【对方本人自述】" in prompt
    assert "[回忆查询:" in prompt
    assert "[发图]" in prompt
    assert "延后多久再发" in prompt


def test_nl_first_parser_preserves_verbatim_text_and_handles_annotated_media_tags() -> None:
    pkt = _sample_packet()
    raw = (
        "【第一反应】\n刚瘫床上手机就震了。\n\n"
        "【水下心思】\n周末盯场还压着呢，不过不想一上来就倒苦水。\n\n"
        "【QQ发出】\n"
        "瘫着刷手机呢\n"
        "[语音]（懒洋洋的）你今天怎么这么晚才回宿舍\n"
        "[表情:qq-face:5]（吐槽无奈的贴表情行之一）\n"
        "[贴表情:qq-face:76] (点赞)\n"
        "[戳一戳]\n"
        "[发图]\n\n"
        "【顺带打算】\n隔 60 秒主动补一句问他晚饭吃了没。"
    )
    parsed = parse_nl_first_response(
        raw,
        packet=pkt,
        recall_available=False,
        media_request_available=True,
    )
    assert parsed.kind == "decision"
    assert parsed.my_state == "刚瘫床上手机就震了。"
    assert parsed.photo is True
    assert parsed.messages == (
        "瘫着刷手机呢",
        {"voice": "（懒洋洋的）你今天怎么这么晚才回宿舍"},
        {"sticker_id": "qq-face:5"},
        {"reaction_id": "qq-face:76"},
        {"poke": True},
    )
    assert "60 秒" in parsed.intent_notes


def test_nl_first_parser_handles_recall_and_silence() -> None:
    pkt = _sample_packet()
    recall_raw = "【第一反应】\n他提的那件事我有点印象。\n【水下心思】\n先翻一下之前具体说过什么。\n【QQ发出】\n[回忆查询:旧书市场 豆沙包]"
    parsed = parse_nl_first_response(
        recall_raw, packet=pkt, recall_available=True, media_request_available=False
    )
    assert parsed.kind == "recall"
    assert parsed.recall_query == "旧书市场 豆沙包"

    with pytest.raises(NlFirstFormatError):
        parse_nl_first_response(
            recall_raw, packet=pkt, recall_available=False, media_request_available=False
        )

    silent_raw = "【第一反应】\n话才起了个头。\n【水下心思】\n等他把后面说完再接。\n【QQ发出】\n"
    parsed_silent = parse_nl_first_response(
        silent_raw, packet=pkt, recall_available=False, media_request_available=False
    )
    assert parsed_silent.kind == "decision"
    assert parsed_silent.messages == ()


class _StubExtractorProvider:
    def __init__(self, response_obj: dict) -> None:
        self._response_obj = response_obj
        self.calls: list[dict] = []

    async def complete_json_with_usage(self, messages, *, temperature: float = 0.0):
        self.calls.append({"messages": messages, "temperature": temperature})
        return json.dumps(self._response_obj, ensure_ascii=False), {
            "input_tokens": 500,
            "output_tokens": 40,
            "total_tokens": 540,
        }


@pytest.mark.asyncio
async def test_nl_first_pass2_skips_pure_silence_and_validates_slim4_contract() -> None:
    pkt = _sample_packet()
    stub = _StubExtractorProvider({"world_claims": [], "ungrounded_claims": []})
    silent_parsed = parse_nl_first_response(
        "【第一反应】\n看他话刚起头。\n【水下心思】\n先静静等他说完。\n【QQ发出】\n",
        packet=pkt,
        recall_available=False,
        media_request_available=True,
    )
    outer, usage = await extract_nl_first_slim_envelope(
        provider=stub,
        parsed=silent_parsed,
        packet=pkt,
        media_request_available=True,
    )
    assert len(stub.calls) == 0
    assert usage is None
    expanded = expand_atomic_slim_payload(
        json.loads(outer),
        recall_allowed=False,
        allow_nontext=True,
        require_media_choice=True,
    )
    assert expanded["expression_draft"]["timing_choice"] == "silent"
    assert expanded["expression_draft"]["beats"] == []


@pytest.mark.asyncio
async def test_nl_first_pass2_flags_ungrounded_claims_and_binds_valid_claims() -> None:
    pkt = _sample_packet()
    parsed = parse_nl_first_response(
        "【第一反应】\n他终于冒泡了。\n【水下心思】\n嘴上随便接两句。\n【QQ发出】\n大四还挺闲啊\n我这儿拿热包子暖手呢",
        packet=pkt,
        recall_available=False,
        media_request_available=False,
    )
    # Strict entailment rejects fabricated current action
    rejecting_stub = _StubExtractorProvider(
        {
            "world_claims": [
                {"claim_text": "他在读大四", "scope": "counterpart_history", "source_refs": ["S01"]}
            ],
            "ungrounded_claims": ["我这儿拿热包子暖手呢（当前记录显示在宿舍，未记录热包子）"],
        }
    )
    with pytest.raises(NlFirstUngroundedClaimError) as exc_info:
        await extract_nl_first_slim_envelope(
            provider=rejecting_stub,
            parsed=parsed,
            packet=pkt,
            media_request_available=False,
            strict_entailment=True,
        )
    assert "热包子" in str(exc_info.value)
    assert rejecting_stub.calls[0]["temperature"] == 0.0

    # Valid turn binds claims, drops invented aliases, and expands cleanly to slim4
    clean_parsed = parse_nl_first_response(
        "【第一反应】\n他终于冒泡了。\n【水下心思】\n先晾他两分钟再回。\n【QQ发出】\n大四还挺闲啊\n【顺带打算】\n先晾 120 秒再发。",
        packet=pkt,
        recall_available=False,
        media_request_available=False,
    )
    accepting_stub = _StubExtractorProvider(
        {
            "world_claims": [
                {"claim_text": "他在读大四", "scope": "counterpart_history", "source_refs": ["S01", "S99_INVALID"]}
            ],
            "ungrounded_claims": [],
            "later": 120,
        }
    )
    outer, usage = await extract_nl_first_slim_envelope(
        provider=accepting_stub,
        parsed=clean_parsed,
        packet=pkt,
        media_request_available=False,
        strict_entailment=True,
    )
    assert usage is not None
    expanded = expand_atomic_slim_payload(
        json.loads(outer),
        recall_allowed=False,
        allow_nontext=True,
        require_media_choice=False,
    )
    assert expanded["expression_draft"]["timing_choice"] == "later"
    assert expanded["expression_draft"]["delay_seconds"] == 120
    assert expanded["expression_draft"]["beats"][0]["text"] == "大四还挺闲啊"
    assert expanded["expression_draft"]["world_claims"] == [
        {"claim_text": "他在读大四", "scope": "counterpart_history", "source_refs": ["S01"]}
    ]


def test_nl_first_correction_preserves_two_message_audit_contract() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": json.dumps(
                {"inner_life_snapshot": {"role_result_correction": {"failure_detail": "不要编造热包子"}}},
                ensure_ascii=False,
            ),
        },
    ]
    append_nl_first_correction(msgs, {"failure_detail": "不要编造热包子"})
    assert len(msgs) == 2
    payload = json.loads(msgs[1]["content"])
    assert "role_result_correction" in payload
    assert "不要编造热包子" in payload["role_result_correction"]["instruction"]


def test_prefix_cache_ordering_tails_snapshot_hash_and_volatile_material_keys() -> None:
    raw = {
        "plan_management": {"allowed": True},
        "personal_action_evidence": {"items": []},
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "snapshot_hash": "abc123",
            "snapshot_id": "snap:1",
            "materials": {
                "since_he_last_spoke": {"seconds": 10},
                "day_sheet": "22:55",
                "我最近留下的": {"最近我说话的回合": 3},
                "moments_i_can_share": {"now": {"source_refs": ["event:trigger:clock:tick:1"]}},
                "photos_i_shared": ["刚发过一张图"],
                "stable_self": [{"trait": "calm"}],
                "relationship": [{"trust": 5000}],
                "relevant_facts": [{"text": "成都理工"}],
                "private_impressions": [{"stuck": "温和"}],
                "affect": [{"episode_id": "ep:1"}],
                "biographical_context": [{"age": 21}],
                "recent_dialogue": {"stable_turns": []},
            },
        },
    }
    ordered = dialogue_tail_inbound_material(cache_ordered_inbound_material(raw))
    top_keys = list(ordered.keys())
    assert top_keys.index("plan_management") < top_keys.index("inner_life_snapshot")
    assert top_keys.index("personal_action_evidence") < top_keys.index("inner_life_snapshot")
    snap_keys = list(ordered["inner_life_snapshot"].keys())
    assert snap_keys.index("materials") < snap_keys.index("snapshot_hash")
    mat_keys = list(ordered["inner_life_snapshot"]["materials"].keys())
    assert mat_keys.index("relevant_facts") < mat_keys.index("moments_i_can_share")
    assert mat_keys.index("private_impressions") < mat_keys.index("moments_i_can_share")
    assert mat_keys.index("photos_i_shared") < mat_keys.index("affect")
    assert mat_keys.index("moments_i_can_share") < mat_keys.index("biographical_context")
    assert mat_keys.index("relevant_facts") < mat_keys.index("day_sheet")
    assert mat_keys.index("relevant_facts") < mat_keys.index("since_he_last_spoke")
    assert mat_keys.index("relevant_facts") < mat_keys.index("我最近留下的")


def test_citable_memory_shortcuts_tags_relevant_fact_subjects() -> None:
    materials = {
        "relevant_facts": [
            {
                "source_ref": "fact:cp",
                "subject_ref": "user:geoff",
                "source_excerpt": "我在成都理工读软件工程，开学大四",
            },
            {
                "source_ref": "fact:self",
                "subject_ref": "agent:companion",
                "source_excerpt": "华东师大中文系大三",
            },
        ]
    }
    boundaries = {
        "source_ref_aliases": {"S01": "fact:cp", "S02": "fact:self"},
        "world_claim_source_refs": {
            "counterpart_history": ["S01"],
            "stable_identity": ["S02"],
        },
    }
    shortcuts = _citable_memory_shortcuts(materials, boundaries)
    by_alias = {s["alias"]: s for s in shortcuts}
    assert by_alias["S01"]["subject_ref"] == "user:geoff"
    assert str(by_alias["S01"]["preview"]).startswith("【对方本人自述】")
    assert by_alias["S02"]["subject_ref"] == "agent:companion"
    assert str(by_alias["S02"]["preview"]).startswith("【我本人信息】")


def test_settings_supports_nl_first_and_typing_hard_hold_flags() -> None:
    s = Settings(
        WORLD_V2_NL_FIRST_INBOUND_ENABLED=True,
        QQ_C2C_TYPING_HARD_HOLD_ENABLED=False,
    )
    assert s.world_v2_nl_first_inbound_enabled is True
    assert s.qq_c2c_typing_hard_hold_enabled is False


class _NlFirstEndToEndHTTP:
    def __init__(self, *, reject_first_as_ungrounded: bool = False) -> None:
        self.reject_first_as_ungrounded = reject_first_as_ungrounded
        self.pass1_requests: list[dict] = []
        self.pass2_requests: list[dict] = []
        self.review_requests: list[dict] = []

    async def __call__(self, request):
        import httpx
        from jsonschema import Draft202012Validator
        from test_world_stimulus_life_intent import _http_result

        body = json.loads(request.content)
        # GroundedVisibleReviewer v5 call
        if body.get("tool_choice", {}).get("function", {}).get("name", "").startswith("review_grounded"):
            self.review_requests.append(body)
            value = json.loads(body["messages"][1]["content"])
            response = {
                "beat_decisions": [
                    {
                        "beat_index": b["beat_index"],
                        "segments": [
                            {"text": b["text"], "rationale": "当前回应", "assessment": {"kind": "non_record"}}
                        ],
                        "review_complete": True,
                    }
                    for b in value["visible_beats"]
                ]
            }
            Draft202012Validator(body["tools"][0]["function"]["parameters"]).validate(response)
            return _http_result(body, response)

        # Pass 2 zero-temp JSON extractor call
        if body.get("response_format", {}).get("type") == "json_object":
            self.pass2_requests.append(body)
            assert body["temperature"] == 0.0
            if self.reject_first_as_ungrounded and len(self.pass2_requests) == 1:
                out_obj = {
                    "world_claims": [],
                    "ungrounded_claims": ["拿热包子暖手（当前记录未记载）"],
                }
            else:
                out_obj = {"world_claims": [], "ungrounded_claims": []}
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(out_obj, ensure_ascii=False),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 300, "completion_tokens": 30, "total_tokens": 330},
                },
            )

        # Pass 1 pure natural-language character call (NO tools, NO json_object)
        self.pass1_requests.append(body)
        assert "tools" not in body
        assert "response_format" not in body
        assert body["temperature"] == 1.3
        assert len(body["messages"]) == 2
        assert body["messages"][0]["content"].startswith("character-inbound-prompt.14-nl-first\n")

        if self.reject_first_as_ungrounded and len(self.pass1_requests) == 1:
            nl_text = (
                "【第一反应】\n刚看到他消息。\n"
                "【水下心思】\n随便搭一句。\n"
                "【QQ发出】\n我还在这儿拿热包子暖手呢"
            )
        else:
            nl_text = (
                "【第一反应】\n刚瘫床上手机就震了。\n"
                "【水下心思】\n先随口接两句，不急着倒苦水。\n"
                "【QQ发出】\n瘫着刷手机呢\n[表情:qq-face:179]（随手贴个表情）"
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": nl_text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 600, "completion_tokens": 80, "total_tokens": 680},
            },
        )


async def _run_nl_first_e2e(tmp_path, monkeypatch, handler: _NlFirstEndToEndHTTP):
    from dataclasses import replace
    import httpx
    from companion_daemon.llm import DeepSeekChatModel
    from companion_daemon.world_v2.character_interior.inbound_author import _InboundCharacterAuthor
    from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
    from companion_daemon.world_v2.longitudinal_journey import CaptureDelivery, JourneyClock
    from companion_daemon.world_v2.qq_c2c_transport import QQC2CPlatformTransport
    from companion_daemon.world_v2.visible_independent_review_configuration import GroundedVisibleReviewer
    from test_production_turn_application import NOW, _config, _Identities, _Router
    from test_whole_candidate_author import _inbound
    from world_v2_application import (
        build_sqlite_world_v2_test_application,
        compose_fixture_character_interior,
    )

    monkeypatch.setenv("COMPANION_DISABLE_DEBUG_USAGE_LEDGER", "1")
    models = [
        DeepSeekChatModel(
            "offline-fixture",
            "https://fixture.invalid",
            "deepseek-chat",
            thinking_enabled=False,
            transport=httpx.MockTransport(handler),
        )
        for _ in range(2)
    ]
    capabilities = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(
        update={"private_turn_state_mode": "required"}
    )
    author = _InboundCharacterAuthor(
        flash_model=models[0],
        temperature=1.3,
        expression_capabilities=capabilities,
        require_explicit_authored_decision_fields=True,
        whole_candidate_mode=True,
        atomic_tool_envelope_version="slim4",
        visible_source_review_model=GroundedVisibleReviewer(source_model=models[1]),
        visible_source_review_version="25",
        inbound_context_window=True,
        nl_first_inbound=True,
    )
    clock = JourneyClock(NOW)
    capture = CaptureDelivery(clock)
    transport = QQC2CPlatformTransport(
        delivery=capture,
        recipients_by_target={"user:user.1": "isolated-capture"},
        now=clock.now,
    )
    app = build_sqlite_world_v2_test_application(
        path=tmp_path / "nl-first-e2e.sqlite",
        config=replace(
            _config(),
            expression_capabilities=capabilities,
            expression_episode_mode="off",
            expression_action_kinds=capabilities.action_kinds,
            visible_source_review_required=True,
        ),
        identities=_Identities(),
        router=_Router(),
        character_interior=compose_fixture_character_interior(inbound_author=author),
        transport=transport,
        now=NOW,
    )
    try:
        outcome = await app.respond(_inbound())
        for _ in range(2):
            assert (await app.drain_actions_once()).status == "settled"
        evidence = app.export_replay_evidence()
        return outcome, evidence, capture, app
    finally:
        app.close()
        for m in models:
            await m.aclose()


@pytest.mark.asyncio
async def test_nl_first_full_http_acceptance_replay_and_audit(tmp_path, monkeypatch) -> None:
    from companion_daemon.world_v2.visible_source_runtime import verify_recorded_candidate

    handler = _NlFirstEndToEndHTTP(reject_first_as_ungrounded=False)
    outcome, evidence, capture, _ = await _run_nl_first_e2e(tmp_path, monkeypatch, handler)
    assert outcome.status == "action_authorized"
    assert len(handler.pass1_requests) == 1
    assert len(handler.pass2_requests) == 1
    assert len(handler.review_requests) == 1
    assert [r["kind"] for r in capture.records] == ["text", "sticker"]
    assert capture.records[0]["text"] == "瘫着刷手机呢"
    assert capture.records[1]["text"] == "qq-face:179"
    assert evidence.projection.semantic_hash == evidence.replay.semantic_hash
    proposal = next(p for p in evidence.projection.proposal_audits if p.proposal_kind == "decision")
    assert verify_recorded_candidate(
        audit=proposal, model_result_audits=evidence.projection.model_result_audits
    )


@pytest.mark.asyncio
async def test_nl_first_ungrounded_claim_triggers_same_role_constrained_reselection(
    tmp_path, monkeypatch
) -> None:
    handler = _NlFirstEndToEndHTTP(reject_first_as_ungrounded=True)
    outcome, evidence, capture, _ = await _run_nl_first_e2e(tmp_path, monkeypatch, handler)
    assert outcome.status == "action_authorized"
    assert len(handler.pass1_requests) == 2, "ungrounded claim must trigger 1 same-role reselection"
    assert len(handler.pass2_requests) == 2
    second_user = json.loads(handler.pass1_requests[1]["messages"][1]["content"])
    assert "role_result_correction" in second_user
    assert "热包子" in second_user["role_result_correction"]["instruction"]
    assert [r["kind"] for r in capture.records] == ["text", "sticker"]
    assert capture.records[0]["text"] == "瘫着刷手机呢"
    assert evidence.projection.semantic_hash == evidence.replay.semantic_hash


@pytest.mark.asyncio
async def test_drain_inbound_state_settlement_skips_already_resolved_affect_episode(monkeypatch) -> None:
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import companion_daemon.world_v2.runtime as runtime_mod
    from companion_daemon.world_v2.proposal_envelope import (
        CanonicalTypedPayload,
        DecisionProposal,
        TypedChange,
    )
    from companion_daemon.world_v2.runtime import WorldRuntime
    from companion_daemon.world_v2.schemas import Observation

    now = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)
    obs = Observation(
        schema_version="world-v2.1",
        world_id="world:test",
        logical_time=now,
        created_at=now,
        trace_id="trace:1",
        causation_id="cause:1",
        correlation_id="corr:1",
        source="qq",
        source_event_id="ext:1",
        actor="user:geoff",
        observation_id="obs:1",
        channel="qq",
        payload_ref="payload:obs:1",
        payload_hash="a" * 64,
        received_at=now,
    )
    appraisal_change = TypedChange(
        change_id="change:appraisal:1",
        kind="appraisal_transition",
        target_id="appraisal:1",
        transition="activate",
        evidence_refs=("obs:1",),
        payload=CanonicalTypedPayload.from_value(
            payload_schema="appraisal_transition.v1",
            value={
                "appraisal_id": "appraisal:1",
                "attribution": "unknown",
                "confidence": 5200,
                "expiry": None,
                "meaning_candidates": [{"confidence": 5200, "meaning": "想开了"}],
                "severity": 5000,
            },
        ),
    )
    affect_change = TypedChange(
        change_id="change:affect:1",
        kind="affect_transition",
        target_id="affect:ep:1",
        transition="resolve",
        evidence_refs=("obs:1",),
        payload=CanonicalTypedPayload.from_value(
            payload_schema="affect_transition.v1",
            value={
                "appraisal_change_refs": ["change:appraisal:1"],
                "episode_id": "affect:ep:1",
                "resolution_summary": "劲儿散下去了，照常过日子。",
            },
        ),
    )
    proposal = DecisionProposal.model_construct(
        proposal_id="proposal:expression:resolved-test",
        evaluated_world_revision=10,
        trigger_ref="event:obs:1",
        affect_decision="propose",
        timing_choice="silent",
        proposed_changes=(appraisal_change, affect_change),
        action_intents=(),
    )
    audit = SimpleNamespace(
        proposal_id=proposal.proposal_id,
        proposal_kind="decision",
        evaluated_world_revision=10,
        trigger_ref="event:obs:1",
        event_ref="event:proposal:1",
    )
    monkeypatch.setattr(runtime_mod, "decode_recorded_proposal", lambda _selected: proposal)

    def _make_runtime(episode_status: str) -> tuple[WorldRuntime, list[str]]:
        rt = WorldRuntime.__new__(WorldRuntime)
        rt._chat_life_intent = None
        rt._appraisal_worker = object()
        rt._immediate_emotion_worker = object()
        rt._lock = asyncio.Lock()
        rt._world_id = "world:test"
        settled_calls: list[str] = []

        projection = SimpleNamespace(
            world_revision=10,
            ledger_sequence=10,
            acceptance_decisions=(),
            proposal_audits=(audit,),
            trigger_processes=(),
            appraisals=(SimpleNamespace(origin=SimpleNamespace(change_id="change:appraisal:1")),),
            affect_episodes=(
                SimpleNamespace(
                    episode_id="affect:ep:1",
                    status=episode_status,
                    components=(),
                ),
            ),
            relationship_signals=(),
            plans=(),
            expression_plans=(),
        )

        async def _project_for_write():
            return projection

        async def _lookup_event_commit(event_ref: str):
            if event_ref == "event:obs:1":
                return (
                    SimpleNamespace(
                        event_type="ObservationRecorded",
                        payload_json=obs.model_dump_json(),
                        event_id="event:obs:1",
                    ),
                    SimpleNamespace(world_revision=9, deliberation_revision=0, ledger_sequence=9),
                )
            if event_ref == "event:proposal:1":
                return (
                    SimpleNamespace(event_type="ProposalRecorded", event_id="event:proposal:1"),
                    SimpleNamespace(world_revision=10, deliberation_revision=1, ledger_sequence=10),
                )
            return None

        async def _settle_unified_inbound_state(**kwargs):
            settled_calls.append(kwargs["proposal_id"])
            return ()

        rt._project_for_write = _project_for_write
        rt._lookup_event_commit = _lookup_event_commit
        rt._plan_response_complete = lambda _proj, _pid, _shape: True
        rt._settle_unified_inbound_state = _settle_unified_inbound_state
        return rt, settled_calls

    # 1. Resolved episode MUST be skipped without re-invoking settlement worker.
    rt_resolved, calls_resolved = _make_runtime("resolved")
    assert await rt_resolved._drain_inbound_state_settlement_once() is None
    assert calls_resolved == []

    # 2. Still-active episode MUST still invoke settlement worker.
    rt_active, calls_active = _make_runtime("active")
    await rt_active._drain_inbound_state_settlement_once()
    assert calls_active == [proposal.proposal_id]


def test_current_inner_moment_prioritizes_physical_environment_before_ambient_occurrence() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    pkt = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-19T10:12:00Z"},
            "materials": {
                "lived_moment": {
                    "current_moment": (
                        "此刻身边正发生：从宿舍楼到食堂方向的小路上文学社支了张折叠桌；"
                        "眼前环境余光：校内宿舍起居空间，11月19日周四"
                    )
                }
            },
        },
        "current_trigger_message": {"text": "你在吃什么"},
    }
    after = bounded_inbound_context(pkt)
    cim = after["current_trigger_message"]["current_inner_moment"]
    assert cim.index("眼前环境余光：") < cim.index("此刻身边正发生：")


def test_nl_first_wire_splits_inline_poke_and_strips_subjective_or_uncapsuled_claims() -> None:
    raw = (
        "【第一反应】\n刚看到消息。\n"
        "【水下心思】\n顺口回一句。\n"
        "【QQ发出】\n[戳一戳]你得等我打完呀\n"
    )
    parsed = parse_nl_first_response(
        raw,
        packet={},
        recall_available=False,
        media_request_available=False,
    )
    assert parsed.messages == ({"poke": True}, "你得等我打完呀")

    from companion_daemon.world_v2.character_interior.nl_first_wire import _sanitize_world_claims

    pkt = {
        "expression_hard_boundaries": {
            "world_claim_source_refs": {"current_world": ["S01"]},
            "source_ref_aliases": {"S01": "exp:1", "S99": "event:character-media-candidate:bad"},
        }
    }
    cleaned = _sanitize_world_claims(
        [
            {"claim_text": "主观感觉", "scope": "subjective_or_hypothetical", "source_refs": []},
            {"claim_text": "未封箱引用", "scope": "current_world", "source_refs": ["S99"]},
            {"claim_text": "真实记录", "scope": "current_world", "source_refs": ["S01"]},
        ],
        pkt,
    )
    assert cleaned == [{"claim_text": "真实记录", "scope": "current_world", "source_refs": ["S01"]}]
