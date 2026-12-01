"""Comprehensive offline unit tests for Mind v3 Ring 1 (MemoryRiver, UnifiedLLMClient, MindCore).

Uses `:memory:` SQLite + fake LLM / httpx MockTransport — ZERO live network calls required!
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

import httpx
import pytest

from companion_daemon.mind_v3.config import REPO_ROOT, MindV3Config
from companion_daemon.mind_v3.llm_client import (
    UnifiedLLMClient,
    build_deepseek_payload,
    build_gemini_multimodal_payload,
    build_openai_user_content,
    build_openrouter_payload,
    build_tokenhub_payload,
    estimate_cost_cny,
)
from companion_daemon.mind_v3.memory_river import MemoryRiver, extract_prospective_datetime
from companion_daemon.mind_v3.mind_core import (
    MAX_CONCRETE_ANCHORS,
    MAX_LINGERING_THOUGHTS,
    MindCore,
    parse_mind_action,
    parse_plain_tag_action,
)
from companion_daemon.mind_v3.models import SHANGHAI_TZ, CallTelemetry, ChatMessage, MindAction
from companion_daemon.mind_v3.store import MindV3Store


def _cst(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=SHANGHAI_TZ)


def _make_config(
    *,
    prehistory_db: Path | None = None,
    provider: str = "deepseek",
) -> MindV3Config:
    return MindV3Config(
        primary_provider=provider,
        deepseek_api_key="sk-test-secret-key-do-not-leak",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="gm-test-secret-key-do-not-leak",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=Path(":memory:"),
        prehistory_db_path=prehistory_db or Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url="",  # Empty -> instant offline None without socket calls
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name="小林",
    )


class FakeLLMClient:
    """Offline fake UnifiedLLMClient recording every call for assertions."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float = 0.95,
        image_data_urls: list[str] | None = None,
        max_tokens: int = 1500,
    ) -> tuple[dict[str, Any], CallTelemetry]:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "purpose": purpose,
                "temperature": temperature,
                "image_data_urls": image_data_urls,
                "max_tokens": max_tokens,
            }
        )
        payload = self._responses.pop(0) if self._responses else {"messages": []}
        tel = CallTelemetry(
            recorded_at=_cst(2026, 11, 25, 14, 0),
            provider="deepseek",
            model="deepseek-chat",
            purpose=purpose,
            latency_ms=42,
            prompt_tokens=2000,
            cache_hit_tokens=1800,
            completion_tokens=120,
            cost_cny=estimate_cost_cny(
                "deepseek-chat",
                prompt_tokens=2000,
                cache_hit_tokens=1800,
                completion_tokens=120,
            ),
        )
        return payload, tel

    async def aclose(self) -> None:
        return None


# ==============================================================================
# 1. MemoryRiver: Ebbinghaus fading, prospective countdown, time parsing, ToM,
#    correct_fact supersession, and read-only prehistory loading
# ==============================================================================


@pytest.mark.asyncio
async def test_ebbinghaus_three_tier_fading() -> None:
    store = MindV3Store(":memory:")
    river = MemoryRiver(_make_config(), store)
    now = _cst(2026, 11, 25, 18, 0)

    long_body = (
        "在静安寺附近一家老书店里翻到了绝版诗集，老板还送了两张泛黄的旧书签，"
        "当时窗外正下着细雨，回去路上买了杯热美式慢慢走回地铁站。"
        "后来把那张银杏叶书签夹在了现代汉语笔记里一直没拿出来。"
    )
    m_clear = await river.add_episodic(
        kind="episodic_chat",
        text=long_body,
        occurred_at=now - timedelta(days=3),
        known_by={"self", "user"},
        embed=False,
    )
    m_gist = await river.add_episodic(
        kind="episodic_chat",
        text=long_body,
        occurred_at=now - timedelta(days=15),
        known_by={"self", "user"},
        embed=False,
    )
    m_hazy = await river.add_episodic(
        kind="episodic_world",
        text=long_body,
        occurred_at=now - timedelta(days=45),
        known_by={"self"},
        embed=False,
    )

    f_clear = river.format_with_fading(m_clear, now)
    f_gist = river.format_with_fading(m_gist, now)
    f_hazy = river.format_with_fading(m_hazy, now)

    # <= 7 days: full uncropped text, no fading label
    assert long_body in f_clear
    assert "大致印象" not in f_clear
    assert "模糊印象" not in f_clear

    # 8..30 days: gist (~80 chars + ellipsis)
    assert "大致印象" in f_gist
    assert f_gist.endswith("…")
    assert len(f_gist) < len(f_clear)

    # > 30 days: hazy (~48 chars + ellipsis) + private ToM tag
    assert "较久远模糊印象" in f_hazy
    assert "私下经历，对方按理不知情" in f_hazy
    assert f_hazy.endswith("…")
    assert len(f_hazy) < len(f_gist) + 20

    # Underlying record text is never mutated!
    assert m_gist.text == long_body
    assert m_hazy.text == long_body
    store.close()


@pytest.mark.asyncio
async def test_prospective_countdown_exact_minutes_before_and_after() -> None:
    """Critical fix: 14:10 vs 15:00 -> '还有 50 分钟', 16:45 vs 15:00 -> '已到/刚过约 1 小时 45 分钟'."""
    store = MindV3Store(":memory:")
    river = MemoryRiver(_make_config(), store)

    defense_dt = _cst(2026, 11, 26, 15, 0)
    await river.add_episodic(
        kind="counterpart_fact",
        text="小林大四开题答辩",
        occurred_at=_cst(2026, 11, 25, 11, 25),
        known_by={"self", "user"},
        prospective_at=defense_dt,
        embed=False,
    )
    # Out-of-window future (>48h) and past (<-6h) memories should be excluded
    await river.add_episodic(
        kind="counterpart_fact",
        text="很久以后的旅行计划",
        occurred_at=_cst(2026, 11, 25, 11, 25),
        known_by={"self", "user"},
        prospective_at=_cst(2026, 11, 30, 10, 0),
        embed=False,
    )
    await river.add_episodic(
        kind="counterpart_fact",
        text="早已结束的旧会议",
        occurred_at=_cst(2026, 11, 25, 8, 0),
        known_by={"self", "user"},
        prospective_at=_cst(2026, 11, 26, 7, 0),
        embed=False,
    )

    # Case 1: 14:10 -> BEFORE 15:00 (directional anchor preserved, atomic clock minutes stripped!)
    cues_before = river.prospective_countdown_cues(_cst(2026, 11, 26, 14, 10))
    assert len(cues_before) == 1
    assert "还没开始" in cues_before[0]
    assert "50 分钟" not in cues_before[0]
    assert "小林大四开题答辩" in cues_before[0]

    # Case 2: 16:45 -> AFTER 15:00 (directional anchor preserved, atomic clock minutes stripped!)
    cues_after = river.prospective_countdown_cues(_cst(2026, 11, 26, 16, 45))
    assert len(cues_after) == 1
    assert "原定时间已经过去" in cues_after[0]
    assert "1 小时 45 分钟" not in cues_after[0]
    assert "小林大四开题答辩" in cues_after[0]

    # Case 3: Exactly 15:00
    cues_now = river.prospective_countdown_cues(_cst(2026, 11, 26, 15, 0))
    assert len(cues_now) == 1
    assert "就是现在左右" in cues_now[0]

    store.close()


def test_extract_prospective_datetime_chinese_expressions() -> None:
    base = _cst(2026, 11, 25, 11, 25)

    assert extract_prospective_datetime(
        "我明天（11月26号）下午三点大四开题答辩", base
    ) == _cst(2026, 11, 26, 15, 0)

    assert extract_prospective_datetime(
        "今天下午3点半去拿快递", base
    ) == _cst(2026, 11, 25, 15, 30)

    assert extract_prospective_datetime(
        "后天上午十点半图书馆讲座", base
    ) == _cst(2026, 11, 27, 10, 30)

    assert extract_prospective_datetime(
        "今晚8点半一起看电影", base
    ) == _cst(2026, 11, 25, 20, 30)

    assert extract_prospective_datetime(
        "明早9点一刻开组会", base
    ) == _cst(2026, 11, 26, 9, 15)

    assert extract_prospective_datetime(
        "明天晚上21:45打语音", base
    ) == _cst(2026, 11, 26, 21, 45)

    # Past-only or non-time phrases return None
    assert extract_prospective_datetime("昨天下午三点下大雨了", base) is None
    assert extract_prospective_datetime("这件事我有3点看法", base) is None


@pytest.mark.asyncio
async def test_tom_prior_knowledge_mismatch_and_correct_fact() -> None:
    store = MindV3Store(":memory:")
    river = MemoryRiver(_make_config(), store)
    now = _cst(2026, 11, 25, 20, 22)

    # Private memory NEVER told to user
    await river.add_episodic(
        kind="episodic_world",
        text="下午在丽娃河边躲雨时把伞借给了一个忘带伞的大一学妹，自己淋了半边肩膀回宿舍换了件毛衣",
        occurred_at=_cst(2026, 11, 25, 15, 20),
        known_by={"self"},
        embed=False,
    )
    # Shared memory (known by user) should NOT trigger mismatch
    await river.add_episodic(
        kind="episodic_chat",
        text="晚上跟室友林晚因为吹头发的事情气氛有点僵",
        occurred_at=_cst(2026, 11, 25, 19, 40),
        known_by={"self", "user"},
        embed=False,
    )

    # User asks about private memory inside a multi-clause message -> triggers ToM mismatch!
    u_msg = "啊林晚怎么回事，她不会气得不想跟你住了吧？对了听说你下午把伞借给大一学妹自己淋湿肩膀了，没感冒吧"
    mismatch = river.detect_prior_knowledge_mismatch(u_msg)
    assert mismatch is not None
    assert "从未向对方提过这件事" in mismatch
    assert "丽娃河边" in mismatch

    # User asks only about shared memory -> None
    assert river.detect_prior_knowledge_mismatch("你跟室友林晚吹头发那件事现在缓过来了没") is None

    # Test correct_fact supersession
    old_mem = await river.add_episodic(
        kind="counterpart_fact",
        text="小林说答辩时间定在明天下午两点",
        occurred_at=_cst(2026, 11, 25, 10, 0),
        known_by={"self", "user"},
        prospective_at=_cst(2026, 11, 26, 14, 0),
        embed=False,
    )
    corrected = river.correct_fact(
        "答辩时间",
        "小林改口说答辩时间改到明天下午三点半",
        now=now,
    )
    active_ids = {m.mem_id for m in store.all_active_memories()}
    assert old_mem.mem_id not in active_ids
    assert corrected.mem_id in active_ids
    assert corrected.prospective_at == _cst(2026, 11, 26, 15, 30)

    # MemR3 low-info filler gate
    assert await river.spontaneous_recall("哈哈", now=now) == []
    assert await river.spontaneous_recall("嗯嗯好吧", now=now) == []

    # Real recall retrieves corrected fact (and not superseded old fact)
    recalled = await river.spontaneous_recall("你明天答辩时间准备得怎么样了", now=now)
    assert any("三点半" in line for line in recalled)
    assert not any("下午两点" in line for line in recalled)
    store.close()


def test_readonly_prehistory_loader_and_atlas_cleanliness(tmp_path: Path) -> None:
    """Verify read-only loading of prehistory docs + 1024-dim BGE vectors without touching legacy DB."""
    fake_legacy = tmp_path / "legacy_ro.sqlite"
    conn = sqlite3.connect(str(fake_legacy))
    conn.executescript(
        """
        CREATE TABLE world_recall_embedding_cache (text_hash TEXT PRIMARY KEY, vector_json TEXT);
        CREATE TABLE world_v2_recall_documents (
            document_id TEXT PRIMARY KEY,
            occurred_from TEXT,
            document_json TEXT
        );
        """
    )
    doc_text = "高中办校刊那回在印刷厂门外数册子，数漏了夹在自己胳膊底下的那本"
    h = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()
    vec_1024 = [0.01] * 1024
    conn.execute(
        "INSERT INTO world_recall_embedding_cache VALUES (?, ?)",
        (h, json.dumps(vec_1024)),
    )
    conn.execute(
        "INSERT INTO world_v2_recall_documents VALUES (?, ?, ?)",
        (
            "pre:school-mag",
            "2022-05-12T10:00:00+08:00",
            json.dumps({"layer": "prehistory", "text": doc_text}, ensure_ascii=False),
        ),
    )
    conn.commit()
    conn.close()

    store = MindV3Store(":memory:")
    river = MemoryRiver(_make_config(prehistory_db=fake_legacy), store)
    legacy_db_recs = [r for r in river.prehistory if not r.mem_id.startswith("atlas:")]
    assert len(legacy_db_recs) == 1
    assert legacy_db_recs[0].mem_id == "pre:school-mag"
    assert river.bge_matched_count == 1
    assert legacy_db_recs[0].embedding is not None
    assert len(legacy_db_recs[0].embedding) == 1024
    # Uncovered standalone atlas traces are cleanly supplemented with `atlas:` prefix (zero amnesia!)
    assert any(r.mem_id.startswith("atlas:") for r in river.prehistory)
    # Core life atlas loaded and scrubbed of legacy v2 tool instructions
    assert len(river.core_life_atlas) > 1000
    assert "world_claims" not in river.core_life_atlas
    assert "citable_memory_shortcuts" not in river.core_life_atlas
    store.close()


# ==============================================================================
# 2. UnifiedLLMClient: Multimodal formatting, D11 top_p guard, cost math, telemetry
# ==============================================================================


def test_cost_math_and_multimodal_payload_builders() -> None:
    # DeepSeek-V3/V4: hit ¥0.2/M, miss ¥2.0/M, out ¥3.0/M
    c_ds = estimate_cost_cny(
        "deepseek-chat",
        prompt_tokens=10_000,
        cache_hit_tokens=8_000,
        completion_tokens=1_000,
    )
    # hit: 8000*0.2=1600, miss: 2000*2.0=4000, out: 1000*3.0=3000 -> 8600 / 1e6 = 0.0086
    assert abs(c_ds - 0.0086) < 1e-9

    # Gemini Flash: hit ¥0.27/M, miss ¥1.08/M, out ¥4.32/M
    c_gm = estimate_cost_cny(
        "gemini-3.8-flash",
        prompt_tokens=10_000,
        cache_hit_tokens=8_000,
        completion_tokens=1_000,
    )
    expected_gm = (8000 * 0.27 + 2000 * 1.08 + 1000 * 4.32) / 1_000_000.0
    assert abs(c_gm - expected_gm) < 1e-9

    # Text-only user content remains plain str
    assert build_openai_user_content("你好") == "你好"

    # Multimodal user content produces OpenAI-compat content parts
    img_url = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
    parts = build_openai_user_content("你看这张晚霞", [img_url])
    assert isinstance(parts, list)
    assert parts[0] == {"type": "text", "text": "你看这张晚霞"}
    assert parts[1] == {"type": "image_url", "image_url": {"url": img_url}}

    # D11 redline: temperature > 1.05 enforces top_p=0.78
    p_hot = build_deepseek_payload(
        model="deepseek-chat",
        system_prompt="sys",
        user_prompt="usr",
        temperature=1.15,
        image_data_urls=[img_url],
    )
    assert p_hot["top_p"] == 0.78
    assert isinstance(p_hot["messages"][1]["content"], list)

    # Cold-Writer <= 0.7 supported cleanly
    p_cold = build_deepseek_payload(
        model="deepseek-chat",
        system_prompt="sys",
        user_prompt="usr",
        temperature=0.6,
    )
    assert p_cold["temperature"] == 0.6
    assert p_cold["top_p"] == 0.85

    # Gemini native multimodal inlineData formatting
    g_payload = build_gemini_multimodal_payload(
        system_prompt="sys",
        user_prompt="看图",
        temperature=1.1,
        image_data_urls=[img_url],
    )
    assert g_payload["generationConfig"]["topP"] == 0.78
    g_parts = g_payload["contents"][0]["parts"]
    assert g_parts[0] == {"text": "看图"}
    assert g_parts[1] == {
        "inlineData": {"mimeType": "image/jpeg", "data": "/9j/4AAQSkZJRg=="}
    }


@pytest.mark.asyncio
async def test_unified_llm_client_deepseek_wire_and_telemetry_recording() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"inner_thought": "哈哈真好看", "messages": ["哇这晚霞绝了"]},
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 5000,
                    "prompt_cache_hit_tokens": 4500,
                    "completion_tokens": 80,
                },
            },
        )

    store = MindV3Store(":memory:")
    client = UnifiedLLMClient(
        _make_config(provider="deepseek"),
        store=store,
        transport=httpx.MockTransport(handler),
    )
    try:
        img_url = "data:image/png;base64,iVBORw0KGgo="
        out, tel = await client.complete_json(
            system_prompt="你是沈知栀",
            user_prompt="看我拍的图",
            purpose="unit_test_multimodal",
            temperature=1.12,
            image_data_urls=[img_url],
            max_tokens=900,
        )
        assert out["messages"] == ["哇这晚霞绝了"]
        assert captured[0]["top_p"] == 0.78
        assert captured[0]["max_tokens"] == 900
        assert captured[0]["messages"][1]["content"][1]["image_url"]["url"] == img_url
        assert tel.prompt_tokens == 5000
        assert tel.cache_hit_tokens == 4500
        assert tel.completion_tokens == 80
        assert tel.cost_cny > 0

        summary = store.usage_summary(hours=24.0)
        assert summary["calls"] == 1
        assert summary["cache_hit_tokens"] == 4500
        assert summary["errors"] == 0
    finally:
        await client.aclose()
        store.close()


# ==============================================================================
# 3. MindCore: static_prefix hygiene, MindAction parsing, notebook persistence &
#    anti-snowball caps, prospective extraction, and optional Pass 1 flash
# ==============================================================================


@pytest.mark.asyncio
async def test_mind_core_think_notebook_persistence_and_anti_snowball() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    river = MemoryRiver(cfg, store)

    # Pre-seed 16 old anchors and 7 old lingering thoughts to verify anti-snowball capping
    nb = store.load_notebook()
    nb.concrete_anchors = [f"[11-{i:02d} 10:00] 旧锚点{i}" for i in range(1, 17)]
    nb.lingering_thoughts = [f"旧挂念{i}" for i in range(1, 7)] + ["林晚冷战还没缓和"]
    store.save_notebook(nb, at=_cst(2026, 11, 25, 10, 0))

    # Pre-seed chat history so counterpart rhythm contrast & self repetition paths run cleanly
    for i in range(6):
        store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text=f"刚刚路过丽娃河看到几只橘猫晒太阳真惬意啊第{i}条",
                at=_cst(2026, 11, 25, 10, i),
            )
        )

    fake_llm = FakeLLMClient(
        [
            {
                "inner_thought": "他明天下午三点开题答辩居然这么紧张，顺嘴逗他放松一下",
                "messages": ["哈哈哈别慌啊", "PPT改完早点睡"],
                "sticker": "摸摸头",
                "voice_text": None,
                "react_emoji": "赞",
                "photo_scene": None,
                "web_search_query": None,
                "poke": True,
                "recall_own_last": False,
                "come_back_minutes": 45,
                "come_back_note": "下课后问问他PPT改完没",
                "micro_followup": "对了别喝冰美式了胃受不了",
                "micro_followup_seconds": 25,
                "collect_sticker_note": "对方发的猫猫叹气表情很好玩",
                "notebook_update": {
                    "current_mood": "轻松带点挂念",
                    "relational_feel": "聊起来挺自然的，愿意互相关心近况",
                    "new_concrete_anchor": "小林明天（11月26号）下午三点大四开题答辩，现在在改PPT",
                    "add_lingering_thought": "明天下午三点记得惦记他开题答辩顺不顺利",
                    "resolved_thought_keyword": "林晚冷战",
                    "add_idioculture": "以后谁熬夜改PPT都要被互相监督",
                    "add_self_narrative": "发现自己挺喜欢听朋友分享正经事的进展",
                    "world_lead_from_user": "周末可以看看电影《完美的日子》",
                    "external_unknown_check": None,
                },
            }
        ]
    )

    mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]

    # Verify ZERO hardcoded behavioral lockout strings in static_prefix!
    for forbidden in (
        "3600",
        "cooldown",
        "冷却期",
        "stage_dwell",
        "24h",
        "18h",
        "cooling_off",
        "world_claims",
    ):
        assert forbidden not in mind.static_prefix

    now = _cst(2026, 11, 25, 11, 25)
    action, tel = await mind.think(
        now=now,
        wakeup_kind="inbound_qq",
        world_block="地点：华东师大二教，正在休息",
        qq_feed_block="[11-25 11:25] 小林：我明天（11月26号）下午三点大四开题答辩，有点虚",
        query_hint="我明天（11月26号）下午三点大四开题答辩，有点虚",
    )

    # Full MindAction parsing
    assert action.messages == ["哈哈哈别慌啊", "PPT改完早点睡"]
    assert action.sticker == "摸摸头"
    assert action.react_emoji == "赞"
    assert action.poke is True
    assert action.recall_own_last is False
    assert action.come_back_minutes == 45
    assert action.come_back_note == "下课后问问他PPT改完没"
    assert action.micro_followup == "对了别喝冰美式了胃受不了"
    assert action.micro_followup_seconds == 25
    assert action.collect_sticker_note == "对方发的猫猫叹气表情很好玩"
    assert action.notebook_update["world_lead_from_user"] == "周末可以看看电影《完美的日子》"
    assert tel.prompt_tokens == 2000

    # Notebook persisted to SQLite & anti-snowball caps enforced!
    reloaded_nb = store.load_notebook()
    assert reloaded_nb.current_mood == "轻松带点挂念"
    assert len(reloaded_nb.concrete_anchors) <= MAX_CONCRETE_ANCHORS
    assert any("大四开题答辩" in a for a in reloaded_nb.concrete_anchors)
    assert len(reloaded_nb.lingering_thoughts) <= MAX_LINGERING_THOUGHTS
    assert not any("林晚冷战" in t for t in reloaded_nb.lingering_thoughts)
    assert any("开题答辩" in t for t in reloaded_nb.lingering_thoughts)
    assert any("熬夜改PPT" in c for c in reloaded_nb.idioculture)
    assert any("正经事" in s for s in reloaded_nb.self_narrative)

    # Concrete anchor with Chinese date automatically persisted into MemoryRiver with exact prospective_at!
    cues_next_day_1410 = river.prospective_countdown_cues(_cst(2026, 11, 26, 14, 10))
    assert len(cues_next_day_1410) == 1
    assert "还没开始" in cues_next_day_1410[0]
    assert "50 分钟" not in cues_next_day_1410[0]

    store.close()


@pytest.mark.asyncio
async def test_mind_core_action_parsing_life_intention_and_web_search_context() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    river = MemoryRiver(cfg, store)

    fake_llm = FakeLLMClient(
        [
            {
                "inner_thought": "顺着刚才那点小窃喜回他，顺便去食堂吃晚饭",
                "messages": ["行吧算你有眼光"],
                "life_intention": "去食堂吃晚饭",
                "notebook_update": {},
            },
        ]
    )
    mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]

    action, _ = await mind.think(
        now=_cst(2026, 11, 25, 21, 0),
        wakeup_kind="inbound_qq",
        world_block="宿舍书桌前",
        qq_feed_block="[11-25 21:00] 小林：你挑的书单居然每本都好看",
        query_hint="你挑的书单居然每本都好看",
        web_search_result="《完美的日子》豆瓣评分8.5",
    )

    assert len(fake_llm.calls) == 1
    assert "《完美的日子》豆瓣评分8.5" in fake_llm.calls[0]["user_prompt"]
    assert action.messages == ["行吧算你有眼光"]
    assert action.life_intention == "去食堂吃晚饭"

    # Defensive parser checks
    parsed = parse_mind_action(
        {
            "messages": "单条字符串气泡",
            "sticker": "null",
            "poke": "true",
            "come_back_minutes": "30",
            "micro_followup_seconds": "0",
            "life_intention": "准备洗漱睡觉",
        }
    )
    assert parsed.messages == ["单条字符串气泡"]
    assert parsed.sticker is None
    assert parsed.poke is True
    assert parsed.come_back_minutes == 30
    assert parsed.micro_followup_seconds is None
    assert parsed.life_intention == "准备洗漱睡觉"

    store.close()


@pytest.mark.asyncio
async def test_unified_llm_client_gemini_multimodal_and_error_redaction() -> None:
    captured: list[dict[str, Any]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {"inner_thought": "看清了图里的猫", "messages": ["这猫好胖哈哈"]},
                                        ensure_ascii=False,
                                    )
                                }
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 3000,
                    "cachedContentTokenCount": 2400,
                    "candidatesTokenCount": 60,
                },
            },
        )

    store = MindV3Store(":memory:")
    client = UnifiedLLMClient(
        _make_config(provider="deepseek"),
        store=store,
        provider_override="gemini",
        transport=httpx.MockTransport(ok_handler),
    )
    try:
        img_url = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
        out, tel = await client.complete_json(
            system_prompt="你是沈知栀",
            user_prompt="你看这只猫",
            purpose="gemini_vision_test",
            temperature=1.1,
            image_data_urls=[img_url],
        )
        assert out["messages"] == ["这猫好胖哈哈"]
        assert tel.provider == "gemini"
        assert tel.prompt_tokens == 3000
        assert tel.cache_hit_tokens == 2400
        assert captured[0]["generationConfig"]["topP"] == 0.78
        assert captured[0]["contents"][0]["parts"][1] == {
            "inlineData": {"mimeType": "image/jpeg", "data": "/9j/4AAQSkZJRg=="}
        }
    finally:
        await client.aclose()

    # Verify API key is NEVER leaked into recorded error telemetry
    def err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("failed auth with sk-test-secret-key-do-not-leak")

    err_client = UnifiedLLMClient(
        _make_config(provider="deepseek"),
        store=store,
        transport=httpx.MockTransport(err_handler),
    )
    try:
        with pytest.raises(httpx.ConnectError):
            await err_client.complete_json(
                system_prompt="sys",
                user_prompt="usr",
                purpose="error_redaction_test",
            )
        assert err_client.telemetry[-1].error
        assert "sk-test-secret-key-do-not-leak" not in err_client.telemetry[-1].error
        assert "[REDACTED]" in err_client.telemetry[-1].error
    finally:
        await err_client.aclose()
        store.close()


@pytest.mark.asyncio
async def test_dense_cosine_recall_and_mind_core_cognitive_signals() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    river = MemoryRiver(cfg, store)

    # Inject deterministic unit vector for dense cosine recall (no lexical overlap!)
    vec_a = [1.0, 0.0, 0.0, 0.0]
    vec_b = [0.0, 1.0, 0.0, 0.0]

    async def fake_embed(text: str) -> list[float] | None:
        return vec_a if ("银杏" in text or "秋天" in text) else vec_b

    river.embed_text = fake_embed  # type: ignore[method-assign]

    now = _cst(2026, 11, 26, 14, 10)
    await river.add_episodic(
        kind="episodic_world",
        text="在校园银杏大道捡了一枚特别完整的落叶夹进书里",
        occurred_at=_cst(2026, 11, 20, 16, 0),
        known_by={"self"},
        embed=True,
    )
    # Dense match via "秋天" -> vec_a matches "银杏大道" -> vec_a despite zero bigram overlap!
    recalled = await river.spontaneous_recall("突然很怀念秋天的校园散步", now=now)
    assert any("银杏大道" in line for line in recalled)

    # Add prospective event at 15:00 + private undisclosed memory + dialogue history with cadence drop
    await river.add_episodic(
        kind="counterpart_fact",
        text="小林大四开题答辩",
        occurred_at=_cst(2026, 11, 25, 11, 25),
        known_by={"self", "user"},
        prospective_at=_cst(2026, 11, 26, 15, 0),
        embed=False,
    )
    store.add_message(
        ChatMessage(
            id=None,
            speaker="user",
            text="我今天下午去图书馆改PPT顺便把参考文献全部重新核对了一遍累得要命啊\n感觉眼睛都快看花了",
            at=_cst(2026, 11, 26, 14, 5),
        )
    )
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="辛苦啦歇会儿吧",
            at=_cst(2026, 11, 26, 14, 7),
        )
    )

    fake_llm = FakeLLMClient([{"inner_thought": "哦他还差50分钟答辩", "messages": ["别紧张"]}])
    mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]
    await mind.think(
        now=now,
        wakeup_kind="inbound_qq",
        world_block="宿舍书桌前",
        qq_feed_block="[11-26 14:10] 小林：哦",
        query_hint="哦",
    )
    prompt_sent = fake_llm.calls[0]["user_prompt"]
    assert "还没开始" in prompt_sent and "小林大四开题答辩" in prompt_sent
    assert "50 分钟" not in prompt_sent
    assert "对话节奏落差" in prompt_sent
    store.close()


# ==============================================================================
# 4. OpenRouter Plain-Tag Voice + Debounced Single-Flight Serial Bookkeeper
# ==============================================================================


@pytest.mark.asyncio
async def test_openrouter_client_cache_control_complete_text_and_redaction() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "provider": "Google",
                "choices": [
                    {
                        "message": {
                            "content": "<想>好巧啊</想>\n<说>\n挺巧的\n</说>\n[表情包] 猫猫探头",
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 13000,
                    "completion_tokens": 48,
                    "cost": 0.001,
                    "prompt_tokens_details": {"cached_tokens": 11800},
                },
            },
        )

    store = MindV3Store(":memory:")
    cfg = MindV3Config(
        primary_provider="openrouter",
        deepseek_api_key="sk-ds-secret",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=Path(":memory:"),
        prehistory_db_path=Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name="对方",
        openrouter_api_key="sk-or-secret-never-leak",
        openrouter_model="google/gemini-3.5-flash-lite",
        mind_output_mode="plain_tags",
    )
    client = UnifiedLLMClient(cfg, store=store, transport=httpx.MockTransport(handler))
    try:
        img = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
        text, reasoning, tel = await client.complete_text(
            system_prompt="你是沈知栀",
            user_prompt="看图",
            purpose="mind_v3_inbound_qq",
            temperature=0.85,
            image_data_urls=[img],
        )
        assert "<说>" in text
        assert reasoning == ""
        assert "response_format" not in captured[0]
        assert captured[0]["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        assert captured[0]["messages"][1]["content"][1]["image_url"]["url"] == img
        assert tel.provider == "openrouter"
        assert tel.cache_hit_tokens == 11800
        assert abs(tel.cost_cny - 0.00725) < 1e-6
    finally:
        await client.aclose()

    def err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("denied for sk-or-secret-never-leak")

    err_client = UnifiedLLMClient(cfg, store=store, transport=httpx.MockTransport(err_handler))
    try:
        with pytest.raises(httpx.ConnectError):
            await err_client.complete_text(system_prompt="s", user_prompt="u", purpose="err_test")
        assert "sk-or-secret-never-leak" not in err_client.telemetry[-1].error
        assert "[REDACTED]" in err_client.telemetry[-1].error
    finally:
        await err_client.aclose()

    # TokenHub direct provider: hy4 temp cap <=0.80, omit top_p, native thinking, cache telemetry & key redaction
    th_captured: list[dict[str, Any]] = []

    def th_handler(request: httpx.Request) -> httpx.Response:
        th_captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "<想>聊不下去了，先不回</想>"}}],
                "usage": {
                    "prompt_tokens": 11000,
                    "completion_tokens": 22,
                    "prompt_tokens_details": {"cached_tokens": 9800},
                },
            },
        )

    th_cfg = MindV3Config(
        primary_provider="tokenhub",
        deepseek_api_key="sk-ds-secret",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=Path(":memory:"),
        prehistory_db_path=Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name="对方",
        tokenhub_api_key="sk-th-secret-never-leak",
        tokenhub_base_url="https://tokenhub.tencentmaas.com/v1",
        tokenhub_model="hy4",
        tokenhub_reasoning_effort="off",
        mind_output_mode="plain_tags",
    )
    th_client = UnifiedLLMClient(th_cfg, store=store, transport=httpx.MockTransport(th_handler))
    try:
        t_txt, t_reas, t_tel = await th_client.complete_text(
            system_prompt="你是沈知栀",
            user_prompt="听着挺绕",
            purpose="mind_v3_inbound_qq",
            temperature=0.9,
        )
        assert t_reas == ""
        assert "<想>" in t_txt
        assert th_captured[0]["temperature"] == 0.80
        assert "top_p" not in th_captured[0]
        assert th_captured[0]["thinking"] == {"type": "disabled"}
        assert t_tel.provider == "tokenhub"
        assert t_tel.cache_hit_tokens == 9800
    finally:
        await th_client.aclose()
        store.close()


def test_plain_tag_parser_strict_isolation_and_tolerance() -> None:
    # 1. Normal multi-bubble + actions (bracket & XML tolerance + trailing bracket strip)
    raw = (
        "<想>心里有点酸，但表面装作不在意</想>\n"
        "<说>\n哦，女同学出差啊\n那挺巧的\n</说>\n"
        "[表情包] 猫猫探头\n"
        "[联网查] 上海自然博物馆 闭馆时间]\n"
        "<现实去做>起身倒杯温水</现实去做>\n"
        "[过会儿回来] 35｜问他展看得咋样\n"
        "[十几秒补一句] 20｜记得多穿点\n"
        "[反悔复盘] 50\n"
    )
    act, ok = parse_plain_tag_action(raw)
    assert ok is True
    assert act.inner_thought == "心里有点酸，但表面装作不在意"
    assert act.messages == ["哦，女同学出差啊", "那挺巧的"]
    assert act.sticker == "猫猫探头"
    assert act.web_search_query == "上海自然博物馆 闭馆时间"
    assert act.life_intention == "起身倒杯温水"
    assert act.come_back_minutes == 35
    assert act.come_back_note == "问他展看得咋样"
    assert act.micro_followup_seconds == 20
    assert act.micro_followup == "记得多穿点"
    assert act.aftermath_seconds == 50

    # 2. Malformed closing tag (`<想>... </说>`) must NEVER leak inner thought into QQ messages!
    malformed = "<想>\n周祺约吃黄鱼面，先口头答应她，别发QQ。\n</说>\n[现实去做] 答应周祺去吃黄鱼面"
    act2, ok2 = parse_plain_tag_action(malformed)
    assert ok2 is True
    assert act2.messages == []
    assert "周祺约吃黄鱼面" in act2.inner_thought
    assert act2.life_intention == "答应周祺去吃黄鱼面"

    # 2b. Rescue explicit <说>...</说> leaked into reasoning_content when content is empty (DeepSeek-V4-Pro lowthink quirk)
    act_leak, ok_leak = parse_plain_tag_action(
        "",
        "先简单回一句</thinking>\n\n<说>\n刚吃完，外头风好大\n</说>",
    )
    assert ok_leak is True
    assert act_leak.messages == ["刚吃完，外头风好大"]
    assert "<说>" not in act_leak.inner_thought
    assert "先简单回一句" in act_leak.inner_thought

    # 2c. Never rescue meta-CoT discussion mentioning <说> from a truncated reasoning trace!
    act_cot, ok_cot = parse_plain_tag_action(
        "",
        "输出格式：第二行 <说> 包裹，不能输出 JSON，气泡一行，后面继续分析一大堆</说> 这里还有超长后续分析" + "x" * 150,
    )
    assert ok_cot is False
    assert act_cot.messages == []

    # 2d. Deliberate silence on a dead-end message (<想> only, no <说>) parses cleanly with ok=True!
    act_silent, ok_silent = parse_plain_tag_action("<想>话题聊不下去了，先不回</想>")
    assert ok_silent is True
    assert act_silent.messages == []
    assert "先不回" in act_silent.inner_thought

    # 3. build_openrouter_payload, build_tokenhub_payload & build_deepseek_payload
    hist = [{"role": "user", "content": "[15:10] 哈喽"}, {"role": "assistant", "content": "<说>\n哈喽\n</说>"}]
    p_th_hy4 = build_tokenhub_payload(
        model="hy4",
        system_prompt="sys",
        user_prompt="u",
        temperature=0.95,
        reasoning_effort="off",
        history_messages=hist,
    )
    assert p_th_hy4["temperature"] == 0.80  # hy4 safety cap <= 0.80
    assert "top_p" not in p_th_hy4  # hy4 omits top_p
    assert p_th_hy4["thinking"] == {"type": "disabled"}
    assert [m["role"] for m in p_th_hy4["messages"]] == ["system", "user", "assistant", "user"]
    p_th_think = build_tokenhub_payload(
        model="hy4-flash",
        system_prompt="sys",
        user_prompt="u",
        temperature=0.75,
        reasoning_effort="on",
    )
    assert p_th_think["thinking"] == {"type": "enabled"}
    assert p_th_think["max_tokens"] > 1200
    assert estimate_cost_cny("hy4-flash", prompt_tokens=10000, cache_hit_tokens=8000, completion_tokens=200) > 0
    assert estimate_cost_cny("hy4", prompt_tokens=10000, cache_hit_tokens=8000, completion_tokens=200) > 0

    p_plain = build_openrouter_payload(model="google/gemini-3.5-flash-lite", system_prompt="s", user_prompt="u", temperature=0.85, json_mode=False)
    p_json = build_openrouter_payload(model="google/gemini-3.5-flash-lite", system_prompt="s", user_prompt="u", temperature=0.3, json_mode=True)
    p_no_think = build_openrouter_payload(model="qwen/qwen3.7-plus", system_prompt="s", user_prompt="u", temperature=0.85, json_mode=False, disable_reasoning=True)
    p_glm53_med = build_openrouter_payload(model="z-ai/glm-5.3", system_prompt="s", user_prompt="u", temperature=0.85, json_mode=False, reasoning_effort="medium", history_messages=hist)
    p_hy4_on = build_openrouter_payload(model="tencent/hy4-flash", system_prompt="s", user_prompt="u", temperature=0.85, json_mode=False, reasoning_effort="on", history_messages=hist)
    assert "response_format" not in p_plain
    assert p_json["response_format"] == {"type": "json_object"}
    assert p_no_think["reasoning"] == {"enabled": False}
    assert p_glm53_med["reasoning"] == {"effort": "medium"}
    assert p_glm53_med["max_tokens"] > 1200
    assert p_glm53_med["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert hist[0]["content"] == "[15:10] 哈喽"  # caller history list must not be mutated
    assert p_hy4_on["reasoning"] == {"enabled": True}
    assert p_hy4_on["max_tokens"] > 1200

    p_ds_off = build_deepseek_payload(
        model="deepseek-flash",
        system_prompt="sys",
        user_prompt="now",
        temperature=1.25,
        reasoning_effort="disabled",
        json_mode=False,
        history_messages=hist,
        frequency_penalty=0.28,
        presence_penalty=0.18,
    )
    assert p_ds_off["thinking"] == {"type": "disabled"}
    assert p_ds_off["frequency_penalty"] == 0.28
    assert p_ds_off["presence_penalty"] == 0.18
    assert [m["role"] for m in p_ds_off["messages"]] == ["system", "user", "assistant", "user"]
    assert estimate_cost_cny("deepseek-v4-pro", prompt_tokens=10000, cache_hit_tokens=8000, completion_tokens=200) > 0
    assert estimate_cost_cny("deepseek-flash", prompt_tokens=10000, cache_hit_tokens=8000, completion_tokens=200) > 0


@pytest.mark.asyncio
async def test_plain_tag_rapid_fire_and_debounced_serial_bookkeeper() -> None:
    """Verify rapid-fire unbooked `<想>` continuity + single-flight coalesced JSON bookkeeping."""
    from companion_daemon.mind_v3.runtime import MindV3Runtime

    class FakePlainVoiceLLM:
        provider = "openrouter"
        model = "google/gemini-3.5-flash-lite"

        def __init__(self, texts: list[str]) -> None:
            self._texts = list(texts)
            self.calls: list[dict[str, Any]] = []

        async def complete_text(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            purpose: str,
            temperature: float = 0.85,
            image_data_urls: list[str] | None = None,
            max_tokens: int = 1200,
        ) -> tuple[str, str, CallTelemetry]:
            self.calls.append({"system_prompt": system_prompt, "user_prompt": user_prompt, "purpose": purpose})
            txt = self._texts.pop(0) if self._texts else "<想>ok</想>"
            return (
                txt,
                "",
                CallTelemetry(
                    recorded_at=_cst(2026, 11, 30, 20, 30),
                    provider=self.provider,
                    model=self.model,
                    purpose=purpose,
                    latency_ms=120,
                    prompt_tokens=1000,
                    cache_hit_tokens=900,
                    completion_tokens=40,
                    cost_cny=0.007,
                ),
            )

        async def aclose(self) -> None:
            return None

    cfg = MindV3Config(
        primary_provider="openrouter",
        deepseek_api_key="sk-ds-test",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=Path(":memory:"),
        prehistory_db_path=Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name="对方",
        openrouter_api_key="sk-or-test",
        openrouter_model="google/gemini-3.5-flash-lite",
        mind_output_mode="plain_tags",
        bookkeeper_debounce_seconds=60.0,  # Long debounce so 2 rapid turns coalesce cleanly before flush!
        bookkeeper_max_pending_turns=4,
    )
    store = MindV3Store(":memory:")
    voice_llm = FakePlainVoiceLLM(
        [
            "<想>合着周六专门陪高中女同学看展喝酒，心里酸死了，但我装作不在意。</想>\n<说>\n哦，女同学出差啊\n祝你们逛得开心\n</说>",
            "<想>原来刚搬去滨江了，安福路那家留声旧纸周末真可以去晃晃。</想>\n<说>\n搬滨江去了呀，安福路那家店听着不错\n</说>",
        ]
    )
    bookkeeper_llm = FakeLLMClient(
        [
            {
                "notebook_update": {
                    "current_mood": "表面平静，心里因为女同学有点酸",
                    "add_lingering_thought": "在意周六他和高中女同学看展喝一杯的事",
                    "world_lead_from_user": "上海安福路「留声旧纸」旧黑胶与诗集店",
                    "correct_fact": {
                        "old_keyword": "西湖区",
                        "new_text": "对方前天已从西湖区搬到杭州滨江江边",
                    },
                    "new_concrete_anchor": "对方搬去滨江江边，并安利了安福路留声旧纸书店",
                },
                "life_intention": None,
                "aftermath_seconds": 55,
            }
        ]
    )
    sent: list[str] = []

    class _Target:
        async def reply(self, content: str, **_: Any) -> str:
            sent.append(content)
            return f"mid-{len(sent)}"

    rt = MindV3Runtime(
        cfg,
        store=store,
        llm=voice_llm,
        background_llm=bookkeeper_llm,
        reply_target_factory=lambda **_: _Target(),
        pacing_enabled=False,
    )
    try:
        # Pre-seed old fact for correct_fact supersession test
        await rt.memory.add_episodic(
            kind="counterpart_fact",
            text="对方住在杭州西湖区",
            occurred_at=_cst(2026, 11, 1, 12, 0),
            known_by={"self", "user"},
            embed=False,
        )
        t1 = _cst(2026, 11, 30, 20, 30)
        t2 = _cst(2026, 11, 30, 20, 30) + timedelta(seconds=3)
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="周六和高中女同学去西湖看展喝酒", at=t1)],
            now=t1,
        )
        # Immediately fire Turn 2 (3 seconds later, BEFORE bookkeeper runs!)
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="对了刚从西湖区搬去滨江了，安福路有家留声旧纸推荐你去", at=t2)],
            now=t2,
        )

        # 1. Rapid-fire Turn 2 MUST see Turn 1's unbooked <想> inner thought!
        assert "心里酸死了" in voice_llm.calls[1]["user_prompt"]
        # 2. Bookkeeper has NOT fired yet (debounced!)
        assert len(bookkeeper_llm.calls) == 0
        assert len(rt._pending_bookkeep_turns) == 2

        # 3. Single flush coalesces BOTH turns into ONE DeepSeek JSON bookkeeper call!
        flushed = await rt.flush_bookkeeper_now()
        assert flushed is True
        assert len(bookkeeper_llm.calls) == 1
        bk_prompt = bookkeeper_llm.calls[0]["user_prompt"]
        assert "心里酸死了" in bk_prompt
        assert "安福路那家留声旧纸" in bk_prompt

        # 4. All notebook updates, fact correction, and world lead landed cleanly!
        nb = store.load_notebook()
        assert "有点酸" in nb.current_mood
        assert any("高中女同学" in t for t in nb.lingering_thoughts)
        assert any("留声旧纸" in a for a in nb.concrete_anchors)
        active_texts = [m.text for m in store.all_active_memories()]
        assert any("滨江" in t for t in active_texts)
        assert not any("住在杭州西湖区" in t for t in active_texts)
        leads = rt.world.get_user_leads()
        assert any("留声旧纸" in str(x) for x in leads)
        assert len(sent) == 3
        # Single-slot active_inner_thread cleared on write once bookkeeper archived into lingering_thoughts
        assert store.load_kv("active_inner_thread") == []
    finally:
        await rt.aclose()
        store.close()


def test_directional_gap_attribution_is_neutral_and_accurate() -> None:
    """Verify QQ feed gap notes clearly attribute who spoke last WITHOUT accusatory framing."""
    from companion_daemon.mind_v3.channel_qq import QQChannelPlugin
    from companion_daemon.mind_v3.media_plugin import MediaPlugin

    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        qq = QQChannelPlugin(cfg, store, MediaPlugin(cfg, store), pacing_enabled=False)
        t0 = _cst(2026, 5, 1, 20, 0)
        store.add_message(ChatMessage(id=None, speaker="self", text="到家啦", at=t0))
        # Short gap (< 2h): clean bare gap marker without extra parenthetical clutter
        store.add_message(
            ChatMessage(id=None, speaker="user", text="好嘞早点歇", at=t0 + timedelta(minutes=50))
        )
        # Multi-day gap after user spoke -> self opens next topic
        store.add_message(
            ChatMessage(id=None, speaker="self", text="路过书店想到你", at=t0 + timedelta(days=2))
        )
        # Multi-hour gap with no user reply -> self double-texts
        store.add_message(
            ChatMessage(id=None, speaker="self", text="在忙吗", at=t0 + timedelta(days=2, hours=10))
        )
        # Multi-day gap after self spoke -> user replies
        store.add_message(
            ChatMessage(id=None, speaker="user", text="嗯 刚看到", at=t0 + timedelta(days=3, hours=14))
        )

        feed = qq.render_sensory_feed(t0 + timedelta(days=3, hours=14, minutes=1), is_inbound=True)
        assert "—— 间隔约 50 分钟 ——\n" in feed
        assert "（上一句是小林发的，此后我新发消息）" in feed
        assert "（上一句是我发的，期间无新消息，我又发了一条）" in feed
        assert "（上一句是我发的，此后小林新发消息）" in feed
        assert "隔了这么久才回" not in feed

        # Non-inbound proactive check after 2 distinct unanswered self rounds (bubbles within 20m = 1 round)
        store.add_message(ChatMessage(id=None, speaker="self", text="刚看到只超圆的橘猫", at=t0 + timedelta(days=4, hours=10)))
        store.add_message(ChatMessage(id=None, speaker="self", text="就在安福路拐角", at=t0 + timedelta(days=4, hours=10, minutes=1)))
        store.add_message(ChatMessage(id=None, speaker="self", text="今天加班吗", at=t0 + timedelta(days=5, hours=12)))
        pro_feed = qq.render_sensory_feed(t0 + timedelta(days=5, hours=18), is_inbound=False)
        assert "期间我已连续发了 2 轮消息，小林尚未回复" in pro_feed
        assert "自小林上次回复已过去约" in pro_feed
    finally:
        store.close()


def test_multiweek_interaction_texture_mirror_precision_and_recovery() -> None:
    """Verify 14-day interaction texture mirror stays silent on healthy/new/single-busy-stretch/repaired
    conversations, and fires cleanly ONLY on multi-episode hot-cold asymmetry."""
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        river = MemoryRiver(cfg, store)
        mind = MindCore(cfg, store, river, FakeLLMClient([]))  # type: ignore[arg-type]
        base = _cst(2026, 5, 1, 20, 0)

        def _add(day: int, hour: int, speaker: str, text: str) -> datetime:
            ts = base + timedelta(days=day - 1, hours=hour - 20)
            store.add_message(ChatMessage(id=None, speaker=speaker, text=text, at=ts))
            return ts

        # 1. Healthy balanced multi-week conversation (Scenario B shape) -> MUST stay silent (None)!
        for d in (1, 3, 5, 8, 11, 14):
            _add(d, 20, "user", "今天下班路过安福路看到你上次说的那家旧书店开着门，顺手拍了张橱窗照")
            _add(d, 20, "self", "哇真的吗，老板开门全看心情，你这运气也太好了吧")
        assert mind._measure_multiweek_interaction_texture(now_cst=base + timedelta(days=14)) is None

        # Reset DB for intermittent reinforcement + recovery test
        store._conn.execute("DELETE FROM messages")
        # Day 1-4 warm baseline
        _add(1, 20, "user", "刚在读书群看到你推的那本《上海摩登》，我也超喜欢李欧梵那段写咖啡馆的")
        _add(1, 20, "self", "哇居然有人也看过这本，我上次去武康路边走边读差点撞电线杆上")
        _add(4, 21, "user", "刚加班走出来吹到风突然特别想跟你说话，路过桂花乌龙差点想给你带一杯寄过去")
        _add(4, 21, "self", "突然这么说干嘛，今天风挺大的你赶紧回去吧别吹感冒了")
        # Cold Episode #1 (Days 5-7, within 16h of each other = ONE isolated busy stretch)
        _add(5, 19, "self", "刚出图书馆买酸奶路过桂花乌龙，又想起昨天你那句话")
        _add(6, 22, "user", "嗯 刚看到")
        _add(6, 22, "self", "大忙人总算看见啦，还以为网线被拔了")
        t_ep1 = _add(7, 14, "user", "挺好的")
        _add(7, 14, "self", "哦，您继续忙")
        # STILL only 1 distinct cold episode -> MUST stay silent at Day 10 Love Bomb #1!
        assert mind._measure_multiweek_interaction_texture(now_cst=t_ep1 + timedelta(days=3)) is None

        # Day 10 Love Bomb + Cold Episode #2 (Day 11, >36h after Episode #1!)
        _add(10, 23, "user", "睡了吗刚才听到花样年华那首曲子一下想到你，这几天忙疯了真的挺想听你讲话的")
        _add(10, 23, "self", "哟大忙人还记得我呢，我还以为你保密项目结题了")
        t_ep2 = _add(11, 16, "user", "哈哈行吧")
        cue = mind._measure_multiweek_interaction_texture(now_cst=t_ep2 + timedelta(minutes=1))
        assert cue is not None
        assert "简短回几个字" in cue
        assert "冷热落差" not in cue
        # Never expose raw stats/percentages to be parroted
        assert "%" not in cue

        # Recency recovery: 3 consecutive substantial warm turns (Scenario C repair) -> returns None!
        _add(13, 21, "user", "昨晚把记录翻了一遍我确实做得挺过分的，以后再忙一定提前跟你说绝不让你干等")
        _add(13, 21, "self", "行吧算你还有点良心，暂且记下")
        _add(15, 19, "user", "刚下班提前跟你说一声今晚都有空，你论文开题那块这两天弄得顺吗")
        _add(15, 19, "self", "太阳打西边出来了，论文开题刚改完第二轮框架")
        t_repaired = _add(
            17, 20, "user", "我把这周日资料馆下午两点的票看了下还有好位置，或者去安福路逛书店全听你安排"
        )
        assert mind._measure_multiweek_interaction_texture(now_cst=t_repaired + timedelta(minutes=1)) is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_consolidation_keeps_and_clears_undercurrents() -> None:
    """Verify consolidation merges/softens resolved relational undercurrents without losing life arcs."""
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        river = MemoryRiver(cfg, store)
        fake_llm = FakeLLMClient(
            [
                {
                    "stable_portrait": ["小林在认真认错后开始提前报备，相处逐渐踏实"],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": [
                        "大三论文选题还没完全定下来，心里发虚",
                        "爸妈在嘉兴守着小书店越来越不容易，心里总惦记",
                    ],
                    "relational_feel": "真诚道歉并持续兑现后，之前的别扭慢慢化开了",
                }
            ]
        )
        mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]
        mind.notebook.undercurrents = [
            "大三论文选题还没完全定下来，心里发虚",
            "爸妈在嘉兴守着小书店越来越不容易，心里总惦记",
            "觉得他热一阵冷一阵，怀疑是不是只有我在使劲",
        ]
        t_now = _cst(2026, 5, 19, 22, 0)
        store.add_message(ChatMessage(id=None, speaker="user", text="周日票看好了全听你安排", at=t_now))
        ran = await mind.consolidate_long_term_memory(now=t_now, force=True)
        assert ran is True
        assert len(mind.notebook.undercurrents) == 2
        assert all("热一阵冷一阵" not in u for u in mind.notebook.undercurrents)
        assert "慢慢化开了" in mind.notebook.relational_feel
    finally:
        store.close()


def test_plain_tag_parser_handles_misplaced_tags_thought_and_forgotten_speak() -> None:
    """Verify misplaced control tags inside <说>, <thought> tags, stray XML, and forgotten <说> retry."""
    raw = (
        "<thought>心里火大但懒得装客气</q></thought>\n"
        "<说>\n"
        "您继续忙吧。\n"
        "<说>\n"
        "</v1>\n"
        "[表情包:meme:cat_eyeroll]\n"
        "</说>"
    )
    act, ok = parse_plain_tag_action(raw)
    assert ok is True
    assert act.inner_thought == "心里火大但懒得装客气"
    assert act.messages == ["您继续忙吧。"]
    assert act.sticker == "cat_eyeroll"

    # Forgotten <说> after <想> -> MUST NOT leak into messages AND MUST return parse_ok=False for retry!
    forgot_speak = "<想>被他逗笑了，顺手回一句</想>\n辛苦啦，早点歇着"
    act_f, ok_f = parse_plain_tag_action(forgot_speak)
    assert act_f.messages == []
    assert ok_f is False

    # Genuine intentional silence (`<想>...</想>` with nothing after) -> MUST return parse_ok=True!
    silence = "<想>有点困先不回了，睡醒再说</想>"
    act_s, ok_s = parse_plain_tag_action(silence)
    assert act_s.messages == []
    assert ok_s is True


@pytest.mark.asyncio
async def test_dominant_tide_snowball_render_and_clearance() -> None:
    """Verify LivingNotebook.dominant_tide backwards compatibility, prominent rendering, causal
    undercurrent length, and clean discharge back to empty upon resolution/consolidation."""
    from companion_daemon.mind_v3.mind_core import render_notebook
    from companion_daemon.mind_v3.models import LivingNotebook, MindAction

    # 1. Backwards-compatible load from legacy JSON lacking dominant_tide
    legacy = LivingNotebook.from_dict({"current_mood": "平静", "relational_feel": "聊得来"})
    assert legacy.dominant_tide == ""
    assert "主导心潮" not in render_notebook(legacy, counterpart_name="林哲")

    # 2. Setting dominant_tide surfaces it prominently at top of notebook; causal chain preserves up to 180 chars
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        river = MemoryRiver(cfg, store)
        fake_llm = FakeLLMClient(
            [
                {
                    "stable_portrait": ["林哲在认真认错后持续兑现，相处踏实"],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": [
                        "大三论文选题还没定下来",
                        "从冷落委屈 → 他翻记录认真认错并提前报备订票 → 心里那股酸彻底化开，重新踏实下来",
                    ],
                    "dominant_tide": "",
                    "relational_feel": "心里的委屈彻底化开了，踏实下来",
                }
            ]
        )
        mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]
        t0 = _cst(2026, 5, 13, 23, 55)
        chain = "从昨晚说满脑子都是我的甜 → 隔一天只回嗯刚看到 → 认真质问只换来哈哈行吧 → 今天说好的约会又被一句改天再约抹掉，委屈和火全顶到喉咙口"
        await mind._apply_notebook_update(
            MindAction(
                messages=["你今天不把话说清楚谁也别睡"],
                notebook_update={
                    "dominant_tide": "一整天的委屈和火彻底炸开，手指发抖，必须当面问清楚",
                    "update_undercurrent": chain,
                },
            ),
            now_cst=t0,
            wakeup_kind="inbound_qq",
        )
        rendered = render_notebook(mind.notebook, counterpart_name="林哲", now_cst=t0 + timedelta(hours=3))
        assert "浮出水面的主导心潮" in rendered
        assert "距上次写下" not in rendered
        assert rendered.index("主导心潮") < rendered.index("此刻心境")
        assert chain in mind.notebook.undercurrents[-1]

        # Multi-day silence -> dominant_tide surfaces elapsed-days cue to prevent "半小时前" time-warp
        rendered_later = render_notebook(mind.notebook, counterpart_name="林哲", now_cst=t0 + timedelta(days=18))
        assert "距上次写下已过去约 18 天" in rendered_later
        assert "已非“刚才那一刻”" in rendered_later

        # 3. Consolidation cleanly discharges dominant_tide back to "" upon genuine repair
        t1 = _cst(2026, 5, 19, 22, 0)
        store.add_message(ChatMessage(id=None, speaker="user", text="周日票订好了全听你安排", at=t1))
        ran = await mind.consolidate_long_term_memory(now=t1, force=True)
        assert ran is True
        assert mind.notebook.dominant_tide == ""
        assert "主导心潮" not in render_notebook(mind.notebook, counterpart_name="林哲")
    finally:
        store.close()


@pytest.mark.asyncio
async def test_quiet_rumination_organic_trigger_fires_on_prolonged_silence() -> None:
    """Verify prolonged silence (>=18h) with dominant_tide triggers quiet_rumination with 20h dedupe."""
    from companion_daemon.mind_v3.models import EmbodiedState
    from companion_daemon.mind_v3.runtime import MindV3Runtime

    class _NoopFeeds:
        async def fetch_all(self, *_a: Any, **_kw: Any) -> list[str]:
            return []

    cfg = _make_config()
    store = MindV3Store(":memory:")
    fake_llm = FakeLLMClient([{"inner_thought": "翻来覆去睡不着", "messages": []}])
    rt = MindV3Runtime(cfg, store=store, llm=fake_llm, feeds=_NoopFeeds(), pacing_enabled=False)  # type: ignore[arg-type]
    try:
        t0 = _cst(2026, 5, 4, 23, 0)
        t_silent = _cst(2026, 5, 5, 21, 0)  # 22h silence!
        store.add_message(ChatMessage(id=None, speaker="user", text="满脑子都是你", at=t0))
        store.add_message(ChatMessage(id=None, speaker="self", text="你今天喝了什么甜东西呀", at=t0 + timedelta(minutes=2)))
        rt.mind.notebook.dominant_tide = "昨晚那句甜话还烫着，今天一整天没动静，心里空落落发慌"
        store.save_notebook(rt.mind.notebook, at=t0 + timedelta(minutes=2))
        rt.world.save_embodied(EmbodiedState(asleep=False, awake_hours=8.0, updated_at=t_silent))

        triggered = await rt.run_organic_triggers(now=t_silent)
        assert triggered == "quiet_rumination"
        assert len(fake_llm.calls) == 1
        assert "反复翻起前面说过的话" in fake_llm.calls[0]["user_prompt"]

        # Second check 2 hours later must dedupe cleanly (no spam!)
        triggered2 = await rt.run_organic_triggers(now=t_silent + timedelta(hours=2))
        assert triggered2 is None
    finally:
        await rt.aclose()
        store.close()


@pytest.mark.asyncio
async def test_cross_month_life_chapter_archival_fading_and_recall() -> None:
    """Verify universal cross-month life_chapter archival via consolidation, >30d fading immunity,
    deduplication, and organic surfacing in both sensory prompt and bookkeeper."""
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        river = MemoryRiver(cfg, store)
        ch_may = "5月经历了一次先热后冷的冷落，他翻完记录认真认错后重新热络起来，我也放下了心防"
        ch_jun = "6月一模一样的冷落又上演了第二轮，虽然他又认真认错，但心里第一次泛起挥不去的警惕"
        fake_llm = FakeLLMClient(
            [
                # 1. May consolidation emits Chapter 1
                {
                    "stable_portrait": [],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": [],
                    "dominant_tide": "",
                    "relational_feel": "认错后重新踏实了些",
                    "chapter_memory": ch_may,
                },
                # 2. Near-duplicate consolidation in May MUST NOT double-archive
                {
                    "stable_portrait": [],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": [],
                    "dominant_tide": None,
                    "relational_feel": None,
                    "chapter_memory": ch_may,
                },
                # 3. June consolidation emits Chapter 2
                {
                    "stable_portrait": [],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": [],
                    "dominant_tide": None,
                    "relational_feel": None,
                    "chapter_memory": ch_jun,
                },
                # 4. Bookkeeper call in July (75 days after May!) sees BOTH chapters in prompt
                {"notebook_update": {}, "life_intention": None, "aftermath_seconds": None},
            ]
        )
        mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]

        t_may = _cst(2026, 5, 18, 22, 0)
        store.add_message(ChatMessage(id=None, speaker="user", text="以后再忙一定提前跟你说", at=t_may))
        assert await mind.consolidate_long_term_memory(now=t_may, force=True) is True
        store.add_message(ChatMessage(id=None, speaker="self", text="嗯记住啦", at=t_may + timedelta(hours=3)))
        assert await mind.consolidate_long_term_memory(now=t_may + timedelta(hours=6), force=True) is True

        t_jun = _cst(2026, 6, 20, 22, 0)
        store.add_message(ChatMessage(id=None, speaker="user", text="对不起我又犯老毛病了", at=t_jun))
        assert await mind.consolidate_long_term_memory(now=t_jun, force=True) is True

        # Verify exactly 2 life_chapter records archived (dedup blocked the duplicate!)
        raw_chapters = [r for r in store.all_active_memories(limit=50) if r.kind == "life_chapter"]
        assert len(raw_chapters) == 2

        # 75 days after May: MUST survive 30-day fading intact (NOT truncated to 48-char hazy)!
        t_jul = _cst(2026, 7, 30, 21, 0)
        rendered = river.recent_chapters(t_jul, limit=6)
        assert len(rendered) == 2
        assert "[过往阶段章节·2026年05月]" in rendered[0]
        assert ch_may in rendered[0]
        assert "印象已经有些模糊" not in rendered[0]
        assert "[过往阶段章节·06月20日]" in rendered[1]
        assert ch_jun in rendered[1]

        # Casual filler sensory prompt (after recent normal chat so 40d silence resonance doesn't fire)
        # does NOT dump permanent `recent_chapters` wall; topical query still surfaces `life_chapter`
        # via `spontaneous_recall`, and bookkeeper still sees chapters!
        store.add_message(ChatMessage(id=None, speaker="user", text="刚吃完晚饭", at=t_jul - timedelta(hours=2)))
        sensory = await mind._build_sensory_prompt(
            now_cst=t_jul,
            wakeup_kind="inbound_qq",
            world_block="傍晚，在寝室。",
            qq_feed_block="刚收到对方消息：嗯 刚看到",
            query_hint="嗯 刚看到",
        )
        assert "走过的阶段章节记忆" not in sensory
        assert ch_may not in sensory
        assert ch_jun not in sensory

        sensory_topical = await mind._build_sensory_prompt(
            now_cst=t_jul,
            wakeup_kind="inbound_qq",
            world_block="傍晚，在寝室。",
            qq_feed_block="刚收到对方消息：上次冷落又认真认错那阵子心里是不是泛起过警惕",
            query_hint="上次冷落又认真认错那阵子心里是不是泛起过警惕",
        )
        assert "[过往阶段章节·" in sensory_topical
        assert "泛起挥不去的警惕" in sensory_topical

        await mind.bookkeep_turns(
            turns=[
                {
                    "at": t_jul.isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "嗯 刚看到",
                    "inner_thought": "又来了",
                    "self_messages": ["嗯"],
                }
            ],
        )
        bk_prompt = fake_llm.calls[-1]["user_prompt"]
        assert "已走过的跨月阶段章节记忆" in bk_prompt
        assert ch_may in bk_prompt
        assert ch_jun in bk_prompt
    finally:
        store.close()


@pytest.mark.asyncio
async def test_anti_self_pollution_gates_consolidation_routine_bookkeep_undercurrent_and_wake() -> None:
    """Verify all 3 anti-self-pollution gates:
    1. Brand-new Day 1 archive with 0 user messages MUST NOT trigger non-forced consolidation.
    2. Routine world_event bookkeep batch with zero user input MUST NOT mutate relational_feel / dominant_tide.
    3. `resolved_undercurrent_keyword` clears settled undercurrents immediately.
    4. `circadian_wake` skips duplicate morning greeting when she already spoke after waking up.
    """
    from companion_daemon.mind_v3.models import EmbodiedState
    from companion_daemon.mind_v3.runtime import MindV3Runtime

    cfg = _make_config()
    store = MindV3Store(":memory:")
    fake_llm = FakeLLMClient(
        [
            # Bookkeeper response on routine world_event attempting to poison relational_feel & dominant_tide
            {
                "notebook_update": {
                    "current_mood": "群里终于把周五定下来了，松一口气",
                    "relational_feel": "他总是隔夜不回，越来越让人寒心",
                    "dominant_tide": "彻底心凉了，不想再等",
                    "resolved_undercurrent_keyword": "许桥",
                },
                "life_intention": None,
                "aftermath_seconds": None,
            },
            # Consolidation response once real two-way >=5d conversation exists
            {
                "stable_portrait": ["相处节奏自然，平时爱聊书和猫"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": ["大三学年论文选题下周一前要交"],
                "dominant_tide": None,
                "relational_feel": None,
                "chapter_memory": None,
            },
        ]
    )
    try:
        river = MemoryRiver(cfg, store)
        mind = MindCore(cfg, store, river, fake_llm)  # type: ignore[arg-type]
        mind.notebook.relational_feel = "刚认识不久，聊得挺舒服"
        mind.notebook.dominant_tide = ""
        mind.notebook.undercurrents = [
            "周五黄鱼面馆的约，许桥一直没在群里冒头，不知道去不去",
            "大三学年论文选题下周一前要交",
        ]

        # 1. Day 1 unilateral messages (7 self, 0 user, 16h elapsed): MUST NOT consolidate!
        t0 = _cst(2026, 11, 25, 19, 0)
        for i in range(7):
            store.add_message(
                ChatMessage(
                    id=None,
                    speaker="self",
                    text=f"自言自语第{i}条",
                    at=t0 + timedelta(hours=i * 2),
                )
            )
        ran_day1 = await mind.consolidate_long_term_memory(now=t0 + timedelta(hours=16), force=False)
        assert ran_day1 is False
        assert len(fake_llm.calls) == 0

        # Even 10 days later with only 1 user message: STILL MUST NOT consolidate!
        store.add_message(ChatMessage(id=None, speaker="user", text="嗯刚忙完", at=t0 + timedelta(days=3)))
        ran_one_sided = await mind.consolidate_long_term_memory(now=t0 + timedelta(days=10), force=False)
        assert ran_one_sided is False
        assert len(fake_llm.calls) == 0

        # 2 & 3. Routine world_event bookkeep batch: blocks relational_feel/dominant_tide poison,
        # applies current_mood AND clears settled undercurrent via resolved_undercurrent_keyword!
        await mind.bookkeep_turns(
            turns=[
                {
                    "at": (t0 + timedelta(hours=19)).isoformat(),
                    "wakeup_kind": "world_event",
                    "user_text": "许桥在群里回「来的。」",
                    "inner_thought": "总算定下来了，不过对方昨晚那句还没回",
                    "self_messages": ["群里终于定下来了"],
                }
            ]
        )
        assert "本批仅为日常独处/生活事件或作息节点" in fake_llm.calls[0]["user_prompt"]
        assert mind.notebook.current_mood == "群里终于把周五定下来了，松一口气"
        assert mind.notebook.relational_feel == "刚认识不久，聊得挺舒服"
        assert mind.notebook.dominant_tide == ""
        assert all("许桥" not in u for u in mind.notebook.undercurrents)
        assert any("论文选题" in u for u in mind.notebook.undercurrents)

        # Once real two-way >=5d conversation (>=3 user msgs) exists, consolidation runs cleanly!
        store.add_message(ChatMessage(id=None, speaker="user", text="这周末一起逛旧书店吧", at=t0 + timedelta(days=5)))
        store.add_message(ChatMessage(id=None, speaker="user", text="顺便去撸那只胖橘", at=t0 + timedelta(days=6)))
        ran_real = await mind.consolidate_long_term_memory(now=t0 + timedelta(days=6, hours=2), force=False)
        assert ran_real is True
        assert any("爱聊书和猫" in p for p in mind.notebook.stable_portrait)

        # 4. circadian_wake skips duplicate morning greeting if she already sent a message after waking!
        class _NoopFeeds:
            async def fetch_all(self, *_a: Any, **_kw: Any) -> list[str]:
                return []

        rt_store = MindV3Store(":memory:")
        wake_llm = FakeLLMClient([{"inner_thought": "早", "messages": ["早呀"]}])
        rt = MindV3Runtime(cfg, store=rt_store, llm=wake_llm, feeds=_NoopFeeds(), pacing_enabled=False)  # type: ignore[arg-type]
        try:
            t_wake = _cst(2026, 11, 26, 7, 2)
            rt_store.save_kv("world_meta", {"last_woke_up_at": t_wake.isoformat()}, at=t_wake)
            rt.world.save_embodied(EmbodiedState(asleep=False, awake_hours=0.1, updated_at=t_wake))
            rt_store.add_message(ChatMessage(id=None, speaker="self", text="早啊，天阴着", at=t_wake))
            trig = await rt.run_organic_triggers(now=t_wake + timedelta(minutes=5))
            assert trig != "circadian_wake"
            assert len(wake_llm.calls) == 0
        finally:
            await rt.aclose()
            rt_store.close()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_vocabulary_free_self_echo_lockin_detection_feed_folding_and_recency_cue() -> None:
    """Verify vocabulary-free opener/phrase lock-in detection, Fuzzy-Trace feed folding,
    own-recall hygiene, and post-QQ-feed recency placement across arbitrary repeated stems."""
    from companion_daemon.mind_v3.channel_qq import QQChannelPlugin
    from companion_daemon.mind_v3.media_plugin import MediaPlugin
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        detect_opener_and_phrase_lockin,
    )

    # 1. Zero false positives on normal varied chat (even with 3/6 turns starting with common "我")
    normal = detect_opener_and_phrase_lockin(
        [
            "我刚在食堂买到最后一份糖醋里脊",
            "你今天论文写到哪儿了",
            "我看外面好像起风了",
            "行吧那你先忙",
            "刚路过丽娃河看见一只胖橘",
            "我晚点去书店拿书",
        ]
    )
    assert normal.locked_opener == ""
    assert normal.lockin_active is False

    # 2. Catches arbitrary repeated openers on Turn 3 (zero hardcoded vocabulary!)
    r_shui = detect_opener_and_phrase_lockin(["谁不理你了。", "谁听你倒苦水了。", "谁恨你了"])
    assert r_shui.locked_opener == "谁"
    assert r_shui.locked_hits == 3
    assert r_shui.lockin_active is True

    r_ganma = detect_opener_and_phrase_lockin(["干嘛这么说", "干嘛又熬夜", "干嘛突然道歉"])
    assert r_ganma.locked_opener == "干嘛"
    assert r_ganma.locked_hits == 3

    r_wocai = detect_opener_and_phrase_lockin(["我刚吃饭", "我才没有生气", "我才不想管", "我才懒得理"])
    assert r_wocai.locked_opener == "我才"
    assert r_wocai.locked_hits == 3

    r_3char = detect_opener_and_phrase_lockin(["才没有生气", "才没有装可怜", "才没有不理你"])
    assert r_3char.locked_opener == "才没有"
    assert r_3char.locked_hits == 3

    # 3. End-to-end QQ feed Fuzzy-Trace folding + own-recall hygiene + post-QQ recency cue
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        media = MediaPlugin(cfg, store)
        qq = QQChannelPlugin(cfg, store, media, pacing_enabled=False)
        t0 = _cst(2026, 11, 26, 20, 19)

        # Simulate a 5-turn opener lock-in + duplicate bubble + stale stickers + old own recall
        seq = [
            ("user", "不要不理我好不好", "text", False, 0),
            ("self", "谁不理你了", "text", False, 2),
            ("self", "[表情包:meme:cat_wronged]", "sticker", False, 3),
            ("user", "你很恨我吗", "text", False, 30),
            ("self", "谁恨你了", "text", False, 32),
            ("self", "少自作多情", "text", False, 34),
            ("self", "少自作多情", "text", False, 50),  # consecutive duplicate bubble
            ("self", "[表情包:meme:cat_question]", "sticker", False, 52),
            ("user", "不要把我丢掉", "text", False, 90),
            ("self", "谁要把你丢掉了", "text", False, 92),
            ("self", "谁装可怜了", "text", True, 110),  # old own recalled message
            ("user", "好啦对不起嘛", "text", False, 300),
            ("self", "谁要你道歉了", "text", False, 305),
            ("user", "所以你希望我怎么样", "text", False, 360),
            ("self", "谁希望你怎么样了", "text", False, 365),
            ("self", "你自己看着办呗", "text", False, 368),
        ]
        for spk, txt, mod, rec, off_s in seq:
            store.add_message(
                ChatMessage(
                    id=None,
                    speaker=spk,
                    text=txt,
                    at=t0 + timedelta(seconds=off_s),
                    modality=mod,
                    recalled=rec,
                    seen_before_recall=True,
                )
            )

        feed = qq.render_sensory_feed(t0 + timedelta(seconds=380), is_inbound=True)
        # 100% of user lines preserved verbatim
        for u_txt in ("不要不理我好不好", "你很恨我吗", "不要把我丢掉", "好啦对不起嘛", "所以你希望我怎么样"):
            assert u_txt in feed
        # Older echoing openers folded (starving induction heads), newest own turn stays verbatim!
        assert "谁不理你了" not in feed
        assert "谁恨你了" not in feed
        assert "谁要把你丢掉了" not in feed
        assert "谁要你道歉了" not in feed
        assert "起手句式重复，原句已折叠" in feed
        assert "少自作多情" in feed
        assert feed.count("少自作多情") == 1  # duplicate collapsed
        assert "谁希望你怎么样了" in feed  # newest own turn kept verbatim
        assert "你自己看着办呗" in feed
        # Old own recall uses clean own-recall wording without stale verbatim echo or "瞥见"
        assert "撤回了自己的一条旧消息" in feed
        assert "谁装可怜了" not in feed
        assert "瞥见" not in feed
        # Stale trailing stickers outside newest 6 messages collapsed
        assert "cat_wronged" not in feed
        assert "cat_question" not in feed

        # MindCore places exact statistical opener cue RIGHT AFTER 【手机 QQ 感官窗口】!
        river = MemoryRiver(cfg, store)
        mind = MindCore(cfg, store, river, FakeLLMClient([]))  # type: ignore[arg-type]
        prompt = await mind._build_sensory_prompt(
            now_cst=t0 + timedelta(seconds=380),
            wakeup_kind="inbound_qq",
            world_block="在食堂吃晚饭。",
            qq_feed_block=feed,
            query_hint="本来今天挺不开心的",
        )
        qq_pos = prompt.index("【手机 QQ 感官窗口】")
        cue_pos = prompt.index("客观自我觉察")
        wake_pos = prompt.index("【此刻唤醒情境】")
        assert qq_pos < cue_pos < wake_pos
        assert "我都用「谁……」起头" in prompt
        assert "不要再用" not in prompt
    finally:
        store.close()


@pytest.mark.asyncio
async def test_sensory_prompt_cross_section_semantic_dedup_and_recent_memory_dedup() -> None:
    """Verify duplicate episodic memories already shown in notebook/world_block are not billed 3x-4x."""
    cfg = _make_config()
    store = MindV3Store(":memory:")
    try:
        river = MemoryRiver(cfg, store)
        now = _cst(2026, 11, 26, 20, 45)
        dup_a = "翻班群原消息确认：选题意向表只需填姓名、学号、大致方向，11月30日周一下午五点前交纸质表"
        dup_b = "翻班群原文件确认：选题意向表只填姓名、学号、大致方向，11月30日周一下午五点前交教务办"
        uniq_c = "晚上顺路去校门口打印店把古代文学课的讲义装订成了小册子"
        await river.add_episodic(kind="episodic_world", text=dup_a, occurred_at=now - timedelta(hours=8), known_by={"self", "user"}, embed=False)
        await river.add_episodic(kind="episodic_world", text=dup_b, occurred_at=now - timedelta(hours=7), known_by={"self", "user"}, embed=False)
        await river.add_episodic(kind="episodic_chat", text=uniq_c, occurred_at=now - timedelta(hours=1), known_by={"self", "user"}, embed=False)

        # 1. recent_memories_lines collapses near-duplicate episodic rows automatically
        recent_lines = river.recent_memories_lines(now, hours=48.0)
        assert sum(1 for ln in recent_lines if "选题意向表" in ln) == 1
        assert any("打印店" in ln for ln in recent_lines)

        # 2. _build_sensory_prompt removes `近 48 小时记住的具体事`, deduplicates world_block facts,
        #    and surfaces unique episodic memories only on topical recall!
        mind = MindCore(cfg, store, river, FakeLLMClient([]))  # type: ignore[arg-type]
        world_block = f"今天与近期真实发生的事：\n- [11-26 12:30]【已聊过】 {dup_a}"
        prompt = await mind._build_sensory_prompt(
            now_cst=now,
            wakeup_kind="inbound_qq",
            world_block=world_block,
            qq_feed_block="[11-26 20:44] 小林：选题意向表交了吗",
            query_hint="选题意向表交了吗",
        )
        assert "近 48 小时记住的具体事" not in prompt
        assert prompt.count("翻班群") == 1
        assert "教务办" not in prompt
        assert prompt.count("选题意向表") == 2  # once in world_block + once in qq_feed_block (zero 3x-4x recall dup!)
        assert "打印店" not in prompt

        prompt_print = await mind._build_sensory_prompt(
            now_cst=now,
            wakeup_kind="inbound_qq",
            world_block=world_block,
            qq_feed_block="[11-26 20:45] 小林：古代文学课讲义装订好了没",
            query_hint="古代文学课讲义打印装订好了没",
        )
        assert "打印店" in prompt_print
    finally:
        store.close()


@pytest.mark.asyncio
async def test_entropy_observer_exemptions_day0_horizon_and_solitary_reflection() -> None:
    """Verify restrained entropy observer, Day-0 macro horizon, and dynamic QQ-free solitary reflection."""
    from companion_daemon.mind_v3.entropy_observer import observe_message_entropy
    from companion_daemon.mind_v3.models import WorldEvent
    from companion_daemon.mind_v3.runtime import MindV3Runtime
    from companion_daemon.mind_v3.world_engine import WorldEngine

    # 1. Entropy observer: catches dead-end low-entropy closures WITHOUT prescribing action or numbers
    for dead in ("哦", "行吧", "嗯嗯", "这样啊", "听不懂", "行吧，听着挺绕"):
        obs = observe_message_entropy(
            current_text=dead,
            prior_turn_texts=["我写得有点绕，自己还没捋顺"],
        )
        assert obs.is_low_entropy is True, f"expected low-entropy on {dead!r}"
        assert obs.note and "建议" not in obs.note and "不回" not in obs.note

    # Emotional / relational / playful short phrases & questions are STRICTLY exempted
    for loaded in ("算了", "没事", "想你了", "有点难受", "你忙吧", "晚安", "绕死了", "不想不想", "吃啥了", "刚下班去买了碗面"):
        obs = observe_message_entropy(
            current_text=loaded,
            prior_turn_texts=["刚才聊论文呢"],
        )
        assert obs.is_low_entropy is False, f"must NOT flag {loaded!r} as low-entropy"

    # Active dominant_tide or recent vulnerability suppresses entropy cue completely
    assert observe_message_entropy(current_text="哦", has_dominant_tide=True).is_low_entropy is False
    assert (
        observe_message_entropy(
            current_text="行吧",
            prior_turn_texts=["我爸搬书又闪了腰，心里有点难受"],
        ).is_low_entropy
        is False
    )

    # 2. Day-0 Macro Horizon seeds ongoing life arcs & undercurrents at Hour 0 when enabled
    cfg = _make_config()
    store = MindV3Store(":memory:")
    now = _cst(2026, 11, 28, 10, 0)
    horizon_llm = FakeLLMClient(
        [
            {
                "current_base_note": "华东师大闵行校区宿舍",
                "life_arcs": [
                    {
                        "arc": "嘉兴老街父母书店",
                        "stage": "入冬生意偏淡，爸爸前两天搬书又闪了腰",
                        "next_inflection": "周末打电话问问复查情况",
                    }
                ],
                "settled_milestones": [],
                "undercurrents": ["嘴上总说家里书店挺好，其实一直暗暗担心爸妈年纪大了撑着累"],
            }
        ]
    )
    we = WorldEngine(cfg, store, llm=horizon_llm, bootstrap_day0_horizon=True)
    h = await we.advance_macro_horizon(now=now)
    assert len(h.get("life_arcs") or []) == 1
    assert any("书店" in str(a.get("arc") or "") for a in (h.get("life_arcs") or []))
    assert store.load_notebook().undercurrents == []

    # 3. Pure solitary reflection: ZERO QQ output even if model emits <说>, dynamic state cooldown & 24h cap
    class _FakePlainSolitaryLLM:
        provider = "tokenhub"
        model = "hy4"

        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def complete_text(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            purpose: str,
            temperature: float = 0.75,
            max_tokens: int = 1100,
            reasoning_override: str | None = None,
            **kwargs: Any,
        ) -> tuple[str, str, CallTelemetry]:
            self.calls.append(
                {
                    "system_prompt": system_prompt,
                    "user_prompt": user_prompt,
                    "purpose": purpose,
                    "reasoning_override": reasoning_override,
                }
            )
            tel = CallTelemetry(
                recorded_at=now,
                provider="tokenhub",
                model="hy4",
                purpose=purpose,
                latency_ms=120,
                prompt_tokens=2800,
                cache_hit_tokens=2500,
                completion_tokens=90,
                cost_cny=0.001,
            )
            return (
                "<想>刚才又想起家里书店那点事，其实还是放不下，但我不太习惯把这种沉重的事随便往外说。</想>\n"
                "<说>\n这条绝对不能发到QQ！\n</说>\n"
                "[心境] 有点安静，略微发沉\n"
                "[暗流] 嘴上不说，其实很怕自己毕业后还是帮不上家里书店的忙\n"
                "[还没放下] 2小时｜过会儿还是想再想想书店和毕业怎么选\n",
                "",
                tel,
            )

        async def aclose(self) -> None:
            return None

    from dataclasses import replace as dc_replace

    sol_llm = _FakePlainSolitaryLLM()
    plain_cfg = dc_replace(cfg, mind_output_mode="plain_tags")
    river = MemoryRiver(plain_cfg, store)
    mind = MindCore(plain_cfg, store, river, sol_llm)  # type: ignore[arg-type]
    rt = MindV3Runtime(plain_cfg, store=store, memory=river, llm=sol_llm, world=we, mind=mind, pacing_enabled=False)

    # Organic pathways (ZERO fixed timer ladder & ZERO 3/day cap!):
    # A) Quiet morning with 0 causal events -> no trigger
    assert rt.evaluate_organic_solitary_trigger(now=now) is None
    # B) New causal event >=20m old -> triggers `event_salience` naturally!
    store.add_world_event(
        WorldEvent(
            event_id="we:causal-1",
            occurred_at=now - timedelta(minutes=30),
            causal_weight="causal",
            summary="和挚友因为未来选择理念不合冷战了。",
            unknown_boundary="不确定她过两天会不会先联系我。",
        )
    )
    trig_ev = rt.evaluate_organic_solitary_trigger(now=now)
    assert trig_ev is not None and trig_ev[0] == "event_salience"

    # Run reflection -> ZERO QQ messages, persists updates, marks event digested, AND schedules her `[还没放下]` echo!
    ref = await rt.run_solitary_reflection(now=now)
    assert ref is not None
    assert "书店" in ref["thought"]
    assert ref["revisit_minutes"] == 120
    assert sol_llm.calls[0]["reasoning_override"] == "off"
    assert sol_llm.calls[0]["system_prompt"] == mind.effective_system_prompt  # 100% shared KV prefix!
    assert sol_llm.calls[0]["system_prompt"].startswith(mind.static_prefix)
    assert store.recent_messages(limit=10) == []  # Hard invariant: ZERO QQ messages!
    assert any("帮不上" in u for u in store.load_notebook().undercurrents)

    # Physical 40m anti-loop debounce blocks immediate re-trigger (10m later), and digested event doesn't re-fire
    assert await rt.run_solitary_reflection(now=now + timedelta(minutes=10)) is None
    # After her own self-chosen 2h `[还没放下]` revisit time -> triggers `self_echo` naturally!
    trig_self = rt.evaluate_organic_solitary_trigger(now=now + timedelta(hours=2, minutes=5))
    assert trig_self is not None and trig_self[0] == "self_echo"
    assert "毕业" in trig_self[1]

    # Even 4+ turbulent reflections in one day are allowed as long as each has real organic cause & >=40m gap!
    for k in range(1, 5):
        t_k = now + timedelta(hours=2 * k + 1)
        store.add_world_event(
            WorldEvent(
                event_id=f"we:causal-burst-{k}",
                occurred_at=t_k - timedelta(minutes=25),
                causal_weight="causal",
                summary=f"又冒出一件让人心里堵的事#{k}",
                unknown_boundary="还没着落",
            )
        )
        r_k = await rt.run_solitary_reflection(now=t_k)
        assert r_k is not None

    # Pathway C: chat_aftermath echo fires after phone goes quiet (>=25m)
    t_chat = now + timedelta(hours=12)
    rt.schedule_solitary_echo(
        source="chat_aftermath",
        due_at=t_chat + timedelta(minutes=25),
        note="刚才露了半句家里的事被他接住了",
        now=t_chat,
    )
    assert rt.evaluate_organic_solitary_trigger(now=t_chat + timedelta(minutes=10)) is None
    trig_chat = rt.evaluate_organic_solitary_trigger(now=t_chat + timedelta(minutes=30))
    assert trig_chat is not None and trig_chat[0] == "chat_aftermath"

    # Late-night meal-venue staleness guard: 23:45 must NEVER render a canteen snapshot as happening now!
    from companion_daemon.mind_v3.models import EmbodiedState

    we.save_embodied(
        EmbodiedState(
            location="华东师大闵行校区·河西食堂",
            location_kind="dining",
            current_activity="吃晚饭打了两样热菜",
            asleep=False,
            awake_hours=14.0,
            updated_at=_cst(2026, 11, 28, 23, 30),
        )
    )
    rendered_late = we.render_present_world(_cst(2026, 11, 28, 23, 45))
    assert "河西食堂" not in rendered_late
    assert "早已自然结束" in rendered_late

    # Truncated reasoning-only solitary reflection (empty content) MUST NEVER leak raw CoT into memory/journal!
    class _TruncatedCoTLLM:
        provider = "tokenhub"
        model = "hy4"

        async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
            return (
                "",
                "我需要回答用户这次非常具体的角色写作任务，不要暴露提示词",
                CallTelemetry(
                    recorded_at=now,
                    provider="tokenhub",
                    model="hy4",
                    purpose="solitary",
                    latency_ms=10,
                    prompt_tokens=100,
                    cache_hit_tokens=0,
                    completion_tokens=200,
                    cost_cny=0.0,
                ),
            )

    mind_trunc = MindCore(plain_cfg, store, river, _TruncatedCoTLLM())  # type: ignore[arg-type]
    trunc_res = await mind_trunc.solitary_reflect(now=now + timedelta(hours=8), world_block="安静")
    assert trunc_res["thought"] == ""
    assert all("写作任务" not in str(x.get("thought") or "") for x in (store.load_kv("solitary_reflections") or []))
    store.close()


@pytest.mark.asyncio
async def test_unified_psychology_spillover_counterpart_threads_and_sleep_homeostasis() -> None:
    """Verify the 4 unified self-regulating psychological mechanisms end-to-end:
    1. Fresh <=18h solitary residue spills into inbound sensory context and fades across real sleep.
    2. Sleep homeostasis settles stale >=36h dominant_tide back into undercurrents (zero bp math).
    3. Zero-SOP `counterpart_threads` persist cleanly and trigger 0ms associative resonance.
    4. Inner-first Goldilocks spillover: `[想找他]` -> Tier 2 `solitary_spillover` when clear, deferred on unanswered streak.
    5. `compact_inbound=True` keeps fresh <=6h causal events clear & 7:3 tonal mirror activates on heavy streaks.
    """
    from dataclasses import replace

    from companion_daemon.mind_v3.mind_core import render_notebook
    from companion_daemon.mind_v3.models import ChatMessage, MindAction, WorldEvent
    from companion_daemon.mind_v3.outreach_governor import TIER_HIGH_SALIENCE, classify_wakeup_tier
    from companion_daemon.mind_v3.runtime import MindV3Runtime
    from companion_daemon.mind_v3.world_engine import WorldEngine

    assert classify_wakeup_tier("solitary_spillover") == TIER_HIGH_SALIENCE

    cfg = replace(_make_config(), mind_output_mode="plain_tags")
    store = MindV3Store(":memory:")
    river = MemoryRiver(cfg, store)
    now = _cst(2026, 11, 28, 19, 30)
    store.add_message(ChatMessage(id=None, speaker="user", text="这两天赶项目快熬秃了", at=now - timedelta(hours=2)))
    store.add_message(ChatMessage(id=None, speaker="self", text="别硬扛呀，晚点记得垫口吃的", at=now - timedelta(hours=1, minutes=50)))

    class _SpilloverFakeLLM:
        provider = "tokenhub"
        model = "hy4"

        def __init__(self) -> None:
            self.purposes: list[str] = []
            self.prompts: list[str] = []

        async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
            purpose = str(kwargs.get("purpose") or "")
            self.purposes.append(purpose)
            self.prompts.append(str(kwargs.get("user_prompt") or ""))
            if purpose == "mind_v3_solitary_reflection":
                txt = (
                    "<想>刚在食堂听见旁边一桌把《红楼梦》剧情讲串成商战片，笑死我了，他平时也爱看这种荒诞乐子。</想>\n"
                    "[眼里记下的] 食堂隔壁桌一本正经把红楼梦聊成豪门商战，差点给我笑呛着\n"
                    "[心境] 被旁边那桌逗乐了，挺轻松\n"
                    "[主潮] 刚撞见件离谱又好笑的小事，整个人乐得有点压不住\n"
                    "[想找他] 刚撞见这出离谱段子，觉得他听完肯定也会笑"
                )
            else:
                txt = "<想>顺手把刚听见的离谱段子抛给他乐一下</想>\n<说>\n刚在食堂听见隔壁桌把红楼梦聊成豪门商战，差点把汤呛出来\n</说>"
            return (
                txt,
                "",
                CallTelemetry(
                    recorded_at=now,
                    provider="tokenhub",
                    model="hy4",
                    purpose=purpose,
                    latency_ms=12,
                    prompt_tokens=100,
                    cache_hit_tokens=80,
                    completion_tokens=40,
                    cost_cny=0.0,
                ),
            )

        async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
            return (
                {},
                CallTelemetry(
                    recorded_at=now,
                    provider="deepseek",
                    model="deepseek-chat",
                    purpose=str(kwargs.get("purpose") or ""),
                    latency_ms=10,
                    prompt_tokens=100,
                    cache_hit_tokens=80,
                    completion_tokens=20,
                    cost_cny=0.0,
                ),
            )

    class _LocalReplyTarget:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
            self.sent.append(content)
            return {"status": "ok", "retcode": 0, "data": {"message_id": f"m_{len(self.sent)}"}}

    llm = _SpilloverFakeLLM()
    mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
    we = WorldEngine(cfg, store)
    local_target = _LocalReplyTarget()
    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=river,
        llm=llm,
        world=we,
        mind=mind,
        reply_target_factory=lambda: local_target,
        pacing_enabled=False,
    )

    # 1. Counterpart thread updates + neutral rendering + 0ms associative resonance ("触景生情")
    await mind._apply_notebook_update(
        MindAction(
            notebook_update={
                "update_counterpart_thread": "最近在赶一个麻烦的项目节点，连着熬夜睡眠不太够",
            }
        ),
        now_cst=now,
        wakeup_kind="inbound_qq",
    )
    assert len(mind.notebook.counterpart_threads) == 1
    rendered_nb = render_notebook(mind.notebook, counterpart_name="对方", now_cst=now)
    assert "我记着他近期正经历或随口提过还没落地的事" in rendered_nb
    assert "赶一个麻烦的项目节点" in rendered_nb

    spark_cp = river.detect_organic_resonance(
        "刷到一条程序员连着熬夜赶项目节点喝三杯冰美式的吐槽",
        now=now + timedelta(hours=3),
        counterpart_threads=mind.notebook.counterpart_threads,
    )
    assert spark_cp is not None and spark_cp["source"] == "counterpart_thread"

    # 2. Inner-first Goldilocks spillover: solitary_reflect emits [想找他] -> Tier 2 solitary_spillover fires!
    res = await rt.run_solitary_reflection(now=now, force=True, reason_hint="食堂听见荒诞对话")
    assert res is not None
    assert "离谱段子" in res["reach_out_impulse"]
    assert res["spillover_triggered"] is True
    assert "mind_v3_solitary_reflection" in llm.purposes
    assert "mind_v3_solitary_spillover" in llm.purposes
    assert "红楼梦" in " ".join(m.text for m in store.recent_messages(limit=5))

    # Unlinked solitary reflection impression survives in single-point concrete_anchors + episodic_self:
    # - Here `solitary_spillover` JUST voiced `"豪门商战"` on QQ, so `runtime` promoted `[...·私下未提]` -> `[...]`
    #   and `render_notebook` avoids echoing it while it sits in visible QQ history, recovering cleanly after sleep!
    assert "豪门商战" in res["impression"]
    assert any("豪门商战" in a for a in mind.notebook.concrete_anchors)
    inbound_prompt = await mind._build_sensory_prompt(
        now_cst=now + timedelta(minutes=40),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="在干嘛呢",
    )
    assert "第一人称余波" not in inbound_prompt
    assert "豪门商战" not in inbound_prompt
    store.save_kv("last_sleep_reset_at", (now + timedelta(minutes=41)).isoformat(), at=now + timedelta(minutes=41))
    inbound_after_sleep = await mind._build_sensory_prompt(
        now_cst=now + timedelta(minutes=45),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="早呀睡醒了吗",
    )
    assert "豪门商战" in inbound_after_sleep

    # Direct unlinked solitary reflection WITHOUT spillover keeps `·私下未提]` and surfaces on casual ping!
    class _QuietSolLLM(_SpilloverFakeLLM):
        async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
            txt = "<想>路过学校后门发现糖水铺悄悄换了老板。</想>\n[眼里记下的] 后门那家糖水铺今天换了新老板，窗口灯换成了暖黄色"
            return (
                txt,
                "",
                CallTelemetry(
                    recorded_at=now,
                    provider="tokenhub",
                    model="hy4",
                    purpose=str(kwargs.get("purpose") or ""),
                    latency_ms=10,
                    prompt_tokens=80,
                    cache_hit_tokens=60,
                    completion_tokens=20,
                    cost_cny=0.0,
                ),
            )

    quiet_mind = MindCore(cfg, store, river, _QuietSolLLM())  # type: ignore[arg-type]
    await quiet_mind.solitary_reflect(now=now + timedelta(minutes=46), world_block="", reason_hint="晚饭后散步")
    assert any("糖水铺" in a and "·私下未提]" in a for a in quiet_mind.notebook.concrete_anchors)
    prompt_quiet = await quiet_mind._build_sensory_prompt(
        now_cst=now + timedelta(minutes=48),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="在干嘛呢",
    )
    assert "第一人称余波" not in prompt_quiet
    assert "糖水铺" in prompt_quiet

    # Second spillover while previous proactive message is still unanswered MUST defer (unless dominant_tide overrides)
    mind.notebook.dominant_tide = ""
    store.save_notebook(mind.notebook, at=now + timedelta(minutes=50))
    res_deferred = await rt.run_solitary_reflection(
        now=now + timedelta(hours=1),
        force=True,
        reason_hint="又想到一件事",
    )
    # Note: fake LLM emits [主潮], so clear tide check via Governor directly on unanswered streak
    dec_block = rt.governor.evaluate_wakeup(
        wakeup_kind="solitary_spillover",
        now=now + timedelta(hours=1, minutes=5),
        has_dominant_tide=False,
    )
    assert res_deferred is not None
    assert dec_block.allowed is False and "unanswered_wait" in dec_block.reason

    # 3. Sleep homeostasis: >=36h stale dominant_tide settles into undercurrents & active_inner_thread clears!
    mind.notebook.dominant_tide = "前天那通家里电话带来的发闷还没散"
    store.save_notebook(mind.notebook, at=now)
    store.save_kv("dominant_tide_updated_at", now.isoformat(), at=now)
    wake_t = now + timedelta(hours=40)
    settled = mind.apply_sleep_homeostasis(now=wake_t, slept_well=True)
    assert settled is True
    assert mind.notebook.dominant_tide == ""
    assert any("家里电话" in u for u in mind.notebook.undercurrents)
    assert store.load_kv("active_inner_thread") == []

    # 4. WorldEngine compact_inbound NEVER hides digested causal events or unknown_boundary,
    #    and attaches event_id-linked <=18h solitary residue directly as 1 indented line under the event!
    fresh_t = wake_t + timedelta(hours=2)
    long_summary = (
        "刚才妈妈沈岚打来电话，说嘉兴老街书店旁边的临街铺子突然涨租，爸爸搬新书时又不小心闪了腰，"
        "但电话里两口子都轻描淡写地说没事，让她安心在上海写论文别操心家里。"
    )
    store.add_world_event(
        WorldEvent(
            event_id="we:fresh-causal-1",
            occurred_at=fresh_t - timedelta(minutes=30),
            causal_weight="causal",
            summary=long_summary,
            unknown_boundary="爸爸腰伤到底严不严重、要不要去医院拍片还不清楚。",
        )
    )
    compact_world = we.render_present_world(fresh_t, compact_inbound=True)
    assert "安心在上海写论文" in compact_world
    assert "客观未知边界" in compact_world

    # Even once digested in fresh solitary_reflections, the WorldEvent + unknown_boundary remain intact
    # AND the event_id-linked impression attaches directly under that event!
    store.save_kv(
        "solitary_reflection_meta",
        {"last_at": fresh_t.isoformat(), "digested_event_ids": ["we:fresh-causal-1"]},
        at=fresh_t,
    )
    store.save_kv(
        "solitary_reflections",
        [
            {
                "at": fresh_t.isoformat(),
                "event_id": "we:fresh-causal-1",
                "thought": "家里又报喜不报忧",
                "impression": "刚听完妈妈语音，心里挺闷",
            }
        ],
        at=fresh_t,
    )
    compact_casual = we.render_present_world(fresh_t + timedelta(minutes=10), compact_inbound=True, query_hint="晚饭吃了没")
    assert "安心在上海写论文" in compact_casual
    assert "客观未知边界" in compact_casual
    assert "刚听完妈妈语音，心里挺闷" in compact_casual

    for i in range(4):
        store.add_world_event(
            WorldEvent(
                event_id=f"we:heavy-{i}",
                occurred_at=fresh_t - timedelta(hours=6 + i),
                causal_weight="ambient",
                summary=f"论文初稿再次被打回修改，压力很大有点发愁和焦虑（#{i}）",
            )
        )
    variety_txt = we.recent_7d_variety_summary(fresh_t)
    assert "情绪质感软参考" in variety_txt

    store.close()


@pytest.mark.asyncio
async def test_foreground_sampling_defaults_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify foreground think() sampling parameters moved to MindV3Config preserve exact defaults and support env overrides."""
    from dataclasses import replace
    from types import SimpleNamespace
    from companion_daemon.mind_v3.config import load_mind_v3_config

    for var in (
        "MIND_V3_FG_TEMPERATURE_DEEPSEEK",
        "MIND_V3_FG_TEMPERATURE_TOKENHUB_HY4",
        "MIND_V3_FG_TEMPERATURE_DEFAULT",
        "MIND_V3_FG_FREQUENCY_PENALTY_DEEPSEEK",
        "MIND_V3_FG_PRESENCE_PENALTY_DEEPSEEK",
        "MIND_V3_FG_FREQUENCY_PENALTY_TOKENHUB_HY4",
        "MIND_V3_FG_PRESENCE_PENALTY_TOKENHUB_HY4",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg_default = load_mind_v3_config(
        settings=SimpleNamespace(napcat_allowed_private_user_ids=""),  # type: ignore[arg-type]
        db_path=tmp_path / "fg_default.sqlite",
        primary_provider="deepseek",
    )
    assert cfg_default.fg_temperature_deepseek == 1.3
    assert cfg_default.fg_temperature_tokenhub_hy4 == 0.78
    assert cfg_default.fg_temperature_default == 0.85
    assert cfg_default.fg_frequency_penalty_deepseek == 0.28
    assert cfg_default.fg_presence_penalty_deepseek == 0.18
    assert cfg_default.fg_frequency_penalty_tokenhub_hy4 == 0.12
    assert cfg_default.fg_presence_penalty_tokenhub_hy4 == 0.22

    monkeypatch.setenv("MIND_V3_FG_TEMPERATURE_DEEPSEEK", "1.15")
    monkeypatch.setenv("MIND_V3_FG_TEMPERATURE_TOKENHUB_HY4", "0.72")
    monkeypatch.setenv("MIND_V3_FG_TEMPERATURE_DEFAULT", "0.9")
    monkeypatch.setenv("MIND_V3_FG_FREQUENCY_PENALTY_DEEPSEEK", "0.25")
    monkeypatch.setenv("MIND_V3_FG_PRESENCE_PENALTY_DEEPSEEK", "0.15")
    monkeypatch.setenv("MIND_V3_FG_FREQUENCY_PENALTY_TOKENHUB_HY4", "0.1")
    monkeypatch.setenv("MIND_V3_FG_PRESENCE_PENALTY_TOKENHUB_HY4", "0.2")

    cfg_ov = load_mind_v3_config(
        settings=SimpleNamespace(napcat_allowed_private_user_ids=""),  # type: ignore[arg-type]
        db_path=tmp_path / "fg_ov.sqlite",
        primary_provider="deepseek",
    )
    assert cfg_ov.fg_temperature_deepseek == 1.15
    assert cfg_ov.fg_temperature_tokenhub_hy4 == 0.72
    assert cfg_ov.fg_temperature_default == 0.9
    assert cfg_ov.fg_frequency_penalty_deepseek == 0.25
    assert cfg_ov.fg_presence_penalty_deepseek == 0.15
    assert cfg_ov.fg_frequency_penalty_tokenhub_hy4 == 0.1
    assert cfg_ov.fg_presence_penalty_tokenhub_hy4 == 0.2

    captured: list[dict[str, Any]] = []

    class _SpyClient(UnifiedLLMClient):
        async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
            captured.append(dict(kwargs))
            return "<想>嗯</想>\n<说>\n好\n</说>", "", CallTelemetry(
                recorded_at=datetime(2026, 11, 25, 14, 0, tzinfo=SHANGHAI_TZ),
                provider=self.provider,
                model=self.model,
                purpose=str(kwargs.get("purpose") or "test"),
                latency_ms=1,
                prompt_tokens=10,
                cache_hit_tokens=0,
                completion_tokens=5,
                cost_cny=0.0,
            )

    cfg_plain = replace(
        cfg_ov,
        mind_output_mode="plain_tags",
        bge_base_url="",
        prehistory_db_path=tmp_path / "missing.sqlite",
        tokenhub_model="hy4-flash",
    )
    from companion_daemon.mind_v3.store import MindV3Store

    store = MindV3Store(cfg_plain.db_path)
    river = MemoryRiver(cfg_plain, store)
    try:
        for prov in ("deepseek", "tokenhub", "openrouter"):
            client = _SpyClient(cfg_plain, store=store, provider_override=prov)
            mind = MindCore(cfg_plain, store, river, client)
            await mind.think(
                now=datetime(2026, 11, 25, 14, 0, tzinfo=SHANGHAI_TZ),
                wakeup_kind="inbound_qq",
                world_block="",
                qq_feed_block="hi",
                query_hint="hi",
            )
            await client.aclose()
    finally:
        store.close()

    assert captured[0]["temperature"] == 1.15
    assert captured[0]["frequency_penalty"] == 0.25
    assert captured[0]["presence_penalty"] == 0.15
    assert captured[1]["temperature"] == 0.72
    assert captured[1]["frequency_penalty"] == 0.1
    assert captured[1]["presence_penalty"] == 0.2
    assert captured[2]["temperature"] == 0.9
    assert "frequency_penalty" not in captured[2]
    assert "presence_penalty" not in captured[2]


@pytest.mark.asyncio
async def test_a1_consolidation_empty_clear_anchor_exit_semantic_retire_and_prospective_completion() -> None:
    """Commit A1 boundaries: empty-list clears, concrete_anchors exit, semantic retirement,
    SQL prospective windowing, and early prospective completion without deleting episodic text."""
    from companion_daemon.mind_v3.models import EpisodicMemory, MindAction, WorldEvent

    cfg = _make_config()
    store = MindV3Store(":memory:")
    river = MemoryRiver(cfg, store)
    try:
        t0 = _cst(2026, 11, 20, 10, 0)
        t_due = _cst(2026, 11, 20, 15, 0)

        # 1. Seed semantic_repertoire + idioculture + notebook items + prospective schedule
        await river.add_semantic_repertoire(
            takeaway="以前总觉得群聊秒回才是懂事礼貌",
            occurred_at=t0 - timedelta(days=5),
            origin_hint="大一时班群习惯",
            embed=False,
        )
        await river.add_semantic_repertoire(
            takeaway="下雨天窝在图书馆三楼翻旧诗集特别定心",
            occurred_at=t0 - timedelta(days=3),
            origin_hint="秋雨午后",
            embed=False,
        )
        store.add_memory(
            EpisodicMemory(
                mem_id="mem:prosp-signup",
                kind="episodic_chat",
                text="今天下午三点交文学社秋季征文报名表",
                occurred_at=t0,
                known_by={"self", "user"},
                prospective_at=t_due,
            )
        )
        store.add_memory(
            EpisodicMemory(
                mem_id="mem:prosp-far",
                kind="episodic_world",
                text="五天后下午四点交高数作业",
                occurred_at=t0,
                known_by={"self"},
                prospective_at=t0 + timedelta(days=5, hours=6),
            )
        )
        store.add_memory(
            EpisodicMemory(
                mem_id="mem:prosp-past",
                kind="episodic_world",
                text="两天前拿体检报告",
                occurred_at=t0 - timedelta(days=3),
                known_by={"self"},
                prospective_at=t0 - timedelta(days=2),
            )
        )

        # SQL prospective window only returns items within [window_start, window_end]
        in_win = store.prospective_memories(
            window_start=t0 - timedelta(hours=6),
            window_end=t0 + timedelta(hours=48),
        )
        assert [m.mem_id for m in in_win] == ["mem:prosp-signup"]

        # Countdown fires before early completion
        cues_before = river.prospective_countdown_cues(t0 + timedelta(hours=1))
        assert any("报名表" in c for c in cues_before)

        llm = FakeLLMClient(
            [
                # Call 1 (user_new_count == 0, solo trigger): MUST NOT wipe stable_portrait/idioculture/counterpart_threads
                {
                    "evolving_chronicle": None,
                    "drop_semantic_keywords": ["群聊秒回才是懂事礼貌"],
                    "semantic_repertoire_updates": [],
                    "stable_portrait": [],
                    "idioculture": [],
                    "self_narrative": [],
                    "keep_lingering_thoughts": None,
                    "keep_undercurrents": [],
                    "keep_counterpart_threads": [],
                    "dominant_tide": None,
                    "relational_feel": None,
                    "chapter_memory": None,
                },
                # Call 2 (with new user messages): [] clears stable_portrait, idioculture (supersedes DB!), keep_lingering_thoughts
                {
                    "evolving_chronicle": None,
                    "semantic_repertoire_updates": [],
                    "stable_portrait": [],
                    "idioculture": [],
                    "self_narrative": None,
                    "keep_lingering_thoughts": [],
                    "keep_undercurrents": None,
                    "keep_counterpart_threads": [],
                    "dominant_tide": None,
                    "relational_feel": None,
                    "chapter_memory": None,
                },
            ]
        )
        mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
        mind.notebook.stable_portrait = ["老印象：说话总绕弯子"]
        mind.notebook.idioculture = ["半夜不睡书店暗号"]
        mind.notebook.self_narrative = ["旧的自我总结"]
        mind.notebook.lingering_thoughts = ["昨晚没问清的那句"]
        mind.notebook.undercurrents = ["过时的旧担忧"]
        mind.notebook.counterpart_threads = ["他正在赶组会PPT"]
        mind.notebook.concrete_anchors = [
            "[11-20] 今天下午三点交文学社秋季征文报名表",
            "[11-20] 下周二跟周祺去借古籍影印本",
            "[11-20] 帮食堂窗口阿姨顺手带个回执单",
        ]
        await river.sync_idioculture_memories(mind.notebook.idioculture, now=t0, supersede_removed=True)
        store.save_notebook(mind.notebook, at=t0)

        # 2. Anchor exit (`resolved_anchor_keyword` str + list) clears concrete_anchors AND early-completes prospective!
        await mind._apply_notebook_update(
            MindAction(
                messages=[],
                notebook_update={"resolved_anchor_keyword": "文学社秋季征文报名表"},
            ),
            now_cst=t0 + timedelta(minutes=20),
            wakeup_kind="inbound_qq",
        )
        assert all("报名表" not in a for a in mind.notebook.concrete_anchors)
        assert any("古籍影印本" in a for a in mind.notebook.concrete_anchors)
        # Prospective countdown stopped, YET underlying episodic memory text stays active in MemoryRiver!
        assert not river.prospective_countdown_cues(t0 + timedelta(hours=1))
        active_mems = store.all_active_memories(limit=50)
        signup_mem = [m for m in active_mems if m.mem_id == "mem:prosp-signup"]
        assert len(signup_mem) == 1
        assert signup_mem[0].prospective_at is None
        assert "报名表" in signup_mem[0].text

        # List form of resolved_anchor_keyword + non-matching guard
        await mind._apply_notebook_update(
            MindAction(
                messages=[],
                notebook_update={"resolved_anchor_keyword": ["回执单"]},
            ),
            now_cst=t0 + timedelta(minutes=25),
            wakeup_kind="inbound_qq",
        )
        assert mind.notebook.concrete_anchors == ["[11-20] 下周二跟周祺去借古籍影印本"]

        # 3. Call 1: 7d solo consolidation (0 user msgs, >=5 solo experiences) retires semantic_repertoire
        #    + clears [] self_narrative & keep_undercurrents, while respecting solo protection on
        #    stable_portrait / idioculture / counterpart_threads / keep_lingering_thoughts!
        t_solo = t0 + timedelta(days=8)
        for idx in range(5):
            store.add_world_event(
                WorldEvent(
                    event_id=f"we:solo-a1-{idx}",
                    occurred_at=t0 + timedelta(days=idx),
                    causal_weight="causal" if idx == 0 else "ambient",
                    summary=f"独处整理书架发现去年夹在诗集里的老明信片与日常#{idx}",
                )
            )
        ran1 = await mind.consolidate_long_term_memory(now=t_solo, force=False)
        assert ran1 is True
        assert mind.notebook.self_narrative == []
        assert mind.notebook.undercurrents == []
        assert mind.notebook.stable_portrait == ["老印象：说话总绕弯子"]
        assert mind.notebook.idioculture == ["半夜不睡书店暗号"]
        assert mind.notebook.counterpart_threads == ["他正在赶组会PPT"]
        assert mind.notebook.lingering_thoughts == ["昨晚没问清的那句"]
        sem_active = store.all_active_memories_by_kind(("semantic_repertoire",), limit=20)
        assert len(sem_active) == 1
        assert "旧诗集" in sem_active[0].text
        with store._lock:
            retired_row = store._conn.execute(
                "SELECT superseded_by FROM episodic_memories WHERE text LIKE '%群聊秒回%'"
            ).fetchone()
        assert retired_row is not None
        assert retired_row["superseded_by"] == f"retired:{t_solo.strftime('%Y%m%d')}"

        # 4. Call 2: chat consolidation with >=3 user msgs & >=6 total msgs clears
        #    stable_portrait/idioculture/lingering/counterpart via [], AND marks old idioculture
        #    rows in episodic_memories superseded! None preserves self_narrative!
        t_chat = t_solo + timedelta(days=8)
        for i, txt in enumerate(["最近在忙什么", "周末去散步呀", "那我周六来找你"]):
            day_dt = t_solo + timedelta(days=i + 1)
            store.add_message(ChatMessage(id=None, speaker="user", text=txt, at=day_dt))
            store.add_message(ChatMessage(id=None, speaker="self", text="好呀到时候一起去", at=day_dt + timedelta(minutes=2)))
        mind.notebook.self_narrative = ["还想留着的想法"]
        store.save_notebook(mind.notebook, at=t_chat - timedelta(hours=1))
        ran2 = await mind.consolidate_long_term_memory(now=t_chat, force=False)
        assert ran2 is True
        assert mind.notebook.stable_portrait == []
        assert mind.notebook.idioculture == []
        assert mind.notebook.lingering_thoughts == []
        assert mind.notebook.counterpart_threads == []
        assert mind.notebook.self_narrative == ["还想留着的想法"]  # None preserved!
        assert store.all_active_memories_by_kind(("idioculture",), limit=20) == []
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a2_sleep_reconsolidation_privacy_anchor_unload_and_page_turn() -> None:
    """Commit A2 boundaries:
    1) Working-memory sleep metabolism keeps <8h pre-sleep thoughts once, sinks >=8h thoughts &
       transient same-day counterpart threads to MemoryRiver preserving `known_by` privacy.
    2) Recalled River memories re-entering working memory touch/update timestamp cleanly without duplication.
    3) Overnight-past concrete schedule anchors unload cleanly from foreground while staying in MemoryRiver.
    4) `select_native_history_messages` stays byte-locked within the same waking epoch and smoothly
       turns pages across `last_sleep_reset_at`, retaining <=6 pre-sleep read msgs + ALL unread bursts.
    """
    from companion_daemon.mind_v3.clock import FakeClock
    from companion_daemon.mind_v3.models import EpisodicMemory, MindAction
    from companion_daemon.mind_v3.store import select_native_history_messages

    cfg = _make_config()
    store = MindV3Store(":memory:")
    river = MemoryRiver(cfg, store)
    try:
        mind = MindCore(cfg, store, river, FakeLLMClient([]))  # type: ignore[arg-type]
        day1_am = _cst(2026, 11, 20, 14, 0)
        day1_late_chat = _cst(2026, 11, 20, 23, 50)
        day1_late_solo = _cst(2026, 11, 20, 23, 55)
        day2_wake = _cst(2026, 11, 21, 7, 30)
        day3_wake = _cst(2026, 11, 22, 7, 30)

        # Pre-seed private schedule + old private River memory for ToM fail-closed & River -> Work reconsolidation test
        old_mem = EpisodicMemory(
            mem_id="mem:waipo-record",
            kind="episodic_world",
            text="去年整理旧书桌发现抽屉里压着外婆旧病历单",
            occurred_at=day1_am - timedelta(days=15),
            known_by={"self"},
        )
        priv_hosp = EpisodicMemory(
            mem_id="mem:priv-hosp",
            kind="episodic_world",
            text="昨天悄悄去校医院查了血常规等结果",
            occurred_at=day1_am - timedelta(days=2),
            known_by={"self"},
        )
        book_prosp = EpisodicMemory(
            mem_id="mem:bookshop-prosp",
            kind="episodic_world",
            text="明天下午给嘉兴老街书店寄一本绝版散文集",
            occurred_at=day1_am,
            known_by={"self"},
            prospective_at=day2_wake + timedelta(hours=7),
        )
        store.add_memory(old_mem)
        store.add_memory(priv_hosp)
        store.add_memory(book_prosp)

        # Unrelated event sharing proper noun "嘉兴老街书店" MUST NOT cancel book_prosp!
        assert river.complete_matching_prospective(["把嘉兴老街书店门口坏掉的旧灯牌拆下来换新"], now=day1_am) == 0
        assert any("绝版散文集" in c for c in river.prospective_countdown_cues(day2_wake))

        # Private {"self"} memory recalled silently into lingering_thoughts during inbound_qq (without voicing it)
        # MUST preserve known_by={"self"} and never duplicate as {"self", "user"} on sleep!
        await mind._apply_notebook_update(
            MindAction(messages=["没事我刚才在找东西"], notebook_update={"add_lingering_thought": "昨天悄悄去校医院查了血常规等结果还没出"}),
            now_cst=day1_am + timedelta(minutes=5),
            wakeup_kind="inbound_qq",
        )

        # Add working-memory items at distinct times & scopes
        await mind._apply_notebook_update(
            MindAction(messages=["好呀"], notebook_update={"add_lingering_thought": "上午图书馆遇到的学姐还没还书签"}),
            now_cst=day1_am,
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(
                messages=["先不说了"],
                notebook_update={
                    "update_counterpart_thread": "今晚要去东门驿站取大箱子",
                    "new_concrete_anchor": [
                        "今天下午三点交文学社报名表",
                        "明天下午两点去打印店取装订好的资料",
                        "他说最近很喜欢老街巷口那家芝麻糊",
                        "他说自己晚上九点后不喝咖啡",
                        "今天天气冷得很快",
                        "11月25日交现代文学期末论文",
                        "他生日是12月5日",
                    ],
                },
            ),
            now_cst=day1_am,
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(messages=["好"], notebook_update={"update_counterpart_thread": "这周都在熬夜赶考研复试材料"}),
            now_cst=day1_am + timedelta(minutes=10),
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(messages=["晚安"], notebook_update={"add_lingering_thought": "刚才他突然说下周要出差有点措手不及"}),
            now_cst=day1_late_chat,
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(messages=[], notebook_update={"add_lingering_thought": "爸爸在电话里那声叹气一直没接上话"}),
            now_cst=day1_late_solo,
            wakeup_kind="solitary",
        )
        # River -> Work reconsolidation: solitary reflection recalls existing private memory into lingering_thoughts
        await mind._apply_notebook_update(
            MindAction(messages=[], notebook_update={"add_lingering_thought": "去年整理旧书桌发现抽屉里压着外婆旧病历单，刚才又想起来"}),
            now_cst=day1_am + timedelta(minutes=20),
            wakeup_kind="solitary",
        )
        touched_row = [m for m in store.all_active_memories(limit=50) if m.mem_id == "mem:waipo-record"][0]
        assert touched_row.occurred_at == day1_am + timedelta(minutes=20)

        # Anchor-table setup for Day 2 check
        assert any("文学社报名表" in a for a in mind.notebook.concrete_anchors)
        assert any("打印店" in a for a in mind.notebook.concrete_anchors)

        # Sleep 1 (Day 2 07:30):
        # - <8h pre-sleep thoughts (23:50 & 23:55) SURVIVE overnight
        # - >=8h daytime chat thought (14:00) & solitary reconsolidated thought (14:20) SINK cleanly!
        # - >=8h transient same-day counterpart thread ("今晚") SINKS; ongoing thread ("这周") STAYS
        # - Yesterday's "文学社报名表" UNLOADS from concrete_anchors; today's "明天（11-21）打印店" & timeless "芝麻糊" STAY
        mind.apply_sleep_homeostasis(now=day2_wake, slept_well=True)
        assert all("还书签" not in t for t in mind.notebook.lingering_thoughts)
        assert all("外婆旧病历单" not in t for t in mind.notebook.lingering_thoughts)
        assert any("下周要出差" in t for t in mind.notebook.lingering_thoughts)
        assert any("那声叹气" in t for t in mind.notebook.lingering_thoughts)
        assert all("东门驿站" not in c for c in mind.notebook.counterpart_threads)
        assert any("考研复试" in c for c in mind.notebook.counterpart_threads)
        assert all("文学社报名表" not in a for a in mind.notebook.concrete_anchors)
        assert any("打印店" in a for a in mind.notebook.concrete_anchors)
        assert any("芝麻糊" in a for a in mind.notebook.concrete_anchors)
        assert any("九点后不喝咖啡" in a for a in mind.notebook.concrete_anchors)
        assert any("天气冷" in a for a in mind.notebook.concrete_anchors)
        assert any("11月25日交现代文学期末论文" in a for a in mind.notebook.concrete_anchors)
        assert any("生日是12月5日" in a for a in mind.notebook.concrete_anchors)
        # Permanent dated fact stays intact even AFTER 12月5日 passes!
        assert not mind._is_overnight_expired_anchor("[11-20 14:00] 他生日是12月5日", _cst(2026, 12, 6, 7, 30))
        # Zero duplicate created for reconsolidated memory!
        waipo_rows = [m for m in store.all_active_memories(limit=50) if "外婆旧病历单" in m.text]
        assert len(waipo_rows) == 1 and waipo_rows[0].known_by == {"self"}
        # "还书签" kept {"self", "user"} scope; private recalled hospital check stayed {"self"} with zero duplicate!
        assert any("还书签" in m.text and "user" in m.known_by for m in store.all_active_memories(limit=50))
        hosp_rows = [m for m in store.all_active_memories(limit=50) if "校医院查了血常规" in m.text]
        assert len(hosp_rows) == 1 and hosp_rows[0].known_by == {"self"}
        assert any("文学社报名表" in m.text for m in store.all_active_memories(limit=50))

        # Sleep 2 (Day 3 07:30): yesterday's kept thoughts (>=8h) sink with strict ToM privacy + Day-2 "打印店" unloads!
        mind.apply_sleep_homeostasis(now=day3_wake, slept_well=True)
        assert mind.notebook.lingering_thoughts == []
        assert all("打印店" not in a for a in mind.notebook.concrete_anchors)
        assert any("芝麻糊" in a for a in mind.notebook.concrete_anchors)
        assert any("九点后不喝咖啡" in a for a in mind.notebook.concrete_anchors)
        assert any("天气冷" in a for a in mind.notebook.concrete_anchors)
        assert any("11月25日交现代文学期末论文" in a for a in mind.notebook.concrete_anchors)
        assert any("生日是12月5日" in a for a in mind.notebook.concrete_anchors)
        # Permanent dated fact stays intact even AFTER 12月5日 passes!
        assert not mind._is_overnight_expired_anchor("[11-20 14:00] 他生日是12月5日", _cst(2026, 12, 6, 7, 30))
        sigh_mems = [m for m in store.all_active_memories(limit=50) if "那声叹气" in m.text]
        trip_mems = [m for m in store.all_active_memories(limit=50) if "下周要出差" in m.text]
        assert len(sigh_mems) == 1 and sigh_mems[0].known_by == {"self"}
        assert len(trip_mems) == 1 and trip_mems[0].known_by == {"self", "user"}
        assert river.detect_prior_knowledge_mismatch("你爸爸电话里那声叹气是怎么回事呀") is not None

        # 4. Cross-sleep conversation page-turn vs daytime KV cache anchor lock
        store.save_kv("last_sleep_reset_at", _cst(2026, 11, 20, 8, 0).isoformat(), at=day1_am)
        first_id = store.add_message(ChatMessage(id=None, speaker="user", text="早0", at=_cst(2026, 11, 20, 9, 0)))
        store.add_message(ChatMessage(id=None, speaker="self", text="早0答", at=_cst(2026, 11, 20, 9, 1)))
        for idx in range(1, 8):
            t_u = _cst(2026, 11, 20, 9 + idx, 0)
            store.add_message(ChatMessage(id=None, speaker="user", text=f"旧聊问{idx}", at=t_u))
            store.add_message(ChatMessage(id=None, speaker="self", text=f"旧聊答{idx}", at=t_u + timedelta(minutes=2)))
        store.save_kv("native_history_anchor_id", first_id, at=day1_am)

        # Same waking epoch: anchor stays 100% locked!
        vis_same, _ = select_native_history_messages(
            store, now_cst=_cst(2026, 11, 20, 22, 0), is_inbound=True, persist_anchor=True
        )
        assert int(store.load_kv("native_history_anchor_id")) == first_id
        assert len(vis_same) == 16

        # Cross sleep + 3 unread morning bursts -> anchor moves forward keeping 1-2 turns (<=6 read) + ALL 3 unread!
        store.save_kv("last_sleep_reset_at", day2_wake.isoformat(), at=day2_wake)
        for b_i in range(3):
            store.add_message(
                ChatMessage(
                    id=None,
                    speaker="user",
                    text=f"早安未读第{b_i}条",
                    at=day2_wake + timedelta(minutes=10 + b_i * 15),
                )
            )
        # persist_anchor=False peek does NOT mutate kv_state
        _, _ = select_native_history_messages(
            store, now_cst=day2_wake + timedelta(hours=1), is_inbound=True, persist_anchor=False
        )
        assert int(store.load_kv("native_history_anchor_id")) == first_id

        # persist_anchor=True page-turns cleanly
        hist_msgs, latest_burst = mind._build_native_chat_history(
            now_cst=day2_wake + timedelta(hours=1), is_inbound=True
        )
        new_anchor = int(store.load_kv("native_history_anchor_id"))
        assert new_anchor > first_id
        joined_hist = "\n".join(m["content"] for m in hist_msgs)
        assert "旧聊问0" not in joined_hist and "早0" not in joined_hist
        assert "旧聊问5" in joined_hist and "旧聊问7" in joined_hist
        assert len(hist_msgs) <= 6
        assert all(f"早安未读第{b_i}条" in latest_burst for b_i in range(3))

        # 5. Round-2 A2 ToM & sleep-window checks:
        #    (a) unvoiced `<想>` thought in replied inbound `bookkeep_turns` MUST fail closed to `{"self"}`;
        #    (b) `last_sleep_window` keeps a 22:00 pre-bed worry overnight once while sinking 14:00 daytime worry!
        bk_llm = FakeLLMClient(
            [
                {
                    "notebook_update": {
                        "add_lingering_thought": "爸爸闪了腰的事先装作没事没告诉他",
                    }
                },
                {
                    "notebook_update": {
                        "add_lingering_thought": "图书馆学姐的绿色银杏书签还没找出来",
                    }
                },
            ]
        )
        mind_bk = MindCore(cfg, store, river, bk_llm, clock=FakeClock(_cst(2026, 11, 22, 22, 0)))  # type: ignore[arg-type]
        # Note: 2-char bubbles ["晚安", "没事"] MUST NOT falsely ground private thoughts containing "没事"/"晚安"!
        await mind_bk.bookkeep_turns(
            turns=[
                {
                    "at": _cst(2026, 11, 22, 22, 0).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "早点睡呀明天还要早课",
                    "inner_thought": "先别提爸爸闪了腰的事让他跟着操心",
                    "self_messages": ["晚安", "没事"],
                }
            ]
        )
        await mind_bk.bookkeep_turns(
            turns=[
                {
                    "at": _cst(2026, 11, 22, 14, 0).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "你借的绿色银杏书签找出来还给学姐了吗",
                    "inner_thought": "还没翻出来",
                    "self_messages": ["还没找着呢回头再翻翻包"],
                }
            ]
        )
        store.save_kv(
            "world_meta",
            {"last_sleep_window": {"start": "2026-11-22T23:30:00+08:00", "end": "2026-11-23T08:40:00+08:00"}},
            at=_cst(2026, 11, 23, 8, 40),
        )
        mind_bk.apply_sleep_homeostasis(now=_cst(2026, 11, 23, 8, 40), slept_well=True)
        # 22:00 pre-bed worry had only 1.5h awake (<8h) -> kept Night 1; 14:00 worry had 9.5h awake -> sunk!
        assert any("爸爸闪了腰的事" in t for t in mind_bk.notebook.lingering_thoughts)
        assert all("银杏书签" not in t for t in mind_bk.notebook.lingering_thoughts)
        bookmark_rows = [m for m in store.all_active_memories(limit=60) if "银杏书签" in m.text]
        assert len(bookmark_rows) == 1 and "user" in bookmark_rows[0].known_by

        # Night 2 sinks the unvoiced `<想>` thought -> MUST fail closed to `known_by == {"self"}`!
        store.save_kv(
            "world_meta",
            {"last_sleep_window": {"start": "2026-11-23T23:30:00+08:00", "end": "2026-11-24T08:40:00+08:00"}},
            at=_cst(2026, 11, 24, 8, 40),
        )
        mind_bk.apply_sleep_homeostasis(now=_cst(2026, 11, 24, 8, 40), slept_well=True)
        assert all("爸爸闪了腰的事" not in t for t in mind_bk.notebook.lingering_thoughts)
        father_rows = [m for m in store.all_active_memories(limit=60) if "爸爸闪了腰的事" in m.text]
        assert len(father_rows) == 1 and father_rows[0].known_by == {"self"}
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a3_ambivalent_relational_knots_and_intermittent_reinforcement_ledger() -> None:
    """Commit A3 boundaries:
    1) `render_notebook()` hides `self_narrative` by default (`include_self_narrative=True` retains it)
       and renders `relational_knots` alongside `relational_feel` (ambivalent coexistence).
    2) Updating `relational_feel` never clears `relational_knots`; routine world_event bookkeep cannot
       poison knots; `resolved_knot_keyword` & `keep_relational_knots=[]` clear knots cleanly.
    3) `_measure_multiweek_interaction_texture` rejects 3-message / single-day love-bombing after
       hot-cold oscillation (`hot_rebound_now`), and clears ONLY on >=3 healthy sessions across >=2 days.
    """
    from companion_daemon.mind_v3.mind_core import MAX_RELATIONAL_KNOTS, render_notebook
    from companion_daemon.mind_v3.models import LivingNotebook, MindAction

    # Backwards-compatible deserialization when `relational_knots` is absent
    old_nb = LivingNotebook.from_dict({"current_mood": "平静", "relational_feel": "还好"})
    assert old_nb.relational_knots == []

    cfg = _make_config()
    store = MindV3Store(":memory:")
    river = MemoryRiver(cfg, store)
    try:
        t0 = _cst(2026, 11, 20, 14, 0)
        llm = FakeLLMClient(
            [
                # Bookkeep call for routine world_event (MUST strip add_relational_knot)
                {
                    "notebook_update": {
                        "current_mood": "刚散步回来",
                        "add_relational_knot": "绝不该写入的非对话刺",
                        "relational_feel": "绝不该改写",
                    }
                },
                # Consolidation call 1 (user_new_count==0 solo): keep_relational_knots=[] MUST NOT wipe!
                {
                    "evolving_chronicle": None,
                    "semantic_repertoire_updates": [],
                    "keep_relational_knots": [],
                },
                # Consolidation call 2 (with >=3 user msgs): keep_relational_knots=[] clears cleanly!
                {
                    "evolving_chronicle": None,
                    "semantic_repertoire_updates": [],
                    "keep_relational_knots": [],
                },
            ]
        )
        mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
        mind.notebook.self_narrative = ["最近对太客气的话容易慢半拍"]
        mind.notebook.relational_feel = "一开始觉得还算聊得来"
        store.save_notebook(mind.notebook, at=t0)

        # Default foreground render omits `最近对自己的想法：`, explicit flag preserves for Dashboard/audit
        fg_nb = render_notebook(mind.notebook, now_cst=t0)
        assert "最近对自己的想法" not in fg_nb
        assert "慢半拍" not in fg_nb
        full_nb = render_notebook(mind.notebook, now_cst=t0, include_self_narrative=True)
        assert "最近对自己的想法：" in full_nb and "慢半拍" in full_nb

        # Add ambivalent knots + update relational_feel to warm -> BOTH coexist!
        await mind._apply_notebook_update(
            MindAction(
                messages=["哼那就算了吧"],
                notebook_update={"add_relational_knot": "前天把我消息晾了十几个小时才敷衍回一句嗯"},
            ),
            now_cst=t0 + timedelta(hours=1),
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(
                messages=["好呀周五见"],
                notebook_update={
                    "add_relational_knot": "刚约好周五傍晚去逛旧书店心里轻轻跳了一下",
                    "relational_feel": "此刻逗我笑得挺松快，但也还在留神他的节奏",
                },
            ),
            now_cst=t0 + timedelta(hours=2),
            wakeup_kind="inbound_qq",
        )
        # Capped at MAX_RELATIONAL_KNOTS == 3
        await mind._apply_notebook_update(
            MindAction(messages=["哈哈"], notebook_update={"add_relational_knot": "第三条小疙瘩瞬间"}),
            now_cst=t0 + timedelta(hours=3),
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(messages=["嗯"], notebook_update={"add_relational_knot": "第四条最新瞬间"}),
            now_cst=t0 + timedelta(hours=4),
            wakeup_kind="inbound_qq",
        )
        assert len(mind.notebook.relational_knots) == MAX_RELATIONAL_KNOTS
        assert all("晾了十几个小时" not in k for k in mind.notebook.relational_knots)  # FIFO capped at 3

        # Re-add the cold-shoulder knot and resolve via paraphrase cue without touching relational_feel
        await mind._apply_notebook_update(
            MindAction(messages=["嗯"], notebook_update={"add_relational_knot": "前天消息晾了十几个小时才敷衍回一句"}),
            now_cst=t0 + timedelta(hours=5),
            wakeup_kind="inbound_qq",
        )
        rendered_amb = render_notebook(mind.notebook, now_cst=t0 + timedelta(hours=5))
        assert "此刻逗我笑得挺松快" in rendered_amb
        assert "前天消息晾了十几个小时" in rendered_amb

        await mind._apply_notebook_update(
            MindAction(messages=["摊开聊了"], notebook_update={"resolved_knot_keyword": "消息晾十几个小时敷衍"}),
            now_cst=t0 + timedelta(hours=6),
            wakeup_kind="inbound_qq",
        )
        assert all("晾了十几个小时" not in k for k in mind.notebook.relational_knots)
        assert any("第四条最新瞬间" in k for k in mind.notebook.relational_knots)

        # Routine world_event bookkeep cannot smuggle knot changes
        await mind.bookkeep_turns(
            turns=[
                {
                    "at": (t0 + timedelta(hours=7)).isoformat(),
                    "wakeup_kind": "world_event",
                    "user_text": "散步路过银杏道",
                    "inner_thought": "风好舒服",
                    "self_messages": [],
                }
            ]
        )
        assert all("绝不该写入" not in k for k in mind.notebook.relational_knots)

        # Solo consolidation (force=False, 0 user msgs) MUST NOT wipe knots, while chat consolidation [] clears!
        for idx in range(5):
            from companion_daemon.mind_v3.models import WorldEvent

            store.add_world_event(
                WorldEvent(
                    event_id=f"we:a3-solo-{idx}",
                    occurred_at=t0 + timedelta(days=idx + 1),
                    causal_weight="ambient",
                    summary=f"独处生活记录#{idx}",
                )
            )
        t_c1 = t0 + timedelta(days=8)
        assert await mind.consolidate_long_term_memory(now=t_c1, force=False) is True
        assert any("第四条最新瞬间" in k for k in mind.notebook.relational_knots)

        for idx, txt in enumerate(["你在干嘛呢", "我错了别气了", "周末一起逛逛吧"]):
            dt = t_c1 + timedelta(days=idx + 1)
            store.add_message(ChatMessage(id=None, speaker="user", text=txt, at=dt))
            store.add_message(ChatMessage(id=None, speaker="self", text="看情况再说吧", at=dt + timedelta(minutes=2)))
        assert await mind.consolidate_long_term_memory(now=t_c1 + timedelta(days=7), force=False) is True
        assert mind.notebook.relational_knots == []

        # 3. Intermittent reinforcement bidirectional ledger (blocks love-bomb erasure, recovers only cross-day)
        store._conn.execute("DELETE FROM messages")
        base = _cst(2026, 6, 1, 20, 0)

        def _m(day: int, hour: int, speaker: str, text: str, minute: int = 0) -> datetime:
            ts = base + timedelta(days=day - 1, hours=hour - 20, minutes=minute)
            store.add_message(ChatMessage(id=None, speaker=speaker, text=text, at=ts))
            return ts

        # Warm baseline
        _m(1, 20, "user", "我看了你推的那本旧小说，结尾那段车站重逢写得太克制了")
        _m(1, 20, "self", "对吧那段我当时翻了三遍，越克制反而后劲越大")
        _m(3, 21, "user", "今晚从老街回来路上看到一只橘猫蹲在书店灯牌下面")
        _m(3, 21, "self", "哈哈哈是不是胖得连脖子都看不见那只")
        # Cold Episode #1
        _m(5, 19, "self", "今天去图书馆把那套散文集借齐了还给你留了一本")
        _m(6, 22, "user", "嗯 刚看到")
        _m(6, 22, "self", "好哦忙你的")
        # Warm love-bomb + Cold Episode #2 (>36h after #1)
        _m(9, 23, "user", "睡了吗刚走夜路忽然特别想跟你说话，这几天真的累懵了")
        _m(9, 23, "self", "行吧早点回去休息")
        t_cold2 = _m(11, 14, "user", "行吧哈哈")
        assert mind._measure_multiweek_interaction_texture(now_cst=t_cold2 + timedelta(minutes=1)) is not None
        # Adversarial Case A: immediate 3>=18-char hot love-bomb messages in 1 burst on Day 11!
        _m(11, 18, "user", "真的太对不起了这几天项目刚上线我脑子全是浆糊完全没顾上手机", minute=0)
        _m(11, 18, "user", "刚才认真把之前聊的翻了一遍越想越觉得自己混蛋想补偿你", minute=10)
        t_bomb1 = _m(11, 18, "user", "周末无论如何空出来整天陪你去逛愚园路旧书店好不好", minute=25)
        cue_bomb = mind._measure_multiweek_interaction_texture(now_cst=t_bomb1 + timedelta(minutes=1))
        assert cue_bomb is not None
        assert "简短回几个字" in cue_bomb and "突然密集转热" in cue_bomb
        assert "%" not in cue_bomb and "冷热落差" not in cue_bomb

        # Adversarial Case B: 3 separate sessions >=4h apart ALL on ONE single calendar day (Day 12)!
        _m(12, 8, "user", "早安呀昨晚睡得好不好我今天提前出门给你带杯拿铁好不好")
        _m(12, 8, "self", "早，不用了宿舍楼下有")
        _m(12, 14, "user", "中午吃饭了吗我这边刚好开完会想到你刚说的那个展签")
        _m(12, 14, "self", "刚吃完回宿舍")
        t_same_day3 = _m(12, 20, "user", "晚上风凉别忘了穿外套我随时都在手机旁等你消息")
        _m(12, 20, "self", "好知道了")
        assert mind._measure_multiweek_interaction_texture(now_cst=t_same_day3 + timedelta(minutes=5)) is not None

        # Multi-day steady recovery (>=3 healthy sessions spanning >=2 distinct calendar days): clears!
        _m(13, 21, "user", "今天提前忙完下班了，明天去书店的事我把时间全空出来")
        _m(13, 21, "self", "行呀那明天下午三点见")
        _m(15, 20, "user", "昨天拍的那张窗台老银杏照片修好了发你看看喜不喜欢")
        _m(15, 20, "self", "好看哎光影正好")
        t_steady = _m(17, 19, "user", "今晚校门口那家桂花酒酿圆子开着门你要不要顺路带一碗")
        assert mind._measure_multiweek_interaction_texture(now_cst=t_steady + timedelta(minutes=1)) is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_track_a_wave4_r3_cot_inline_speak_solitary_inner_tags_and_episodic_date_anchoring() -> None:
    """Locks the 3 empirical Wave 4 R3 deterministic fixes (plus reverse invariants):
    1) Unclosed `<想>` CoT quoting inline `<说>` / `[联网查]` (or unclosed `<说>` meta-CoT)
       NEVER leaks into `messages`, returns `parse_ok=False`, and triggers `think()` retry;
    2) Standalone `[已知标签]` lines inside `<想>...</想>` (e.g. `solitary_reflect`) are
       extracted into `notebook_update`/actions and stripped from `inner_thought`, while
       non-tag brackets & inline tag prose inside `<想>` remain untouched;
    3) `MemoryRiver.add_episodic` (when `kind != 'prehistory'`), `correct_fact`, and
       `archive_sunk_working_memory` anchor relative dates (`明天` -> `明天（11-27）`) idempotently.
    """
    # 1A. Reproducer (wave4_hy4/full_trace.md:191-194): truncated unclosed <想> with inline <说> + [联网查]
    cot_inline = (
        "<想>他这回倒是接上后半句了，问开学。\n\n"
        "我需要输出格式：<说>每换行一个气泡，或动作标记。可以只发一条或两条。也可以 [联网查] 再查关键词？"
    )
    act_cot1, ok_cot1 = parse_plain_tag_action(cot_inline)
    assert ok_cot1 is False
    assert act_cot1.messages == []
    assert act_cot1.web_search_query is None
    assert "每换行一个气泡" in act_cot1.inner_thought

    # 1B. Variant: unclosed <说> starting on its own line with meta-CoT tokens -> rejected cleanly
    cot_newline_open = (
        "<想>思考中\n我需要输出格式：\n"
        "<说>每换行一个气泡，或动作标记。可以只发一条或两条。"
    )
    act_cot2, ok_cot2 = parse_plain_tag_action(cot_newline_open)
    assert ok_cot2 is False
    assert act_cot2.messages == []

    # 1C. Variant: no <想> tag at all, inline <说> mid-sentence -> rejected cleanly
    cot_no_think = "我需要输出格式：<说>每换行一个气泡，或动作标记"
    act_cot3, ok_cot3 = parse_plain_tag_action(cot_no_think)
    assert ok_cot3 is False
    assert act_cot3.messages == []

    # 1D. Reverse invariants: normal prose mentioning "气泡水" & "[那家店]" and valid unclosed <想> + standalone <说>
    normal_prose = "<想>刚才路过便利店买了瓶气泡水，想起[那家店]的店员挺逗</想>\n<说>\n哈哈确实\n气泡水还挺解腻\n</说>"
    act_norm, ok_norm = parse_plain_tag_action(normal_prose)
    assert ok_norm is True
    assert act_norm.messages == ["哈哈确实", "气泡水还挺解腻"]
    assert "[那家店]" in act_norm.inner_thought

    unclosed_valid = "<想>先简单回他一句\n<说>\n大概九月中旬吧"
    act_uval, ok_uval = parse_plain_tag_action(unclosed_valid)
    assert ok_uval is True
    assert act_uval.messages == ["大概九月中旬吧"]
    assert act_uval.inner_thought == "先简单回他一句"

    # 2A. Reproducer (hot_cold_10d_hy4/day_05.json): standalone [已知标签] lines inside <想>...</想>
    sol_inner_tags = (
        "<想>怎么又到十一点一刻了……先把明天去图书馆改过渡句记着。\n\n"
        "刚才我在想是不是该 [联网查] 一下引文，后来决定明天翻原书；[11-28] 借书证也收好了。\n\n"
        "[挂念] 热美式和小书签还悬着，没摊开也没消\n"
        "[心境] 没劲，不想追着问，有点堵\n"
        "[现实去做] 手机扣着，洗脸睡觉，明天去图书馆改过渡句\n"
        "[还没放下] 1~3天后｜连着三天这样收尾，那点“咦”大概还会回想\n"
        "[对他的感觉] 还是熟，抬杠也顺，但这几天会先往回缩半步\n"
        "</想>"
    )
    act_sol, ok_sol = parse_plain_tag_action(sol_inner_tags)
    assert ok_sol is True
    assert act_sol.messages == []
    assert act_sol.web_search_query is None  # inline `[联网查]` mid-sentence NOT treated as tag!
    assert "[11-28] 借书证也收好了" in act_sol.inner_thought  # non-tag bracket stays in inner_thought!
    for marker in ("[挂念]", "[心境]", "[现实去做]", "[还没放下]", "[对他的感觉]"):
        assert marker not in act_sol.inner_thought
    assert act_sol.notebook_update["add_lingering_thought"] == "热美式和小书签还悬着，没摊开也没消"
    assert act_sol.notebook_update["current_mood"] == "没劲，不想追着问，有点堵"
    assert act_sol.notebook_update["relational_feel"] == "还是熟，抬杠也顺，但这几天会先往回缩半步"
    assert act_sol.life_intention == "手机扣着，洗脸睡觉，明天去图书馆改过渡句"
    assert act_sol.raw.get("solitary_revisit_minutes") == 4320
    assert "那点“咦”大概还会回想" in str(act_sol.raw.get("solitary_revisit_note") or "")

    # 2B. Reverse: `reasoning_content` (outside `<想>`) mentioning `[心境]` MUST NOT hijack notebook_update!
    act_r_iso, ok_r_iso = parse_plain_tag_action(
        "<想>先正常回他</想>\n<说>\n行呀\n</说>",
        reasoning="[心境] 假装被CoT影响\n思考结束",
    )
    assert ok_r_iso is True
    assert act_r_iso.messages == ["行呀"]
    assert act_r_iso.notebook_update == {}

    # 1E & 2C. End-to-end MindCore.think() retry + MindCore.solitary_reflect() persistence
    store = MindV3Store(":memory:")
    try:
        cfg = replace(_make_config(), mind_output_mode="plain_tags")
        river = MemoryRiver(cfg, store)

        class _PlainRetryStubLLM:
            provider = "tokenhub"
            model = "hy4"

            def __init__(self) -> None:
                self.replies = [
                    cot_inline,
                    "<想>先简单回他一下</想>\n<说>\n大概九月中旬返校吧\n</说>",
                    sol_inner_tags,
                ]
                self.purposes: list[str] = []

            async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
                self.purposes.append(str(kwargs.get("purpose") or ""))
                reply = self.replies.pop(0)
                return reply, "", CallTelemetry(
                    recorded_at=_cst(2026, 8, 20, 15, 58),
                    provider="tokenhub",
                    model="hy4",
                    purpose=str(kwargs.get("purpose") or ""),
                    latency_ms=10,
                    prompt_tokens=100,
                    cache_hit_tokens=80,
                    completion_tokens=40,
                    cost_cny=0.0,
                )

            async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
                return {}, CallTelemetry(
                    recorded_at=_cst(2026, 8, 20, 15, 58),
                    provider="deepseek",
                    model="deepseek-chat",
                    purpose="json",
                    latency_ms=10,
                    prompt_tokens=50,
                    cache_hit_tokens=0,
                    completion_tokens=10,
                    cost_cny=0.0,
                )

        stub_llm = _PlainRetryStubLLM()
        mind = MindCore(cfg, store, river, stub_llm)  # type: ignore[arg-type]
        act_think, _ = await mind.think(
            now=_cst(2026, 8, 20, 15, 58),
            wakeup_kind="inbound_qq",
            world_block="在家看手机",
            qq_feed_block="[15:58] 林川：你们几号开学？",
            query_hint="你们几号开学？",
        )
        assert act_think.messages == ["大概九月中旬返校吧"]
        assert "mind_v3_inbound_qq_retry" in stub_llm.purposes

        sol_res = await mind.solitary_reflect(
            now=_cst(2026, 11, 30, 23, 15),
            world_block="上海宿舍安静",
            reason_hint="睡前走神",
        )
        assert sol_res["notebook_update"]["current_mood"] == "没劲，不想追着问，有点堵"
        assert any("热美式和小书签" in lt for lt in mind.notebook.lingering_thoughts)
        assert sol_res["revisit_minutes"] == 4320
        saved_journal = store.load_kv("solitary_reflections") or []
        assert saved_journal and "[挂念]" not in saved_journal[-1]["thought"]
        assert saved_journal[-1]["updates"]["current_mood"] == "没劲，不想追着问，有点堵"

        # 3. Episodic memory relative-date anchoring (repro: week1_wave4_hy4 Day 4 `明天下午三点`)
        d1_night = _cst(2026, 11, 26, 23, 15)
        ep = await river.add_episodic(
            kind="counterpart_fact",
            text="和对方约好明天下午三点一起核对一下比赛报名表里的文案和附件",
            occurred_at=d1_night,
            known_by={"self", "user"},
            prospective_at=_cst(2026, 11, 27, 15, 0),
            embed=False,
        )
        assert ep.text == "和对方约好明天（11-27）下午三点一起核对一下比赛报名表里的文案和附件"

        # Idempotent on already-anchored text & exempt for prehistory
        ep_idem = await river.add_episodic(
            kind="counterpart_fact",
            text=ep.text,
            occurred_at=d1_night,
            known_by={"self", "user"},
            embed=False,
        )
        assert ep_idem.text == ep.text
        assert "（11-27）（11-27）" not in ep_idem.text

        ep_pre = await river.add_episodic(
            kind="prehistory",
            text="明天去嘉兴老街看书店",
            occurred_at=d1_night,
            known_by={"self"},
            embed=False,
        )
        assert ep_pre.text == "明天去嘉兴老街看书店"

        # Evergreen/non-episodic kinds remain un-stamped & `sync_idioculture_memories` stays idempotent
        for non_ep_kind, sample_txt in (
            ("idioculture", "今晚月亮真圆"),
            ("life_chapter", "2026年11月：今天起把作息调回十一点半前睡"),
            ("semantic_repertoire", "明天会更好这种话听听就算"),
        ):
            non_ep = await river.add_episodic(
                kind=non_ep_kind,
                text=sample_txt,
                occurred_at=d1_night,
                known_by={"self"},
                embed=False,
            )
            assert non_ep.text == sample_txt
        # Clear `idioculture` row above, then sync `今晚月亮真圆` 3x -> strictly 1 active row!
        for row in store.all_active_memories_by_kind(("idioculture",), limit=20):
            store.supersede_memory(row.mem_id, "test:clear")
        for _ in range(3):
            await river.sync_idioculture_memories(["今晚月亮真圆"], now=d1_night, supersede_removed=True)
        synced_idio = store.all_active_memories_by_kind(("idioculture",), limit=20)
        assert [m.text for m in synced_idio] == ["今晚月亮真圆"]

        # `correct_fact` and `archive_sunk_working_memory` anchor relative dates too
        corrected = river.correct_fact(
            "比赛报名表",
            "和对方改约后天上午十点核对比赛报名表",
            now=d1_night,
        )
        assert "后天（11-28）" in corrected.text
        assert corrected.prospective_at == _cst(2026, 11, 28, 10, 0)

        # `MindCore._apply_notebook_update` keeps `mind.notebook.concrete_anchors`, SQLite notebook,
        # and `MemoryRiver` aligned on anchored `correct_fact` text!
        await mind._apply_notebook_update(
            MindAction(
                messages=["行，那明早弄"],
                notebook_update={"new_concrete_anchor": "明天下午核对展览文案"},
            ),
            now_cst=d1_night,
            wakeup_kind="inbound_qq",
        )
        await mind._apply_notebook_update(
            MindAction(
                messages=["改期了"],
                notebook_update={
                    "correct_fact": {
                        "old_keyword": "展览文案",
                        "new_text": "改约大后天上午十点核对展览文案",
                    }
                },
            ),
            now_cst=d1_night,
            wakeup_kind="inbound_qq",
        )
        assert any("大后天（11-29）" in a for a in mind.notebook.concrete_anchors)
        assert any("大后天（11-29）" in a for a in store.load_notebook().concrete_anchors)
        assert any(
            m.text == "改约大后天（11-29）上午十点核对展览文案"
            for m in store.all_active_memories(limit=50)
        )

        archived, created = river.archive_sunk_working_memory(
            "明天去图书馆还那本史料笔记",
            kind="episodic_world",
            occurred_at=d1_night,
            known_by={"self"},
        )
        assert created is True and archived is not None
        assert "明天（11-27）" in archived.text

        # Day 4 recall surfaces concrete calendar anchor instead of stale bare `明天`
        recalled_d4 = await river.spontaneous_recall("比赛报名表核对怎么样了", now=_cst(2026, 11, 29, 22, 20))
        assert any("11-27" in line or "11-28" in line for line in recalled_d4)
    finally:
        store.close()


