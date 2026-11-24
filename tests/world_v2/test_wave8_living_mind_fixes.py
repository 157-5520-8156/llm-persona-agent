"""Wave 8 unit tests: sleep-gated external perception, proactive_contact 52KB affect
compaction + double-layer Gemini cache reuse, latent impulse 25s timeout, bounded
expression retry backoff, delayed-reply awareness, anti-goodbye-loop rhythm note,
and unfrozen relationship/affect prompt clarity.
"""
from __future__ import annotations

import inspect
import json
from types import SimpleNamespace

import httpx
import pytest

from companion_daemon.llm import (
    GeminiNativeCharacterChatModel,
    _compact_gemini_structured_user_text,
    _split_gemini_user_cache_prefix,
)
from companion_daemon.onebot_adapter import _normalize_outbound_onebot_message
from companion_daemon.world_v2.character_interior import inbound_tool_contract as itc
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    sample_latent_impulse_spotlight,
)
from companion_daemon.world_v2.expression_episode_lifecycle import (
    EXPRESSION_RETRY_DELAYS_SECONDS,
)
from companion_daemon.world_v2.external_world_perception.attention import (
    _character_is_actively_sleeping,
)


def _ctx_with_activity(
    *,
    status: str = "active",
    activity_kind: str = "self_directed.abc",
    intention_text: str = "",
    context_kind: str = "active_activity",
) -> object:
    item = SimpleNamespace(
        context_kind="world_life",
        text=json.dumps(
            {
                "context_kind": context_kind,
                "status": status,
                "activity_kind": activity_kind,
                "accepted_intention": {"text": intention_text},
            },
            ensure_ascii=False,
        ),
    )
    return SimpleNamespace(situation=(item,))


def test_wave8_sleep_gate_detects_active_sleep_and_allows_waking_activities():
    # Real live intention text that even mentions future "明早睡醒再说"
    sleeping_real = _ctx_with_activity(
        intention_text="关掉桌前小灯爬上床，塞好被角闭上眼睛安静睡一觉，有什么事等明早睡醒再说。"
    )
    assert _character_is_actively_sleeping(sleeping_real) is True

    sleeping_kind = _ctx_with_activity(activity_kind="sleep", intention_text="休息")
    assert _character_is_actively_sleeping(sleeping_kind) is True

    waking_up = _ctx_with_activity(intention_text="刚睡醒洗漱准备去上课")
    assert _character_is_actively_sleeping(waking_up) is False

    daytime_normal = _ctx_with_activity(intention_text="在宿舍整理社团分工备忘录")
    assert _character_is_actively_sleeping(daytime_normal) is False

    planned_sleep = _ctx_with_activity(
        status="planned",
        context_kind="planned_activity",
        intention_text="晚上十一点半准时上床睡觉",
    )
    assert _character_is_actively_sleeping(planned_sleep) is False


@pytest.mark.asyncio
async def test_wave8_proactive_contact_affect_compaction_and_double_layer_cache_reuse():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        if request.url.path == "/v1beta/cachedContents":
            assert "contents" in body and len(body["contents"]) == 1
            return httpx.Response(
                200,
                json={"name": "cachedContents/proactive-shared-1", "usageMetadata": {"totalTokenCount": 9000}},
            )
        assert body.get("cachedContent") == "cachedContents/proactive-shared-1"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"action_intents":[],"behavior_tendency":"remain_silent"}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 14000,
                    "candidatesTokenCount": 30,
                    "cachedContentTokenCount": 9000,
                },
            },
        )

    huge_appraisal_refs = [
        {
            "accepted_change_id": f"change:sha:{i:064x}",
            "accepted_entity_revision": 1,
            "accepted_transition_id": f"transition:sha:{i:064x}",
            "appraisal_id": f"appraisal:compiled:{i:064x}",
        }
        for i in range(25)
    ]
    stable_text = "沈知栀二十年人生轨迹、性格习惯、书店日常与亲密朋友记录。" * 250

    def _make_proactive_user(lt: str, trig: str) -> str:
        return json.dumps(
            {
                "configured_character_disposition": {"name": "沈知栀"},
                "purpose_contract": {"dup": "x" * 2000},
                "background_context_profile": {"keys": ["a"] * 20},
                "purpose_instruction": "主动发消息判断",
                "inner_life_snapshot": {
                    "cursor": {"ledger_sequence": 135000},
                    "logical_time": lt,
                    "faculties": {"f": "y" * 500},
                    "source_inventory": [{"id": f"s{i}", "hash": "a" * 64} for i in range(25)],
                    "materials": {
                        "stable_self": stable_text,
                        "affect": [
                            {
                                "episode_id": "affect:ep:1",
                                "expression_history_refs": [f"expr:{i:064x}" for i in range(10)],
                                "components": [
                                    {
                                        "dimension": "anxiety",
                                        "intensity_bp": 1500,
                                        "decay_profile": {"config_digest": "d" * 64},
                                        "appraisal_refs": huge_appraisal_refs,
                                    }
                                ],
                            }
                        ],
                        "recent_dialogue": [{"speaker": "counterpart", "text": f"msg at {lt}"}],
                    },
                },
                "citeable_sources": [{"token": "s0", "ref": "@r:0"}],
                "capability_manifest": {
                    "payload_hash": "e" * 64,
                    "payload": {
                        "expression_capabilities": {"modalities": ["text", "sticker"]},
                    },
                },
                "inner_turn": {"trigger_ref": trig},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    u1 = _make_proactive_user("2026-11-24T17:10:00Z", "trig:pro:1")
    u2 = _make_proactive_user("2026-11-24T17:40:00Z", "trig:pro:2")
    c1 = _compact_gemini_structured_user_text(u1)
    c2 = _compact_gemini_structured_user_text(u2)
    # Huge compaction achieved even though expression_capabilities is inside capability_manifest!
    assert len(c1) < len(u1) * 0.72
    assert "purpose_contract" not in c1
    assert "source_inventory" not in c1
    assert "accepted_change_id" not in c1
    p1, _t1 = _split_gemini_user_cache_prefix(c1)
    p2, _t2 = _split_gemini_user_cache_prefix(c2)
    assert p1 and p1 == p2

    # Inbound payload with current_trigger_message stays completely untouched
    inbound_raw = json.dumps(
        {
            "expression_capabilities": {"modalities": ["text"]},
            "inner_life_snapshot": {"materials": {"stable_self": "ok"}},
            "current_trigger_message": {"text": "hi"},
            "inner_turn": {"trigger_ref": "t1"},
        },
        ensure_ascii=False,
    )
    assert _compact_gemini_structured_user_text(inbound_raw) == inbound_raw

    model = GeminiNativeCharacterChatModel(
        api_key="test-key",
        base_url="https://star-token.ljj233.top",
        model="gemini-3.8-flash",
        transport=httpx.MockTransport(handler),
    )
    try:
        sys_p = "你是沈知栀。" * 600
        await model.complete_json_with_usage(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": u1}],
            temperature=0.8,
        )
        await model.complete_json_with_usage(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": u2}],
            temperature=0.8,
        )
        # Double-layer cache created ONCE and reused on second proactive_contact call!
        assert calls.count("/v1beta/cachedContents") == 1
        assert calls.count("/v1beta/models/gemini-3.8-flash:generateContent") == 2
    finally:
        await model.aclose()


def test_wave8_latent_impulse_timeout_and_bounded_expression_retry_delays():
    sig = inspect.signature(sample_latent_impulse_spotlight)
    assert float(sig.parameters["timeout_seconds"].default) >= 25.0
    assert max(EXPRESSION_RETRY_DELAYS_SECONDS) <= 300
    assert EXPRESSION_RETRY_DELAYS_SECONDS[0] <= 30


def test_wave8_sleep_goodbye_loop_and_delayed_reply_notes_in_volatile_tail():
    base_caps = {"modalities": ["text", "sticker"]}
    pkt = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-24T16:36:38+00:00",
            "materials": {"logical_time": "2026-11-24T16:36:38+00:00"},
        },
        "current_trigger_message": {
            "text": "算了不聊了感觉像没插电的微波炉",
            "observed_at": "2026-11-24T16:04:48+00:00",
            "live_chat_window": [
                "对方：你咋还不睡",
                "我：困死了我真睡了，你也赶紧的",
                "对方：社团怎么了",
                "我：明早再说，赶紧睡你的觉！",
                "对方：算了不聊了感觉像没插电的微波炉",
            ],
        },
    }
    out = compact_slim4_inbound_wire(pkt)
    cur = out["current_trigger_message"]
    assert "sleep_loop_rhythm_note" in cur
    assert "delayed_reply_note" in cur
    assert "32 分钟" in str(cur["delayed_reply_note"])

    # Normal timely turn with only 1 goodbye turn -> neither note triggers
    pkt_normal = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-24T16:05:10+00:00",
            "materials": {"logical_time": "2026-11-24T16:05:10+00:00"},
        },
        "current_trigger_message": {
            "text": "好嘞",
            "observed_at": "2026-11-24T16:04:55+00:00",
            "live_chat_window": [
                "我：哈哈哈哈笑死我了",
                "对方：你咋还不睡",
                "我：这就睡了",
                "对方：好嘞",
            ],
        },
    }
    out_normal = compact_slim4_inbound_wire(pkt_normal)
    assert "sleep_loop_rhythm_note" not in out_normal["current_trigger_message"]
    assert "delayed_reply_note" not in out_normal["current_trigger_message"]


def test_wave8_conversation_prompt_includes_nullable_slots_and_strict_compile():
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="你是沈知栀。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert '"affect":null,"about_us":null,"why_us":null,"us_deltas":null' in prompt
    assert '"affect":"open"' in prompt
    assert '"us_deltas":{"closeness_bp":120' in prompt

    # Explicit null slots compile cleanly with zero affect/relationship mutation
    null_expanded = itc.expand_atomic_slim_payload(
        {
            "result_kind": "decision",
            "payload_json": json.dumps(
                {
                    "my_state": "随口接一句",
                    "my_stance": "普普通通闲聊",
                    "messages": ["咸就多喝水呀"],
                    "world_claims": [],
                    "affect": None,
                    "about_us": None,
                    "why_us": None,
                    "us_deltas": None,
                },
                ensure_ascii=False,
            ),
        },
        recall_allowed=True,
        allow_nontext=True,
    )
    assert null_expanded["appraisal_draft"]["affect"] == "no_change"
    assert null_expanded["appraisal_draft"].get("relationship_signal") is None

    # Populated affect + relationship slots compile into real state transitions
    active_expanded = itc.expand_atomic_slim_payload(
        {
            "result_kind": "decision",
            "payload_json": json.dumps(
                {
                    "my_state": "心里一软又有点松口气",
                    "my_stance": "他认错很快，把话说开就好",
                    "messages": ["原谅你了"],
                    "world_claims": [],
                    "affect": "open",
                    "components": [
                        {"dimension": "hurt", "target_intensity_bp": 1800},
                        {"dimension": "relief", "target_intensity_bp": 2100},
                    ],
                    "about_us": "急躁时会口不择言但也会很快认错讲开",
                    "why_us": "刚才说重了但紧接着认真道歉",
                    "us_deltas": {"closeness_bp": 50, "repair_confidence_bp": 120},
                },
                ensure_ascii=False,
            ),
        },
        recall_allowed=True,
        allow_nontext=True,
    )
    assert active_expanded["appraisal_draft"]["affect"] == "open"
    assert len(active_expanded["appraisal_draft"]["components"]) == 2
    sig = active_expanded["appraisal_draft"]["relationship_signal"]
    assert sig["suggested_deltas"]["closeness_bp"] == 50
    assert sig["suggested_deltas"]["repair_confidence_bp"] == 120


def test_wave8_inline_qq_face_id_token_renders_as_native_face_segment():
    segs = _normalize_outbound_onebot_message("而且我在上海啊丁师傅[qq-face:179]")
    assert segs == [
        {"type": "text", "data": {"text": "而且我在上海啊丁师傅"}},
        {"type": "face", "data": {"id": "179"}},
    ]

    reply_segs = _normalize_outbound_onebot_message(
        "[CQ:reply,id=987654] 你这地理谁教的[qq-face:179]还杭州[狗头]"
    )
    assert reply_segs == [
        {"type": "reply", "data": {"id": "987654"}},
        {"type": "text", "data": {"text": "你这地理谁教的"}},
        {"type": "face", "data": {"id": "179"}},
        {"type": "text", "data": {"text": "还杭州"}},
        {"type": "face", "data": {"id": "179"}},
    ]
