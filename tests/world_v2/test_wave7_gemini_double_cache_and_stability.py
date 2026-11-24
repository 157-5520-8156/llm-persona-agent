"""Wave 7 unit tests: double-layer Gemini explicit caching, transport-only structured_role
slimming, HTTP 400 prevention, sticker consecutive-turn cooldown, perception timeout,
interaction_fact lease renewal, external perception headline dedup, and SQLiteRecallIndex fast-path.
"""
from __future__ import annotations

import json
import httpx
import pytest

from companion_daemon.llm import (
    GeminiNativeCharacterChatModel,
    OpenRouterCharacterChatModel,
    _compact_gemini_structured_user_text,
    _estimate_gemini_tokens,
    _split_gemini_user_cache_prefix,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.external_world_perception.attention import (
    _cross_source_identity_match_sql,
)


@pytest.mark.asyncio
async def test_wave7_gemini_double_layer_cache_reused_across_inbound_pass1_pass2_and_turn2():
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.method == "POST" and request.url.path == "/v1beta/cachedContents":
            assert "systemInstruction" in body
            assert "contents" in body and len(body["contents"]) == 1
            return httpx.Response(
                200,
                json={"name": "cachedContents/double-inb-1", "usageMetadata": {"totalTokenCount": 18500}},
            )
        assert request.url.path == "/v1beta/models/gemini-3.8-flash:generateContent"
        assert body.get("cachedContent") == "cachedContents/double-inb-1"
        assert "systemInstruction" not in body
        # Volatile tail MUST NOT repeat the cached stable prefix
        sent_text = "".join(p.get("text", "") for c in body["contents"] for p in c["parts"])
        assert '"expression_capabilities"' not in sent_text
        assert '"automatic_prefetch"' in sent_text
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"my_state":"还行","my_stance":"随便回","messages":["在呢"],"world_claims":[]}'}]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 21000,
                    "candidatesTokenCount": 40,
                    "cachedContentTokenCount": 18500,
                    "totalTokenCount": 21040,
                },
            },
        )

    transport = httpx.MockTransport(handler)
    model = GeminiNativeCharacterChatModel(
        api_key="test-gem-key",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        transport=transport,
    )
    try:
        sys_prompt = "二十年自传体记忆长河。" * 600
        stable_block = "长期记忆理解与关系摘要。" * 300
        turn1_base = json.dumps(
            {
                "expression_capabilities": {"modalities": ["text", "sticker"], "sticker_options": {"meme:cat": "猫猫"}},
                "inner_life_snapshot": {
                    "materials": {
                        "stable_self": stable_block,
                        "automatic_prefetch": {"items": [{"text": "t1 prefetch"}]},
                        "recent_dialogue": [{"speaker": "counterpart", "text": "t1 msg"}],
                    }
                },
                "current_trigger_message": {"text": "t1 msg"},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        turn2_base = json.dumps(
            {
                "expression_capabilities": {"modalities": ["text", "sticker"], "sticker_options": {"meme:cat": "猫猫"}},
                "inner_life_snapshot": {
                    "materials": {
                        "stable_self": stable_block,
                        "automatic_prefetch": {"items": [{"text": "t2 different prefetch"}]},
                        "recent_dialogue": [{"speaker": "counterpart", "text": "t2 msg"}],
                    }
                },
                "current_trigger_message": {"text": "t2 msg"},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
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
        # Turn 1 Pass 1 (tool_choice=auto + trailing override)
        await model.complete_json_with_usage(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": turn1_base[:-1] + ',"pre_utterance_flash_request":"flash"}'},
                {"role": "user", "content": "override"},
            ],
            temperature=0.95,
            tools=[tool],
            tool_choice="auto",
        )
        # Turn 1 Pass 2
        await model.complete_json_with_usage(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": turn1_base[:-1] + ',"momentary_flash":"笑一下"}'},
            ],
            temperature=0.95,
            tools=[tool],
            tool_choice={"type": "function", "function": {"name": "character_inbound_initial_slim4"}},
        )
        # Turn 2 Pass 2 (different prefetch & dialogue, same stable prefix!)
        await model.complete_json_with_usage(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": turn2_base[:-1] + ',"momentary_flash":"继续聊"}'},
            ],
            temperature=0.95,
            tools=[tool],
            tool_choice={"type": "function", "function": {"name": "character_inbound_initial_slim4"}},
        )
        # cachedContents created ONLY ONCE across all 3 calls!
        create_calls = [c for c in calls if c[1] == "/v1beta/cachedContents"]
        assert len(create_calls) == 1
        assert len([c for c in calls if c[1].endswith(":generateContent")]) == 3
    finally:
        await model.aclose()


@pytest.mark.asyncio
async def test_wave7_gemini_structured_role_slimming_volatile_schema_tail_and_reuse():
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/v1beta/cachedContents":
            return httpx.Response(
                200,
                json={"name": "cachedContents/wsa-shared-1", "usageMetadata": {"totalTokenCount": 7500}},
            )
        assert body.get("cachedContent") == "cachedContents/wsa-shared-1"
        sent = "".join(p.get("text", "") for c in body["contents"] for p in c["parts"])
        # Volatile tool schema placed in trailing user content, not systemInstruction!
        assert "single-schema-json-object-request.1" in sent
        assert "purpose_contract" not in sent
        assert "source_inventory" not in sent
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"status":"no_change"}'}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 14000, "candidatesTokenCount": 20, "cachedContentTokenCount": 7500},
            },
        )

    transport = httpx.MockTransport(handler)
    model = GeminiNativeCharacterChatModel(
        api_key="test-gem-key",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        transport=transport,
    )
    try:
        stable_mem = "沈知栀长期稳定的记忆、书店日常、室友周祺与社团经历。" * 240
        raw_bounds = [
            {
                "dimension": f"dim_{i}",
                "minimum_target_intensity_bp": 500,
                "installed_decay_floor_bp": 300,
                "installed_residue_bp": 500,
            }
            for i in range(14)
        ]

        def make_wsa_user(ev_text: str, trig_id: str) -> str:
            ev = {"text": ev_text, "accepted_change_hash": "a" * 64, "immutable_hash": "b" * 64}
            return json.dumps(
                {
                    "configured_character_disposition": {"name": "沈知栀", "notes": "自然真实"},
                    "eight_facets": ["a", "b"],
                    "lived_evidence_scope": "boilerplate",
                    "reflection_scope": "第一人称真实主观感受",
                    "purpose_contract": {"huge_duplicate_schema": "x" * 2000},
                    "background_context_profile": {"material_keys": ["a", "b"] * 20},
                    "purpose_instruction": "评估刚才发生的事件",
                    "context_reading": "boilerplate",
                    "inner_life_snapshot": {
                        "faculties": {"f1": "x" * 300},
                        "source_inventory": [{"id": f"s{i}", "hash": "c" * 64} for i in range(20)],
                        "materials": {
                            "stable_self": stable_mem,
                            "world_planning": {"title": "本周计划"},
                            "affect": [
                                {
                                    "episode_id": "ep:1",
                                    "components": [
                                        {
                                            "dimension": "calm",
                                            "decay_profile": {"config_digest": "d" * 64},
                                            "appraisal_refs": [None, None],
                                        }
                                    ],
                                }
                            ],
                        },
                    },
                    "wire_contract": {"allowed_statuses": ["no_change", "transition"]},
                    "citeable_sources": [{"token": "s0", "ref": "@r:0"}],
                    "capability_manifest": {
                        "payload_hash": "e" * 64,
                        "payload": {
                            "source_event": ev,
                            "source_events": [ev],
                            "affect_target_lower_bounds": raw_bounds,
                        },
                    },
                    "inner_turn": {"trigger_ref": trig_id},
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )

        u1 = make_wsa_user("草稿顺了两条", "trig:1")
        u2 = make_wsa_user("洗漱泡脚准备睡了", "trig:2")
        slim1 = _compact_gemini_structured_user_text(u1)
        assert len(slim1) < len(u1) * 0.65
        assert "草稿顺了两条" in slim1
        assert "沈知栀" in slim1
        assert "a" * 64 not in slim1
        assert "decay_profile" not in slim1
        assert '"source_events"' not in slim1

        # Volatile tool schemas differ between call 1 and call 2 (@r:0..25 vs @r:0..26)
        def make_tool(n_refs: int) -> dict:
            refs = [f"@r:{i}" for i in range(n_refs)]
            return {
                "type": "function",
                "function": {
                    "name": "character_role_world_stimulus_appraisal",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "status": {"type": "string"},
                            "attended_source_refs": {
                                "anyOf": [
                                    {"type": "array", "items": {"type": "string", "enum": refs}},
                                    {"type": "array", "items": {"type": "string", "enum": refs}},
                                ]
                            },
                        },
                    },
                },
            }

        sys_small = "你是沈知栀的内心评估模块。" * 20
        await model.complete_json_with_usage(
            [{"role": "system", "content": sys_small}, {"role": "user", "content": u1}],
            temperature=0.8,
            tools=[make_tool(25)],
            tool_choice={"type": "function", "function": {"name": "character_role_world_stimulus_appraisal"}},
        )
        await model.complete_json_with_usage(
            [{"role": "system", "content": sys_small}, {"role": "user", "content": u2}],
            temperature=0.8,
            tools=[make_tool(26)],
            tool_choice={"type": "function", "function": {"name": "character_role_world_stimulus_appraisal"}},
        )
        # Both WSA calls share ONE single cachedContents handle even with different volatile schemas!
        assert len([c for c in calls if c[1] == "/v1beta/cachedContents"]) == 1
        assert len([c for c in calls if c[1].endswith(":generateContent")]) == 2
    finally:
        await model.aclose()


@pytest.mark.asyncio
async def test_wave7_gemini_skips_under_threshold_cache_and_negative_caches_400():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/v1beta/cachedContents":
            return httpx.Response(400, json={"error": {"code": 400, "message": "too small"}})
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok":true}'}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 10},
            },
        )

    transport = httpx.MockTransport(handler)
    model = GeminiNativeCharacterChatModel(
        api_key="test-gem-key",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        transport=transport,
    )
    try:
        # 1) Small ASCII-heavy prompt (~1,800 est tokens < 4,200) must NOT even hit /v1beta/cachedContents
        small_sys = '{"schema":"' + ("a" * 5000) + '"}'
        assert _estimate_gemini_tokens(small_sys) < 4_200
        await model.complete_json_with_usage(
            [{"role": "system", "content": small_sys}, {"role": "user", "content": "hi"}],
            temperature=0.7,
        )
        assert "/v1beta/cachedContents" not in calls

        # 2) Borderline prompt that triggers HTTP 400 must be negative-cached on 2nd call
        big_sys = "测试系统提示词" * 1000
        assert _estimate_gemini_tokens(big_sys) >= 4_200
        await model.complete_json_with_usage(
            [{"role": "system", "content": big_sys}, {"role": "user", "content": "turn1"}],
            temperature=0.7,
        )
        await model.complete_json_with_usage(
            [{"role": "system", "content": big_sys}, {"role": "user", "content": "turn2"}],
            temperature=0.7,
        )
        assert calls.count("/v1beta/cachedContents") == 1
    finally:
        await model.aclose()


def test_wave7_sticker_consecutive_turn_cooldown_in_volatile_tail():
    base_caps = {"modalities": ["text", "sticker"], "sticker_options": {"meme:cat_bonk": "猫猫敲头"}}
    # 2 consecutive companion turns with stickers + normal text from counterpart -> inject cooldown note
    pkt_snowball = {
        "expression_capabilities": base_caps,
        "current_trigger_message": {
            "text": "那算了不打扰你了",
            "live_chat_window": [
                "对方：那你要我吗",
                "我：[发了个表情包：猫猫敲头]",
                "我：想得美",
                "对方：看看吱吱",
                "我：[发了个表情包：猫猫打脸]",
                "我：不给看",
                "对方：那算了不打扰你了",
            ],
        },
    }
    out_snowball = compact_slim4_inbound_wire(pkt_snowball)
    assert "sticker_rhythm_note" in out_snowball["current_trigger_message"]
    assert "连续两轮发了表情包" in str(out_snowball["current_trigger_message"]["sticker_rhythm_note"])
    # Stable prefix expression_capabilities untouched!
    assert out_snowball["expression_capabilities"]["sticker_options"] == {"meme:cat_bonk": "猫猫敲头"}

    # Only 1 trailing companion sticker turn -> NO cooldown note
    pkt_single = {
        "expression_capabilities": base_caps,
        "current_trigger_message": {
            "text": "看看吱吱",
            "live_chat_window": [
                "我：少给自己加戏",
                "对方：那你要我吗",
                "我：[发了个表情包：猫猫敲头]",
                "我：想得美",
                "对方：看看吱吱",
            ],
        },
    }
    out_single = compact_slim4_inbound_wire(pkt_single)
    assert "sticker_rhythm_note" not in out_single["current_trigger_message"]

    # Counterpart sent an image/sticker (斗图) -> NO cooldown note even after 2 companion stickers
    pkt_battle = {
        "expression_capabilities": base_caps,
        "current_trigger_message": {
            "text": "[发了个表情包：赌气小猪]",
            "live_chat_window": pkt_snowball["current_trigger_message"]["live_chat_window"],
        },
    }
    out_battle = compact_slim4_inbound_wire(pkt_battle)
    assert "sticker_rhythm_note" not in out_battle["current_trigger_message"]


def test_wave7_external_perception_headline_dedup_sql():
    sql = _cross_source_identity_match_sql("exposed_revision")
    assert "$.headline" in sql
    assert "LENGTH(TRIM(" in sql


def test_wave7_activity_source_rule_stays_in_volatile_tail_no_cache_drift():
    stable_body = "沈知栀长期稳定背景与过往记忆摘要。" * 240

    def _render_user(rule_text: str) -> str:
        pkt = {
            "lived_evidence_scope": "stable-scope",
            "expression_capabilities": {"modalities": ["text", "sticker"]},
            "activity_source_rule": rule_text,
            "inner_life_snapshot": {
                "materials": {
                    "stable_self": stable_body,
                    "automatic_prefetch": {"items": [{"text": "turn prefetch"}]},
                    "recent_dialogue": [{"speaker": "counterpart", "text": "hello"}],
                }
            },
            "current_trigger_message": {"text": "hello"},
        }
        ordered = cache_ordered_inbound_material(pkt)
        tailed = dialogue_tail_inbound_material(ordered)
        keys = list(tailed.keys())
        assert keys.index("activity_source_rule") > keys.index("inner_life_snapshot")
        return json.dumps(tailed, ensure_ascii=False, separators=(",", ":"))

    u_without_ended = _render_user("No exact current-activity source is listed here.")
    u_with_ended = _render_user(
        "Recently ended activities prove only that the lifecycle ended; "
        "No exact current-activity source is listed here."
    )
    prefix_a, _tail_a = _split_gemini_user_cache_prefix(u_without_ended)
    prefix_b, _tail_b = _split_gemini_user_cache_prefix(u_with_ended)
    assert prefix_a and prefix_a == prefix_b
    assert "activity_source_rule" not in prefix_a


@pytest.mark.asyncio
async def test_wave7_gemini_and_openrouter_proxy_wiring_skips_localhost_and_mock():
    gem_remote = GeminiNativeCharacterChatModel(
        api_key="k",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        proxy_url="http://127.0.0.1:7897",
    )
    gem_local = GeminiNativeCharacterChatModel(
        api_key="k",
        base_url="http://127.0.0.1:9999",
        model="gemini-3.8-flash",
        proxy_url="http://127.0.0.1:7897",
    )
    gem_mock = GeminiNativeCharacterChatModel(
        api_key="k",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        proxy_url="http://127.0.0.1:7897",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})),
    )
    or_remote = OpenRouterCharacterChatModel(
        api_key="k",
        base_url="https://openrouter.ai/api/v1",
        model="google/gemini-3.5-flash-lite",
        proxy_url="http://127.0.0.1:7897",
    )
    try:
        assert gem_remote._effective_proxy_url == "http://127.0.0.1:7897"
        assert gem_local._effective_proxy_url is None
        assert gem_mock._effective_proxy_url is None
        assert or_remote._effective_proxy_url == "http://127.0.0.1:7897"
    finally:
        await gem_remote.aclose()
        await gem_local.aclose()
        await gem_mock.aclose()
        await or_remote.aclose()
