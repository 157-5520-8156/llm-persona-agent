"""Wave 5 tests: De-Exam External Perception Hygiene, Raw-Tug Inner Richness & MiniMax M3.1-Flash OpenRouter Support."""
from __future__ import annotations

from companion_daemon.config import Settings
from companion_daemon.llm import OpenRouterCharacterChatModel
from companion_daemon.usage_metrics import resolve_model_price
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.plugins.perception_bilibili.walking_in import (
    _walking_in_recent_browsed_tidbit,
)


def test_wave5_perception_drops_stale_48h_fallback_and_dedups_from_current_inner_moment() -> None:
    stale_news = {
        "source_ref": "event:external-perception:stale-tech",
        "accepted_at": "2026-11-21T02:00:00Z",
        "headline": "黄仁勋重回英伟达 荣耀发700系列",
        "subjective_summary": "科技早报一扫而过",
    }
    fresh_item = {
        "source_ref": "event:external-perception:fresh-poem",
        "accepted_at": "2026-11-23T12:30:00Z",
        "headline": "叶嘉莹讲唐诗",
        "subjective_summary": "听了一段讲声律的切片",
    }
    base_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-23T14:00:00Z"},
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "dialogue_id": "d1",
                            "speaker": "counterpart",
                            "text": "你在干啥呢",
                            "occurred_at": "2026-11-23T13:55:00Z",
                        }
                    ]
                },
                "perception": [stale_news],
            },
        },
        "current_trigger_message": {
            "text": "你在干啥呢",
            "current_inner_moment": "此刻时间：21:55（晚上）；眼前环境余光：宿舍书桌前",
        },
    }

    # 1. Stale >6h perception is dropped cleanly (no 48h fallback resurrection)
    bounded_stale = bounded_inbound_context(base_packet)
    assert "perception" not in bounded_stale["inner_life_snapshot"]["materials"]

    # 2. Fresh <=6h perception stays in materials.perception, and slim4 hygiene enforces
    # Single-Place Projection by stripping duplicate `手边刚刷到的闲事：` from current_inner_moment.
    fresh_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-23T14:00:00Z"},
            "materials": {
                "recent_dialogue": base_packet["inner_life_snapshot"]["materials"]["recent_dialogue"],
                "perception": [stale_news, fresh_item],
            },
        },
        "current_trigger_message": {
            "text": "你在干啥呢",
            "current_inner_moment": (
                "此刻时间：21:55（晚上）；"
                "此刻情绪余波：平静；"
                "眼前环境余光：宿舍书桌前；"
                "手边刚刷到的闲事：叶嘉莹讲唐诗（听了一段讲声律的切片；网友原话：讲得太好了）"
            ),
        },
    }
    bounded_fresh = bounded_inbound_context(fresh_packet)
    kept_perc = bounded_fresh["inner_life_snapshot"]["materials"]["perception"]
    assert len(kept_perc) == 1
    assert kept_perc[0]["headline"] == "叶嘉莹讲唐诗"

    cleaned = enforce_single_place_slim4_hygiene(bounded_fresh)
    assert len(cleaned["inner_life_snapshot"]["materials"]["perception"]) == 1
    im = cleaned["current_trigger_message"]["current_inner_moment"]
    assert "手边刚刷到的闲事：" not in im
    assert "此刻时间：21:55（晚上）" in im
    assert "眼前环境余光：宿舍书桌前" in im


def test_wave5_walking_in_epistemic_note_removes_pink_elephant_ban() -> None:
    clause = _walking_in_recent_browsed_tidbit(
        perception=[
            {
                "influence_id": "life-influence:external-perception:b1",
                "source_id": "cn.bilibili.popular",
                "headline": "雨夜旧书店记录",
                "subjective_summary": "画面挺安静的",
            }
        ]
    )
    assert clause is not None
    assert "非自己亲身遭遇" in clause
    assert "无关不必硬插" not in clause


def test_wave5_inner_stance_prompt_invites_unresolved_richness_without_examples() -> None:
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀",
        recall_available=True,
    )
    assert "允许矛盾、犹豫、还没想通" in prompt
    assert "心底的分量远厚于说出口的话" in prompt
    assert '"my_state":"<role:direct_inner_os_monologue>"' in prompt
    assert '"my_stance":"<role:unspoken_concrete_thought>"' in prompt


def test_wave5_openrouter_minimax_m31_flash_light_thinking_and_pass1_pass2_carrier() -> None:
    tool_def = {
        "type": "function",
        "function": {
            "name": "complete_character_turn_slim4",
            "parameters": {
                "type": "object",
                "properties": {
                    "result_kind": {"type": "string", "enum": ["decision", "recall"]},
                    "payload_json": {"type": "string"},
                },
                "required": ["result_kind", "payload_json"],
            },
        },
    }

    # 1. MiniMax M3.1-Flash auto-defaults mandatory reasoning to low, caps T<=1.0, omits top_p
    m31 = OpenRouterCharacterChatModel(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        model="minimax/minimax-m3.1-flash",
        tool_result_carrier="json_object",
    )
    assert m31.thinking_enabled is True
    assert m31.reasoning_effort == "low"

    # Pass 1 (tool_choice="auto"): keeps response_format for fast 0-think prefix warming
    p1 = m31.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=1.2,
        tools=[tool_def],
        tool_choice="auto",
    )
    assert p1["temperature"] == 1.0
    assert "top_p" not in p1
    assert p1["reasoning"] == {"effort": "low"}
    assert p1["response_format"] == {"type": "json_object"}
    assert "tools" not in p1

    # Pass 2 (forced decision tool): omits response_format so OpenRouter keeps reasoning active
    p2 = m31.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=0.85,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "complete_character_turn_slim4"}},
    )
    assert p2["temperature"] == 0.85
    assert p2["reasoning"] == {"effort": "low"}
    assert "response_format" not in p2
    assert "tools" not in p2

    # Plain JSON call with reasoning enabled also omits response_format
    p_plain = m31.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=0.85,
        json_object=True,
    )
    assert p_plain["reasoning"] == {"effort": "low"}
    assert "response_format" not in p_plain

    # Exact pricing registered
    price = resolve_model_price("minimax/minimax-m3.1-flash")
    assert price.cache_hit_usd_per_million == 0.015
    assert price.cache_miss_usd_per_million == 0.15
    assert price.output_usd_per_million == 0.60

    # Settings accepts WORLD_V2_CHARACTER_REASONING_EFFORT
    s = Settings(
        _env_file=None,
        WORLD_V2_CHARACTER_PROVIDER="openrouter",
        WORLD_V2_CHARACTER_MODEL="minimax/minimax-m3.1-flash",
        WORLD_V2_CHARACTER_REASONING_EFFORT="low",
    )
    assert s.world_v2_character_reasoning_effort == "low"

    # Lossless flat-slim transport wrapping for json_object carrier (decision & recall),
    # while leaving Pass-1 auto-tool flashes and ambiguous objects untouched.
    flat_decision = '{"my_state":"有点累","my_stance":"想留半句","messages":["还好吧"],"world_claims":[]}'
    wrapped = m31._response_tool_content(
        {"content": flat_decision, "tool_calls": [], "native_stop_reason": "stop"},
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "complete_character_turn_slim4"}},
        expected_tool_name="complete_character_turn_slim4",
    )
    import json as _json

    env = _json.loads(wrapped)
    assert env == {"result_kind": "decision", "payload_json": flat_decision}

    pass1_flashes = '{"flashes":[{"thought":"先应一声","p":0.5,"shape":"极短"}]}'
    p1_out = m31._response_tool_content(
        {"content": pass1_flashes, "tool_calls": [], "native_stop_reason": "stop"},
        tools=[tool_def],
        tool_choice="auto",
        expected_tool_name="complete_character_turn_slim4",
    )
    assert p1_out == pass1_flashes

    ambiguous = '{"messages":["hi"],"recall_request":{"query":"x"},"private_turn_state":{}}'
    amb_out = m31._response_tool_content(
        {"content": ambiguous, "tool_calls": [], "native_stop_reason": "stop"},
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "complete_character_turn_slim4"}},
        expected_tool_name="complete_character_turn_slim4",
    )
    assert amb_out == ambiguous

    # Single-element stringified sticker JSON array unwraps cleanly to sticker beat
    from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
        expand_atomic_slim_payload,
    )

    expanded_stk = expand_atomic_slim_payload(
        {
            "result_kind": "decision",
            "payload_json": _json.dumps(
                {
                    "my_state": "偷瞄一眼",
                    "my_stance": "随手丢个表情",
                    "messages": ["在上课呢", '[{"sticker_id":"meme:cat_peek"}]'],
                    "world_claims": [],
                },
                ensure_ascii=False,
            ),
        },
        recall_allowed=False,
        allow_nontext=True,
    )
    beats = expanded_stk["expression_draft"]["beats"]
    assert beats[1] == {"modality": "sticker", "sticker_id": "meme:cat_peek"}

    # OpenRouter multi-provider list adds explicit `order` for sticky prefix caching
    or_ordered = OpenRouterCharacterChatModel(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        model="minimax/minimax-m3.1-flash",
        provider_only=("DigitalOcean", "Inferact vLLM"),
        allow_fallbacks=False,
        tool_result_carrier="json_object",
    )
    req_ord = or_ordered.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=0.85,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "complete_character_turn_slim4"}},
    )
    assert req_ord["provider"] == {
        "only": ["DigitalOcean", "Inferact vLLM"],
        "order": ["DigitalOcean", "Inferact vLLM"],
        "allow_fallbacks": False,
    }


def test_wave5_minimax_direct_character_model_native_tools_and_cache_hygiene() -> None:
    from companion_daemon.llm import MiniMaxCharacterChatModel

    tool_def = {
        "type": "function",
        "function": {
            "name": "complete_character_turn_slim4",
            "parameters": {
                "type": "object",
                "properties": {
                    "result_kind": {"type": "string", "enum": ["decision", "recall"]},
                    "payload_json": {"type": "string"},
                },
                "required": ["result_kind", "payload_json"],
            },
        },
    }
    mm = MiniMaxCharacterChatModel(
        api_key="test-key",
        base_url="https://api.minimaxi.com/v1",
        model="MiniMax-M3.1-Flash",
        tool_result_carrier="native",
        reasoning_effort="low",
    )
    assert mm.provider == "minimax"
    assert mm.thinking_enabled is True
    assert mm.reasoning_effort == "low"

    # Pass 1 (tool_choice="auto"): native tools, reasoning_effort="low", NO response_format
    p1 = mm.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=1.2,
        tools=[tool_def],
        tool_choice="auto",
    )
    assert p1["temperature"] == 1.0
    assert "top_p" not in p1
    assert p1["reasoning_effort"] == "low"
    assert "response_format" not in p1
    assert p1["tools"] == [tool_def]
    assert p1["tool_choice"] == "auto"

    # Pass 2 (forced named tool): native tools, reasoning_effort="low", NO response_format
    p2 = mm.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=0.85,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "complete_character_turn_slim4"}},
    )
    assert p2["temperature"] == 0.85
    assert p2["reasoning_effort"] == "low"
    assert "response_format" not in p2
    assert p2["tools"] == [tool_def]

    # Exact CNY direct pricing registered
    direct_price = resolve_model_price("MiniMax-M3.1-Flash")
    assert direct_price.cache_hit_cny_per_million == 0.10
    assert direct_price.cache_miss_cny_per_million == 1.00
    assert direct_price.output_cny_per_million == 4.00

    # Settings accepts provider="minimax" + MINIMAX_API_KEY + default MINIMAX_BASE_URL
    s = Settings(
        _env_file=None,
        WORLD_V2_CHARACTER_PROVIDER="minimax",
        WORLD_V2_CHARACTER_MODEL="MiniMax-M3.1-Flash",
        WORLD_V2_CHARACTER_REASONING_EFFORT="low",
        MINIMAX_API_KEY="unit-test-key",
    )
    assert s.world_v2_character_provider == "minimax"
    assert s.minimax_base_url == "https://api.minimaxi.com/v1"
    assert s.world_v2_character_reasoning_effort == "low"
