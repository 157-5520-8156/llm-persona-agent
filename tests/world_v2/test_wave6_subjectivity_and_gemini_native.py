"""Wave 6 unit tests: protocol slimming, audit parity, proactive fuel, OpenRouter cache_control, and GeminiNativeCharacterChatModel."""
from __future__ import annotations

import json
import httpx
import pytest

from companion_daemon.llm import (
    GeminiNativeCharacterChatModel,
    OpenRouterCharacterChatModel,
    provider_invocation_request_hash,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    _compact_sampling_context,
)
from companion_daemon.world_v2.visible_source_author_request import (
    prepare_visible_source_author_request,
    verify_visible_source_author_request,
)


def test_wave6_slim_prompt_removes_self_censorship_and_keeps_20y_river():
    river = "二十年自传体记忆长河（完整保留测试内容）"
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction=river,
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert river in prompt
    assert "留白不倒光底牌" not in prompt
    assert "心底的分量远厚于说出口的话" not in prompt
    assert "private-cognition-scope.1" not in prompt
    assert "afterthought" in prompt
    assert "允许配自然气泡一起发，也允许随手纯发图" in prompt
    assert "不改换主客体归属" in prompt


def test_wave6_compact_slim4_strips_plumbing_and_audit_uses_identity_extras():
    pkt = {
        "expression_capabilities": {
            "profile_id": "expression:qq-napcat.1",
            "private_turn_state_mode": "required",
            "modalities": ["text", "sticker"],
            "sticker_options": [
                {"option_id": "meme:cat_peek", "label": "猫猫探头[画面:折耳小猫从墙角探出脑袋观察]"}
            ],
        },
        "personal_action_evidence": {
            "contract": "personal-attempt-result-index.2",
            "instruction": "冗长官话说明书",
            "results": [{"source_ref": "event:act:1", "result_text": "刚把桌子收拾干净"}],
            "plans": [{"plan_id": "p1", "status": "active"}],
        },
        "plan_management": {
            "contract": "world-plan-management.1",
            "operations": ["continue", "revise", "end"],
            "plans": [
                {
                    "plan_id": "p1",
                    "status": "active",
                    "entity_revision": 2,
                    "intention": "下午去上课",
                    "scheduled_window": {
                        "opens_at": "2026-11-24T04:05:57Z",
                        "closes_at": "2026-11-24T05:05:57Z",
                    },
                }
            ],
        },
        "appraisal_affect_hard_boundaries": {
            "update_scope": "Choose one offered episode_id...",
            "active_affect_heads": [
                {
                    "episode_id": "ep:1",
                    "episode_source_ref": "ep:1",
                    "entity_revision": 3,
                    "origin_event_ref": "ev:0",
                    "components": [
                        {
                            "component_id": "comp:1",
                            "dimension": "hurt",
                            "current_intensity_bp": 6400,
                            "minimum_target_intensity_bp": 500,
                            "source_cluster_ref": "cl:1",
                        }
                    ],
                }
            ],
        },
        "context_window": {
            "citable_memory_shortcuts": [
                {"alias": "S1", "scopes": ["counterpart_history"], "preview": "【对方说过】嗯哼嗯哼"},
                {"alias": "S2", "scopes": ["counterpart_history"], "preview": "【对方本人自述】成都理工软件工程大四"},
            ]
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S1": "event:dlg:1", "S2": "event:fact:2"},
            "world_claim_source_refs": {"counterpart_history": ["S1", "S2"]},
            "biographical_coordinate_authority": [{"source_ref": "S3", "field_path": "/age", "value": 21}],
        },
    }
    compacted = compact_slim4_inbound_wire(pkt)
    assert "expression_hard_boundaries" not in compacted
    assert compacted["expression_capabilities"]["sticker_options"] == {"meme:cat_peek": "猫猫探头"}
    assert "profile_id" not in compacted["expression_capabilities"]
    assert compacted["personal_action_evidence"] == {"results": [{"source_ref": "event:act:1", "result_text": "刚把桌子收拾干净"}]}
    assert compacted["plan_management"] == {"plans": [{"plan_id": "p1", "status": "active", "intention": "下午去上课", "window": "04:05-05:05"}]}
    assert "update_scope" not in compacted["appraisal_affect_hard_boundaries"]
    assert compacted["appraisal_affect_hard_boundaries"]["active_affect_heads"][0]["episode_id"] == "ep:1"
    assert compacted["context_window"]["citable_memory_shortcuts"] == ["[S2 counterpart_history] 【对方本人自述】成都理工软件工程大四"]

    # Audit verification still recovers exact source_ref_aliases via identity_extras
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))},
    ]
    extras = {"source_ref_aliases": {"S1": "event:dlg:1", "S2": "event:fact:2"}}
    req_hash = provider_invocation_request_hash(
        messages=msgs, temperature=0.9, tools=None, tool_choice=None, identity_extras=extras
    )
    raw = prepare_visible_source_author_request(
        messages=msgs,
        temperature=0.9,
        tools=None,
        tool_choice=None,
        identity_extras=extras,
        expected_request_hash=req_hash,
    )
    verified = verify_visible_source_author_request(raw, expected_request_hash=req_hash)
    assert verified == {"S1": "event:dlg:1", "S2": "event:fact:2"}


def test_wave6_proactive_sampling_surfaces_affect_unresolved_and_standalone_photo():
    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials={
            "affect": [
                {"components": [{"dimension": "hurt", "intensity_bp": 7600}, {"dimension": "anxiety", "intensity_bp": 6200}]}
            ],
            "unresolved": [{"summary": "考试周前周末被社团直接排满盯场"}],
            "photos_i_shared": [
                {
                    "photo_about": "刚拍的操场晚霞",
                    "shared_at": "2026-11-24T14:05:00+08:00",
                    "he_spoke_after": False,
                }
            ],
            "recent_dialogue": [],
        },
        inner_continuity_narrative="刚开完会有点委屈",
        core_life_atlas={},
        logical_time_iso="2026-11-24T14:10:00+08:00",
    )
    assert ctx["active_affect"] == ["hurt(7600bp)", "anxiety(6200bp)"]
    assert ctx["unresolved_worries"] == ["考试周前周末被社团直接排满盯场"]
    assert "操场晚霞" in str(ctx["just_shared_photo_standalone"])
    assert "「" not in str(ctx["just_shared_photo_standalone"])


def test_wave6_openrouter_adds_explicit_cache_control_for_gemini():
    model = OpenRouterCharacterChatModel(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        model="google/gemini-3.8-flash",
    )
    long_sys = "二十年记忆" * 1000
    payload = model.request_payload(
        [{"role": "system", "content": long_sys}, {"role": "user", "content": "hi"}],
        temperature=0.9,
        json_object=True,
    )
    sys_msg = payload["messages"][0]
    assert isinstance(sys_msg["content"], list)
    assert sys_msg["content"][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_wave6_gemini_native_explicit_cache_lifecycle_and_usage():
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((request.url.path, body))
        if request.url.path == "/v1beta/cachedContents":
            return httpx.Response(
                200,
                json={"name": "cachedContents/test-handle-1", "usageMetadata": {"totalTokenCount": 9000}},
            )
        assert request.url.path == "/v1beta/models/gemini-3.8-flash:generateContent"
        assert request.headers.get("x-goog-api-key") == "test-gem-key"
        assert body.get("cachedContent") == "cachedContents/test-handle-1"
        assert "systemInstruction" not in body
        assert body["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "internal thought"},
                                {"text": '{"my_state":"还行","my_stance":"随便回","messages":["在呢"],"world_claims":[]}'},
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 12000,
                    "candidatesTokenCount": 40,
                    "thoughtsTokenCount": 15,
                    "cachedContentTokenCount": 9000,
                    "totalTokenCount": 12055,
                },
            },
        )

    observed = []
    transport = httpx.MockTransport(handler)
    model = GeminiNativeCharacterChatModel(
        api_key="test-gem-key",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        transport=transport,
        usage_observer=observed.append,
    )
    try:
        long_sys = "二十年记忆长河" * 900
        tool = {
            "type": "function",
            "function": {
                "name": "character_inbound_initial_slim4",
                "parameters": {
                    "type": "object",
                    "properties": {"result_kind": {"type": "string"}, "payload_json": {"type": "string"}},
                    "required": ["result_kind", "payload_json"],
                },
            },
        }
        out1, prov1 = await model.complete_json_with_usage(
            [{"role": "system", "content": long_sys}, {"role": "user", "content": "turn1"}],
            temperature=0.95,
            tools=[tool],
            tool_choice={"type": "function", "function": {"name": "character_inbound_initial_slim4"}},
        )
        out2, _ = await model.complete_json_with_usage(
            [{"role": "system", "content": long_sys}, {"role": "user", "content": "turn2"}],
            temperature=0.95,
            tools=[tool],
            tool_choice={"type": "function", "function": {"name": "character_inbound_initial_slim4"}},
        )
        # cachedContents created ONLY ONCE across two consecutive turns!
        assert [c[0] for c in calls] == [
            "/v1beta/cachedContents",
            "/v1beta/models/gemini-3.8-flash:generateContent",
            "/v1beta/models/gemini-3.8-flash:generateContent",
        ]
        wrapped = json.loads(out1)
        assert wrapped["result_kind"] == "decision"
        assert json.loads(wrapped["payload_json"])["messages"] == ["在呢"]
        assert json.loads(out2)["result_kind"] == "decision"
        assert prov1["input_tokens"] == 12000
        assert prov1["thinking_tokens"] == 15
        assert len(observed) == 2
        assert observed[0].cache_hit_tokens == 9000
        assert observed[0].prompt_tokens == 12000
        assert observed[0].reasoning_tokens == 15
        from companion_daemon.usage_metrics import estimate_provider_request_reserve_cny
        req_payload = model.request_payload(
            [{"role": "system", "content": long_sys}, {"role": "user", "content": "turn1"}],
            temperature=0.95,
            json_object=True,
        )
        reserve = estimate_provider_request_reserve_cny(
            request_payload=req_payload,
            fallback_model=model.model,
        )
        assert reserve > 0
    finally:
        await model.aclose()
