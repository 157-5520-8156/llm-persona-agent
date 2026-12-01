"""Offline unit tests for Mind v3 Ring 2: ExternalFeedsClient & WorldEngine.

Uses :memory: SQLite, stub LLM, and httpx.MockTransport — ZERO live network calls.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from companion_daemon.mind_v3.clock import FakeClock
from companion_daemon.mind_v3.config import MindV3Config
from companion_daemon.mind_v3.external_feeds import (
    BILIBILI_POPULAR_URL,
    ExternalFeedsClient,
    FeedItem,
    filter_fresh_feed_items,
    format_shanghai_weather,
)
from companion_daemon.mind_v3.models import (
    SHANGHAI_TZ,
    ChatMessage,
    EmbodiedState,
    EmbodiedTransitionProposal,
    WorldEvent,
)
from companion_daemon.mind_v3.store import MindV3Store
from companion_daemon.mind_v3.world_engine import (
    _MACRO_HORIZON_SYSTEM_PROMPT,
    WorldEngine,
    compute_biographical_stage,
)


def _make_config() -> MindV3Config:
    return MindV3Config(
        primary_provider="deepseek",
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url="http://127.0.0.1:7890",
        db_path=Path(":memory:"),
        prehistory_db_path=Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=Path("/nonexistent/character.yaml"),
        sticker_vault_dir=Path("/nonexistent/stickers"),
        bge_base_url="http://127.0.0.1:8190/v1",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="123456",
        counterpart_name="对方",
        feed_poll_interval_seconds=1800.0,
    )


class _StubLLM:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "purpose": purpose,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        payload = self._responses.pop(0) if self._responses else {}
        return payload, {"purpose": purpose}


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# 1. Core NPC seeding & lossless rendering
# ---------------------------------------------------------------------------
def test_core_npcs_seeded_and_rendered_without_hiding_parents() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    WorldEngine(cfg, store)

    npcs = store.all_npcs()
    ids = {n.npc_id for n in npcs}
    assert ids == {
        "npc:mother-shen",
        "npc:father-shen",
        "npc:roommate-zhouqi",
        "npc:friend-xuqiao",
        "npc:friend-chenjiahe",
        "npc:friend-linxia",
        "npc:senior-suting",
    }

    # Re-initializing on non-empty store must NOT overwrite customized NPC state
    store.append_npc_note("npc:roommate-zhouqi", "借了吹风机还没还")
    engine2 = WorldEngine(cfg, store)
    zhouqi = [n for n in store.all_npcs() if n.npc_id == "npc:roommate-zhouqi"][0]
    assert "借了吹风机还没还" in zhouqi.open_notes

    rendered = engine2.render_present_world(datetime(2026, 11, 25, 15, 20, tzinfo=SHANGHAI_TZ))
    assert "沈岚" in rendered and "妈妈" in rendered
    assert "爸爸" in rendered
    assert "周祺" in rendered and "室友" in rendered
    assert "许桥" in rendered
    assert "陈嘉禾" in rendered
    assert "(stranger)" not in rendered.lower()
    store.close()


# ---------------------------------------------------------------------------
# 2. Pure recency filter & active feed polling (zero 2025-04 stale items)
# ---------------------------------------------------------------------------
def test_filter_fresh_feed_items_strictly_rejects_stale_2025_04_and_undated() -> None:
    now = datetime(2026, 11, 25, 14, 0, tzinfo=SHANGHAI_TZ)
    stale_april_2025_ts = int(datetime(2025, 4, 15, 12, 0, tzinfo=SHANGHAI_TZ).timestamp())
    just_too_old_ts = int((now - timedelta(days=7, minutes=1)).timestamp())
    fresh_recent_ts = int((now - timedelta(days=2)).timestamp())

    raw_dicts = [
        {"bvid": "BV1stale2025", "title": "2025年4月老视频", "pubdate": stale_april_2025_ts},
        {"bvid": "BV1old8d", "title": "超过7天的视频", "pubdate": just_too_old_ts},
        {"bvid": "BV1nodate", "title": "没有时间的条目", "pubdate": None},
        {"bvid": "BV1fresh", "title": "两天前的新鲜视频", "pubdate": fresh_recent_ts},
    ]
    kept_dicts = filter_fresh_feed_items(raw_dicts, now=now, max_age_days=7)
    assert [d["bvid"] for d in kept_dicts] == ["BV1fresh"]

    feed_objs = [
        FeedItem(
            source="少数派",
            title="2025年4月旧文章",
            published_at=datetime(2025, 4, 10, 9, 0, tzinfo=SHANGHAI_TZ),
        ),
        FeedItem(
            source="少数派",
            title="今天的文章",
            published_at=now - timedelta(hours=3),
        ),
    ]
    kept_objs = filter_fresh_feed_items(feed_objs, now=now, max_age_days=7)
    assert [x.title for x in kept_objs] == ["今天的文章"]


@pytest.mark.asyncio
async def test_poll_fresh_feeds_parses_dedups_filters_stale_and_survives_errors() -> None:
    now = datetime(2026, 11, 25, 14, 0, tzinfo=SHANGHAI_TZ)
    fresh_ts = int((now - timedelta(hours=5)).timestamp())
    stale_ts = int(datetime(2025, 4, 18, 8, 0, tzinfo=SHANGHAI_TZ).timestamp())
    requested_urls: list[str] = []

    bili_payload = {
        "code": 0,
        "data": {
            "list": [
                {
                    "bvid": "BV1freshA",
                    "title": "秋日上海梧桐街拍指南",
                    "owner": {"name": "胶片小周"},
                    "pubdate": fresh_ts,
                },
                {
                    "bvid": "BV1freshA",  # duplicate bvid
                    "title": "秋日上海梧桐街拍指南",
                    "owner": {"name": "胶片小周"},
                    "pubdate": fresh_ts,
                },
                {
                    "bvid": "BV1stale2025",
                    "title": "2025年4月僵尸榜单视频",
                    "owner": {"name": "旧榜UP"},
                    "pubdate": stale_ts,
                },
            ]
        },
    }
    sspai_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<rss version='2.0'><channel><title>少数派</title>"
        "<item><title>2026秋冬桌面整理笔记</title>"
        "<guid>sspai-1</guid>"
        "<pubDate>Tue, 24 Nov 2026 10:00:00 +0800</pubDate></item>"
        "<item><title>2025年4月过期评测</title>"
        "<guid>sspai-old</guid>"
        "<pubDate>Fri, 18 Apr 2025 10:00:00 +0800</pubDate></item>"
        "</channel></rss>"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        assert "/ranking/v2" not in url  # Never call dead ranking/v2 endpoint!
        if "api.bilibili.com/x/web-interface/popular" in url:
            return httpx.Response(200, json=bili_payload)
        if "sspai.com/feed" in url:
            return httpx.Response(200, content=sspai_xml)
        # Simulate another RSS feed failing with HTTP 503 — must fail-open!
        return httpx.Response(503, text="upstream temporarily down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feeds = ExternalFeedsClient(
            _make_config(),
            http_client=client,
            rss_sources=(
                ("少数派", "https://sspai.com/feed"),
                ("机核", "https://www.gcores.com/rss"),
            ),
        )
        items = await feeds.poll_fresh_feeds(now=now, asleep=False)

    assert any(BILIBILI_POPULAR_URL == u for u in requested_urls)
    assert items == [
        "[B站热门] 秋日上海梧桐街拍指南（胶片小周） https://www.bilibili.com/video/BV1freshA",
        "[少数派] 2026秋冬桌面整理笔记",
    ]


# ---------------------------------------------------------------------------
# 3. Sleep-gating (zero network calls when asleep=True)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_poll_fresh_feeds_is_sleep_gated() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"code": 0, "data": {"list": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feeds = ExternalFeedsClient(_make_config(), http_client=client)
        result = await feeds.poll_fresh_feeds(
            now=datetime(2026, 11, 25, 2, 30, tzinfo=SHANGHAI_TZ),
            asleep=True,
        )

    assert result == []
    assert calls == 0


# ---------------------------------------------------------------------------
# 4. Weather error negative cache <= 60s & good cache 30 min
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_weather_negative_cache_max_60s_and_retries_cleanly_at_61s() -> None:
    clock = _FakeClock(start=5000.0)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(
            200,
            json={
                "current": {
                    "temperature_2m": 14.2,
                    "weather_code": 2,
                    "wind_speed_10m": 11.0,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        # Even if caller passes a huge error TTL, client caps it strictly at <= 60s.
        feeds = ExternalFeedsClient(
            _make_config(),
            http_client=client,
            clock=clock,
            weather_error_ttl_seconds=1800.0,
        )

        # t=0: first call fails -> returns "" and negative-caches
        r1 = await feeds.fetch_shanghai_weather()
        assert r1 == ""
        assert attempts == 1

        # t=30s: still within 60s negative cache -> no HTTP retry
        clock.advance(30.0)
        r2 = await feeds.fetch_shanghai_weather()
        assert r2 == ""
        assert attempts == 1

        # t=61s: negative cache expired -> retries and succeeds cleanly
        clock.advance(31.0)
        r3 = await feeds.fetch_shanghai_weather()
        assert r3 == "上海多云，14°C，微风"
        assert attempts == 2

        # Good result is cached for 30 min (1800s)
        clock.advance(1700.0)
        r4 = await feeds.fetch_shanghai_weather()
        assert r4 == "上海多云，14°C，微风"
        assert attempts == 2

        # After 30 min (total +1801s), refreshes again
        clock.advance(101.0)
        r5 = await feeds.fetch_shanghai_weather()
        assert r5 == "上海多云，14°C，微风"
        assert attempts == 3


def test_format_shanghai_weather_handles_daily_and_invalid_payloads() -> None:
    assert format_shanghai_weather(None) == ""
    assert format_shanghai_weather({"current": {"temperature_2m": True}}) == ""
    formatted = format_shanghai_weather(
        {
            "current": {"temperature_2m": 13.8, "weather_code": 61, "wind_speed_10m": 12.5},
            "daily": {"temperature_2m_min": [10.1], "temperature_2m_max": [17.6]},
        }
    )
    assert formatted == "上海小雨，14°C，微风（今日10~18°C）"


# ---------------------------------------------------------------------------
# 5. WorldEngine tick(): causal event, dynamic NPC (zero >=3 gate), leads,
#    and NO premature mid-sleep settlement paradox
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tick_commits_causal_event_dynamic_npc_and_consumes_user_lead() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    now = datetime(2026, 11, 25, 16, 0, tzinfo=SHANGHAI_TZ)

    stub_llm = _StubLLM(
        [
            {
                "embodied_update": {
                    "location": "愚园路独立书店",
                    "current_activity": "在二楼翻新到的散文集",
                    "physical_friction": "店里很安静，手机静音放包里偶尔瞄一眼",
                    "appearance": "穿燕麦色针织开衫配牛仔裤，头发松松挽了个低丸子头",
                    "physical_feel": "逛了一下午脚有点酸但心情很松弛",
                    "co_presence": "书店里零星几个看书的陌生客人",
                    "asleep": False,
                },
                "event": {
                    "causal_weight": "causal",
                    "summary": (
                        "顺着之前聊天里被安利的愚园路旧书店摸过来逛了一圈，在二楼遇到文学社学姐周栀安也在淘二手诗集。"
                        "她随口问知栀下周六愿不愿意一起去帮一个独立书展看半天摊，还加了微信发了大致时间表。"
                        "知栀当时没立刻拍板，只说回去对一下课程安排再答复她。"
                    ),
                    "unknown_boundary": "书展具体的排班时段、报酬/志愿形式以及下周六有没有临时调课都还没确认。",
                    "involved_npcs": ["周栀安"],
                    "irreversible": True,
                },
                "npc_updates": [
                    {
                        "name": "周栀安",
                        "relation": "华东师大文学社大四学姐",
                        "recent_state": "最近在帮忙筹备上海独立书展的小展位",
                        "add_note": "约下周六去书展帮忙看摊，等知栀对完课表答复",
                    },
                    {
                        "npc_id": "npc:roommate-lin",
                        "recent_state": "在宿舍赶文献综述",
                        "add_note": "晚上回寝室顺路帮她带杯热美式",
                    },
                ],
                "consumed_user_lead": "愚园路那家二楼有旧诗集的独立书店",
            }
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "open-meteo.com" in str(request.url):
            return httpx.Response(
                200,
                json={"current": {"temperature_2m": 15.0, "weather_code": 2, "wind_speed_10m": 8.0}},
            )
        if "bilibili.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "bvid": "BV1nov26",
                                "title": "上海秋末街头散步实录",
                                "owner": {"name": "散步bot"},
                                "pubdate": int((now - timedelta(hours=2)).timestamp()),
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feeds = ExternalFeedsClient(cfg, http_client=client, rss_sources=())
        engine = WorldEngine(cfg, store, llm=stub_llm, feeds=feeds)
        engine.record_user_lead("愚园路那家二楼有旧诗集的独立书店")
        engine.record_user_lead("静安寺附近新开的桂花拿铁")

        ev = await engine.tick(now=now)
        assert ev is not None
        assert ev.causal_weight == "causal"
        assert "周栀安" in ev.involved_npcs
        assert ev.irreversible is True
        assert "排班时段" in ev.unknown_boundary

        # Verify Cold-Writer call parameters
        assert len(stub_llm.calls) == 1
        assert stub_llm.calls[0]["temperature"] == 0.7
        assert stub_llm.calls[0]["purpose"] == "world_engine_step"

        # Verify embodied updated & weather refreshed
        emb = engine.load_embodied()
        assert emb.location == "愚园路独立书店"
        assert "燕麦色针织开衫" in emb.appearance
        assert emb.weather == "上海多云，15°C，微风"

        # Verify brand-new NPC added immediately with ZERO >=3 occurrence threshold
        npc_names = {n.name for n in store.all_npcs()}
        assert "周栀安" in npc_names
        assert {"沈岚", "爸爸", "周祺", "许桥", "陈嘉禾", "林夏", "苏汀"}.issubset(npc_names)

        # Verify matched user lead consumed while unrelated lead remains
        assert engine.get_user_leads() == ["静安寺附近新开的桂花拿铁"]

        # Verify passive feed populated (preserving Bilibili canonical URL for mini-app card sharing)
        assert engine.get_passive_feed() == [
            "[B站热门] 上海秋末街头散步实录（散步bot） https://www.bilibili.com/video/BV1nov26"
        ]

        # Verify 45-min cadence gate: 20 minutes later should NOT invoke LLM again
        ev_too_soon = await engine.tick(now=now + timedelta(minutes=20))
        assert ev_too_soon is None
        assert len(stub_llm.calls) == 1

    store.close()


@pytest.mark.asyncio
async def test_no_premature_mid_sleep_settlement_paradox() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()

    # Case A: Already asleep at 02:30 -> must NEVER call LLM, poll feeds, or narrate "一夜安稳"
    paradox_llm = _StubLLM(
        [
            {
                "event": {
                    "causal_weight": "ambient",
                    "summary": "昨晚一夜安稳睡到天亮，精神饱满。",
                }
            }
        ]
    )
    feed_hits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal feed_hits
        if "bilibili.com" in str(request.url) or "sspai.com" in str(request.url):
            feed_hits += 1
        return httpx.Response(
            200,
            json={"current": {"temperature_2m": 10.0, "weather_code": 0, "wind_speed_10m": 5.0}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feeds = ExternalFeedsClient(cfg, http_client=client)
        engine = WorldEngine(cfg, store, llm=paradox_llm, feeds=feeds)
        t_sleep = datetime(2026, 11, 25, 1, 15, tzinfo=SHANGHAI_TZ)
        engine.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="睡觉中",
                asleep=True,
                awake_hours=0.0,
                updated_at=t_sleep,
            )
        )

        # 02:30 AM mid-sleep tick
        ev_mid = await engine.tick(now=datetime(2026, 11, 25, 2, 30, tzinfo=SHANGHAI_TZ))
        assert ev_mid is None
        assert engine.load_embodied().asleep is True
        assert len(paradox_llm.calls) == 0
        assert feed_hits == 0
        assert store.recent_world_events(limit=10) == []

        rendered_asleep = engine.render_present_world(
            datetime(2026, 11, 25, 2, 30, tzinfo=SHANGHAI_TZ)
        )
        assert "睡眠中" in rendered_asleep
        assert "一夜安稳" not in rendered_asleep

        # Case B: Even if LLM sets asleep=True during an awake night tick while
        # trying to smuggle "一夜安稳", the engine blocks the paradoxical event.
        engine.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="准备熄灯睡觉",
                asleep=False,
                awake_hours=15.0,
                updated_at=datetime(2026, 11, 25, 23, 30, tzinfo=SHANGHAI_TZ),
            )
        )
        smuggle_llm = _StubLLM(
            [
                {
                    "embodied_update": {
                        "current_activity": "关灯入睡",
                        "asleep": True,
                    },
                    "event": {
                        "causal_weight": "ambient",
                        "summary": "关灯后一夜安稳，一觉睡到天亮。",
                    },
                }
            ]
        )
        engine_smuggle = WorldEngine(cfg, store, llm=smuggle_llm)
        ev_blocked = await engine_smuggle.tick(
            now=datetime(2026, 11, 25, 23, 50, tzinfo=SHANGHAI_TZ)
        )
        assert ev_blocked is None
        assert engine_smuggle.load_embodied().asleep is True
        assert all("一夜安稳" not in e.summary for e in store.recent_world_events(limit=10))

        # Case C: Morning wake (08:30 next day, offline deterministic mode llm=None)
        engine_wake = WorldEngine(cfg, store, llm=None)
        ev_wake = await engine_wake.tick(
            now=datetime(2026, 11, 26, 8, 30, tzinfo=SHANGHAI_TZ)
        )
        assert ev_wake is not None
        assert engine_wake.load_embodied().asleep is False
        assert engine_wake.load_embodied().slept_well is True
        assert "醒来" in ev_wake.summary

    store.close()


# ---------------------------------------------------------------------------
# 6. async_reconcile_from_speech -> NPC open notes & pending_world_checks
# ---------------------------------------------------------------------------
def test_async_reconcile_from_speech_updates_npc_and_pending_checks() -> None:
    store = MindV3Store(":memory:")
    engine = WorldEngine(_make_config(), store)
    now = datetime(2026, 11, 25, 19, 0, tzinfo=SHANGHAI_TZ)

    # Exact name match
    engine.async_reconcile_from_speech(
        note="答应周末一起去吃宿舍楼下新开的砂锅",
        npc_name="周祺",
        at=now,
    )
    # Relation alias match ("妈妈" -> npc:mother-shen)
    engine.async_reconcile_from_speech(
        note="妈妈说寄了一箱嘉兴粽子还在快递路上",
        npc_name="妈妈",
        at=now,
    )
    # Unmatched / general open check -> kv "pending_world_checks"
    engine.async_reconcile_from_speech(
        note="聊天时顺口说过要去查下周图书馆闭馆时间",
        npc_name=None,
        at=now,
    )

    by_id = {n.npc_id: n for n in store.all_npcs()}
    assert "答应周末一起去吃宿舍楼下新开的砂锅" in by_id["npc:roommate-zhouqi"].open_notes
    assert "妈妈说寄了一箱嘉兴粽子还在快递路上" in by_id["npc:mother-shen"].open_notes
    checks = store.load_kv("pending_world_checks")
    assert checks == ["聊天时顺口说过要去查下周图书馆闭馆时间"]

    rendered = engine.render_present_world(now)
    assert "答应周末一起去吃宿舍楼下新开的砂锅" in rendered
    assert "妈妈说寄了一箱嘉兴粽子还在快递路上" in rendered
    store.close()


# ---------------------------------------------------------------------------
# 7. Calendar reality (special_date_cues), 7d variety, and pure CST rendering
# ---------------------------------------------------------------------------
def test_special_date_cues_variety_and_pure_cst_render() -> None:
    store = MindV3Store(":memory:")
    engine = WorldEngine(_make_config(), store)

    # Birthday window strictly 0..2 days before 04-12
    assert not any("生日" in c for c in engine.special_date_cues(datetime(2026, 4, 9, 10, 0, tzinfo=SHANGHAI_TZ)))
    assert any("后天" in c and "21 岁生日" in c for c in engine.special_date_cues(datetime(2026, 4, 10, 10, 0, tzinfo=SHANGHAI_TZ)))
    assert any("明天" in c and "21 岁生日" in c for c in engine.special_date_cues(datetime(2026, 4, 11, 10, 0, tzinfo=SHANGHAI_TZ)))
    assert any("今天" in c and "21 岁生日" in c for c in engine.special_date_cues(datetime(2026, 4, 12, 10, 0, tzinfo=SHANGHAI_TZ)))
    assert not any("生日" in c for c in engine.special_date_cues(datetime(2026, 4, 13, 10, 0, tzinfo=SHANGHAI_TZ)))

    # Major Chinese holidays & exam week
    assert any("国庆" in c for c in engine.special_date_cues(datetime(2026, 10, 1, 9, 0, tzinfo=SHANGHAI_TZ)))
    assert any("春节" in c for c in engine.special_date_cues(datetime(2026, 2, 17, 9, 0, tzinfo=SHANGHAI_TZ)))
    assert any("期末周" in c for c in engine.special_date_cues(datetime(2026, 12, 24, 9, 0, tzinfo=SHANGHAI_TZ)))

    # Pure CST conversion even when caller passes a UTC timestamp!
    # 2026-04-12 06:15 UTC == 2026-04-12 14:15 CST (周日·下午，北京时间)
    utc_now = datetime(2026, 4, 12, 6, 15, tzinfo=timezone.utc)
    engine.save_embodied(
        EmbodiedState(
            location="华东师大图书馆三楼",
            current_activity="整理古代文学笔记",
            physical_friction="图书馆自习区不能发语音",
            appearance="穿浅杏色薄针织衫和百褶裙，黑发松松披着",
            physical_feel="精力不错",
            awake_hours=6.0,
            asleep=False,
            weather="上海多云，19°C，微风",
            co_presence="周围都是埋头看书的同学",
            updated_at=utc_now.astimezone(SHANGHAI_TZ),
        )
    )
    engine.add_event(
        WorldEvent(
            event_id="we:test-causal-1",
            occurred_at=datetime(2026, 4, 12, 11, 30, tzinfo=SHANGHAI_TZ),
            causal_weight="causal",
            summary="上午和周祺在食堂吃饭时，周祺临时说家里有点急事，可能明天要回趟老家两三天。",
            unknown_boundary="周祺还没买到车票，具体哪天出发、家里是什么事她没细说。",
            involved_npcs=("周祺",),
            shared_with_user=True,
            irreversible=False,
        )
    )
    engine.set_passive_feed(["[少数派] 春日城市步行路线推荐"])
    engine.record_user_lead("武康路转角那家桂花拿铁")

    rendered = engine.render_present_world(utc_now)
    assert "2026-04-12 14:15 (周日·下午，北京时间)" in rendered
    assert "穿浅杏色薄针织衫和百褶裙" in rendered
    assert "上海多云，19°C，微风" in rendered
    assert "21 岁生日" in rendered
    assert "【已聊过】" in rendered
    assert "客观未知边界：周祺还没买到车票" in rendered
    assert "仅作非强制背景见闻" in rendered
    assert "[少数派] 春日城市步行路线推荐" in rendered
    assert "武康路转角那家桂花拿铁" in rendered

    variety = engine.recent_7d_variety_summary(utc_now)
    assert "近7天共记录 1 件事" in variety
    assert "周祺" in variety
    store.close()


@pytest.mark.asyncio
async def test_pending_world_checks_passed_to_llm_and_resolved_on_tick() -> None:
    store = MindV3Store(":memory:")
    cfg = _make_config()
    now = datetime(2026, 11, 25, 15, 0, tzinfo=SHANGHAI_TZ)
    stub_llm = _StubLLM(
        [
            {
                "embodied_update": {
                    "location": "华东师大图书馆门口",
                    "current_activity": "刚查完周末闭馆通知准备回宿舍",
                },
                "event": {
                    "causal_weight": "ambient",
                    "summary": "顺路看了眼图书馆公告栏，这周日照常开到晚上十点。",
                    "unknown_boundary": "",
                },
                "resolved_pending_checks": ["查下周图书馆闭馆时间"],
            }
        ]
    )
    engine = WorldEngine(cfg, store, llm=stub_llm)
    engine.async_reconcile_from_speech(
        note="聊天时说过要去查下周图书馆闭馆时间",
        npc_name=None,
        at=now - timedelta(hours=1),
    )
    ev = await engine.tick(now=now)
    assert ev is not None
    assert "查下周图书馆闭馆时间" in stub_llm.calls[0]["user_prompt"]
    assert engine.get_pending_world_checks() == []
    store.close()


@pytest.mark.asyncio
async def test_ephemeral_life_texture_pulse_anti_collapse_and_daily_outfit_once_per_day() -> None:
    from companion_daemon.mind_v3.world_engine import (
        _WORLD_AUTHOR_SYSTEM_PROMPT,
        _pick_ephemeral_texture_seed,
    )

    # 1. Static system prompt stays clean (ZERO concrete pink-elephant domain seeds!)
    assert "拆快递" not in _WORLD_AUTHOR_SYSTEM_PROMPT
    assert "试穿刚到的喜欢衣物" not in _WORLD_AUTHOR_SYSTEM_PROMPT
    assert '"personal_thread_updates"' in _WORLD_AUTHOR_SYSTEM_PROMPT
    assert '"event": null' in _WORLD_AUTHOR_SYSTEM_PROMPT

    # 2. Time-window & non-repetition guard across 6 consecutive picks + blank-canvas open probability
    seen: list[str] = []
    morning = datetime(2026, 11, 26, 10, 0, tzinfo=SHANGHAI_TZ)
    for _ in range(6):
        picked = _pick_ephemeral_texture_seed(morning, seen, probability=1.0)
        assert picked is not None
        domain, _desc = picked
        assert domain not in ("night_unwind", "private_self")  # Night-only angles never fire at 10 AM
        assert domain not in seen
        seen.append(domain)
    assert _pick_ephemeral_texture_seed(morning, [], probability=0.0) is None
    half_samples = [
        _pick_ephemeral_texture_seed(morning, [], probability=0.5) for _ in range(40)
    ]
    assert any(x is None for x in half_samples) and any(x is not None for x in half_samples)

    # 3. Daily outfit hint fires once per calendar day & yields texture pulse to explicit self-intention
    store = MindV3Store(":memory:")
    cfg = _make_config()
    stub_llm = _StubLLM(
        [
            {"embodied_update": {"appearance": "姜黄针织开衫配灯芯绒半裙"}, "event": None},
            {"embodied_update": {"location": "校外咖啡馆"}, "event": None},
            {"embodied_update": {"location": "愚园路旧书店"}, "event": None},
        ]
    )
    engine = WorldEngine(cfg, store, llm=stub_llm, texture_seed_probability=1.0)
    t1 = datetime(2026, 11, 26, 9, 30, tzinfo=SHANGHAI_TZ)
    await engine.tick(now=t1)
    assert "【今日换装提示】" in stub_llm.calls[0]["user_prompt"]
    assert "【本拍偶发生活发散切面" in stub_llm.calls[0]["user_prompt"]

    # Same day 2 hours later -> daily outfit does NOT repeat
    t2 = datetime(2026, 11, 26, 11, 30, tzinfo=SHANGHAI_TZ)
    await engine.tick(now=t2)
    assert "【今日换装提示】" not in stub_llm.calls[1]["user_prompt"]

    # When character has an explicit self-intention, random texture pulse yields cleanly!
    t3 = datetime(2026, 11, 26, 15, 0, tzinfo=SHANGHAI_TZ)
    engine.apply_self_intention("去愚园路旧书店淘诗集", now=t3 - timedelta(minutes=15))
    await engine.tick(now=t3)
    assert "去愚园路旧书店淘诗集" in stub_llm.calls[2]["user_prompt"]
    assert "【本拍偶发生活发散切面" not in stub_llm.calls[2]["user_prompt"]
    store.close()


@pytest.mark.asyncio
async def test_world_step_cache_ordering_90m_cadence_intention_fastpath_and_feed_compaction() -> None:
    """Verify cost/hygiene optimizations:
    1. Stable NPC/base blocks strictly precede volatile timestamp in `world_engine_step` for KV cache hits.
    2. Default 90m idle cadence skips 60m tick, while explicit `life_intention` fast-paths at 35m!
    3. Compact prompt passive_feed preserves Bilibili canonical URLs while trimming 240-char Zhihu walls.
    """
    from companion_daemon.mind_v3.world_engine import _compact_feed_item_for_prompt

    long_zhihu = "[知乎日报] 现代人能吃得惯古代普通老百姓家里的菜吗？｜" + ("长文摘要内容" * 40)
    compacted_zhihu = _compact_feed_item_for_prompt(long_zhihu, max_chars=84)
    assert len(compacted_zhihu) <= 84 and compacted_zhihu.endswith("…")

    long_bili = (
        "[B站热门] 这是一个超级长但依然需要保留完整链接的秋日上海散步记录视频（散步bot）"
        "｜视频摘要也很长很长很长 https://www.bilibili.com/video/BV1nov26xyz"
    )
    compacted_bili = _compact_feed_item_for_prompt(long_bili, max_chars=84)
    assert "https://www.bilibili.com/video/BV1nov26xyz" in compacted_bili

    store = MindV3Store(":memory:")
    cfg = _make_config()
    stub_llm = _StubLLM(
        [
            {"embodied_update": {"location": "华东师大图书馆"}, "event": None},
            {"embodied_update": {"location": "愚园路旧书店"}, "event": None},
        ]
    )
    engine = WorldEngine(cfg, store, llm=stub_llm)
    t0 = datetime(2026, 11, 26, 10, 0, tzinfo=SHANGHAI_TZ)
    await engine.tick(now=t0)
    assert len(stub_llm.calls) == 1
    up = stub_llm.calls[0]["user_prompt"]
    assert up.index("【身边熟悉的人】") < up.index("【目标推进时刻")

    # 60m later without intention: skipped under 90m idle cadence
    await engine.tick(now=t0 + timedelta(minutes=60))
    assert len(stub_llm.calls) == 1

    # Explicit self-intention fast-paths at 35m (>= 30m)!
    engine.apply_self_intention("出门去愚园路旧书店逛逛", now=t0 + timedelta(minutes=65))
    await engine.tick(now=t0 + timedelta(minutes=70))
    assert len(stub_llm.calls) == 2
    store.close()


@pytest.mark.asyncio
async def test_world_single_thread_monotony_break_and_feed_fresh_slang_intake() -> None:
    """Verify two consecutive same-thread world events trigger anti-black-hole breathing switch,
    and WorldEngine records valid feed-sourced fresh_slang into living_lexicon."""
    from companion_daemon.mind_v3.living_lexicon import load_living_lexicon
    from companion_daemon.mind_v3.world_engine import _detect_single_thread_monotony

    store = MindV3Store(":memory:")
    cfg = _make_config()
    t0 = datetime(2026, 11, 27, 8, 0, tzinfo=SHANGHAI_TZ)
    ev1 = WorldEvent(
        event_id="we:mono-1",
        occurred_at=t0,
        causal_weight="causal",
        summary="早上刷新出版社寒假实习网申页面发现招聘入口整条下线，学院群说名额大多走了内推。",
        unknown_boundary="不清楚另一个同类岗位能不能补交推荐信。",
    )
    ev2 = WorldEvent(
        event_id="we:mono-2",
        occurred_at=t0 + timedelta(hours=2),
        causal_weight="causal",
        summary="课间再翻同平台那个出版社寒假实习岗位详情页，发现推荐信备注一会儿有一会儿没。",
        unknown_boundary="还不确定教务调课后每周三天能不能排开。",
    )
    store.add_world_event(ev1)
    store.add_world_event(ev2)
    assert _detect_single_thread_monotony([ev1, ev2]) is True

    stub_llm = _StubLLM(
        [
            {
                "embodied_update": {
                    "location": "华东师大二食堂外梧桐道",
                    "current_activity": "和周祺吃完午饭逛去便利店买热乌龙",
                },
                "event": {
                    "causal_weight": "ambient",
                    "summary": "中午刷到一条B站猫猫翻车合集笑出声，顺路去罗森买了杯热桂花乌龙。",
                    "unknown_boundary": "",
                },
                "fresh_slang": {"term": "草台班子", "vibe": "调侃混乱流程的小幽默"},
            }
        ]
    )
    engine = WorldEngine(cfg, store, llm=stub_llm)
    engine.async_reconcile_from_speech(note="出版社岗位推荐信能不能补交", at=t0)
    ev3 = await engine.tick(now=t0 + timedelta(hours=4))
    assert ev3 is not None and ev3.causal_weight == "ambient"
    prompt3 = stub_llm.calls[0]["user_prompt"]
    assert "防单线黑洞·生活呼吸切换" in prompt3
    assert "尚未尘埃落定的重大生活线" not in prompt3
    assert "聊天后待世界承接/核对的事项" not in prompt3

    lex = load_living_lexicon(store, now=t0 + timedelta(hours=4))
    assert any(x["term"] == "草台班子" and x["source"] == "feed" for x in lex)

    # Stale embodied snapshot (>=75m old while awake) atomically quarantines ALL 5 transient fields
    # (location, current_activity, co_presence, physical_feel, physical_friction) and advances awake_hours!
    engine.save_embodied(
        EmbodiedState(
            location="秋实食堂二楼",
            location_kind="dining",
            current_activity="刚端着老鸭粉丝汤坐下吹气",
            co_presence="食堂里人来人往端着餐盘",
            physical_feel="刚端汤有点热",
            physical_friction="排队挤得转不开身",
            awake_hours=5.0,
            asleep=False,
            updated_at=datetime(2026, 11, 27, 17, 20, tzinfo=SHANGHAI_TZ),
        )
    )
    rendered_stale = engine.render_present_world(datetime(2026, 11, 27, 19, 40, tzinfo=SHANGHAI_TZ))
    assert "上一次地点与活动快照（记录于 17:20" in rendered_stale
    assert "早已自然结束" in rendered_stale
    assert "秋实食堂二楼" not in rendered_stale
    assert "老鸭粉丝汤" not in rendered_stale
    assert "人来人往端着餐盘" not in rendered_stale
    assert "刚端汤有点热" not in rendered_stale
    assert "排队挤得转不开身" not in rendered_stale
    assert "约 7 小时" in rendered_stale or "约 7.3 小时" in rendered_stale

    # Structured transition / stale proposal clears old co_presence & physical_friction instead of freshening them!
    engine.apply_state_proposal(
        EmbodiedTransitionProposal(
            location_kind="residence",
            location="华东师大宿舍",
            activity="准备回寝室",
        ),
        now=datetime(2026, 11, 27, 19, 45, tzinfo=SHANGHAI_TZ),
    )
    e_after_move = engine.load_embodied()
    assert e_after_move.co_presence == ""
    assert e_after_move.physical_friction == ""
    assert e_after_move.location_kind == "residence"
    assert "宿舍" in e_after_move.location or "寝" in e_after_move.location

    # Compact inbound view trims untouched default NPC bios while keeping mentioned NPCs!
    engine.set_passive_feed([f"[豆瓣] 条目{i} " + ("很长的书评摘要内容" * 8) for i in range(6)])
    full_w = engine.render_present_world(datetime(2026, 11, 27, 19, 40, tzinfo=SHANGHAI_TZ))
    compact_w = engine.render_present_world(
        datetime(2026, 11, 27, 19, 40, tzinfo=SHANGHAI_TZ),
        compact_inbound=True,
        query_hint="今天降温好冷",
    )
    assert len(compact_w) < len(full_w) - 350
    assert "陈嘉禾" not in compact_w
    compact_with_npc = engine.render_present_world(
        datetime(2026, 11, 27, 19, 40, tzinfo=SHANGHAI_TZ),
        compact_inbound=True,
        query_hint="陈嘉禾最近怎么样",
    )
    assert "陈嘉禾" in compact_with_npc
    store.close()


def test_embodied_proposal_filters_string_null_literals() -> None:
    assert (
        EmbodiedTransitionProposal.from_dict(
            {
                "location_kind": "null",
                "location": "None",
                "activity": "null",
                "sleep_transition": "null",
                "co_presence": "null",
                "physical_friction": "None",
                "home_city": "null",
            }
        )
        is None
    )
    prop = EmbodiedTransitionProposal.from_dict(
        {
            "location_kind": "null",
            "location": "书桌边",
            "co_presence": "",
            "physical_friction": "",
            "home_city": "shanghai",
        }
    )
    assert prop is not None
    assert prop.location_kind is None
    assert prop.location == "书桌边"
    assert prop.co_presence == ""
    assert prop.physical_friction == ""
    assert prop.home_city == "shanghai"
    emb_jx = EmbodiedState.from_dict({"location": "老街小院", "home_city": "jiaxing"})
    assert emb_jx.home_city == "jiaxing"
    assert emb_jx.to_dict()["home_city"] == "jiaxing"


def test_compute_biographical_stage_home_city_calendar() -> None:
    assert '"home_city"' in _MACRO_HORIZON_SYSTEM_PROMPT
    assert compute_biographical_stage(datetime(2024, 8, 1, 12, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "jiaxing"
    assert compute_biographical_stage(datetime(2026, 11, 26, 23, 40, tzinfo=SHANGHAI_TZ))["home_city"] == "shanghai"
    assert compute_biographical_stage(datetime(2026, 12, 24, 15, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "shanghai"
    assert compute_biographical_stage(datetime(2027, 1, 11, 10, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "jiaxing"
    assert compute_biographical_stage(datetime(2027, 1, 25, 23, 40, tzinfo=SHANGHAI_TZ))["home_city"] == "jiaxing"
    assert compute_biographical_stage(datetime(2027, 2, 20, 20, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "jiaxing"
    assert compute_biographical_stage(datetime(2027, 2, 21, 9, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "shanghai"
    assert compute_biographical_stage(datetime(2027, 4, 12, 14, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "shanghai"
    assert compute_biographical_stage(datetime(2026, 8, 15, 21, 30, tzinfo=SHANGHAI_TZ))["home_city"] == "jiaxing"
    assert compute_biographical_stage(datetime(2028, 7, 10, 10, 0, tzinfo=SHANGHAI_TZ))["home_city"] == "shanghai"


@pytest.mark.asyncio
async def test_sleep_residence_resolution_structured_home_city_and_substring_guard() -> None:
    """Verify sleep/wake residence, variety summary, and advance_macro_horizon rely on structured
    `home_city` rather than keyword hijacking across autumn, winter stay, and summer transitions."""
    cfg = _make_config()
    stub_llm = _StubLLM(
        [
            # Call 1 (autumn): omits `home_city` -> derives "shanghai" from biographical stage despite Jiaxing mention
            {
                "current_base_note": "华东师大宿舍，挂念嘉兴老街父母书店",
                "life_arcs": [{"arc": "课业与论文", "stage": "推进中", "next_inflection": "下周开题"}],
                "settled_milestones": [],
                "undercurrents": [],
            },
            # Call 2 (winter stay-on-campus): explicit `home_city="shanghai"` overrides winter default
            {
                "home_city": "shanghai",
                "current_base_note": "寒假留校赶论文，住上海华东师大宿舍，电话挂念嘉兴老街父母书店",
                "life_arcs": [{"arc": "留校赶论文", "stage": "在宿舍和图书馆写稿", "next_inflection": "节后收尾"}],
                "settled_milestones": [],
                "undercurrents": [],
            },
            # Call 3 (same winter stage): omits `home_city` -> preserves existing "shanghai" without clobbering
            {
                "current_base_note": "继续在宿舍写论文，偶尔和嘉兴家里视频",
                "life_arcs": [{"arc": "留校赶论文", "stage": "推进到第二章", "next_inflection": "春节前定稿"}],
                "settled_milestones": [],
                "undercurrents": [],
            },
            # Call 4 (spring stage transition): omits `home_city` -> updates cleanly from new stage ("shanghai")
            {
                "current_base_note": "返校开启新学期",
                "life_arcs": [{"arc": "新学期课业", "stage": "刚开学", "next_inflection": "选课结束"}],
                "settled_milestones": [],
                "undercurrents": [],
            },
        ]
    )
    store = MindV3Store(":memory:")
    engine = WorldEngine(cfg, store, llm=stub_llm)
    t_aut = datetime(2026, 11, 26, 23, 40, tzinfo=SHANGHAI_TZ)
    try:
        # 1. Autumn semester legacy horizon mentioning both Shanghai dorm and Jiaxing bookstore
        # must sleep and wake in Shanghai dorm, and MUST NOT emit winter/Jiaxing hint.
        store.save_kv(
            "macro_life_horizon",
            {"current_base_note": "上海华东师大宿舍（心里总牵挂嘉兴老街父母书店秋冬流水）"},
            at=t_aut,
        )
        engine.add_event(
            WorldEvent(
                event_id="we:aut-1",
                occurred_at=t_aut - timedelta(hours=3),
                causal_weight="ambient",
                summary="在图书馆一楼自助机续借完史料笔记。",
            )
        )
        engine.save_embodied(
            EmbodiedState(
                location="华东师大图书馆一楼",
                location_kind="campus_study",
                current_activity="整理书包准备回宿舍",
                asleep=False,
                updated_at=t_aut - timedelta(hours=1),
            )
        )
        e_sleep = engine.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="熟睡中"),
            now=t_aut,
        )
        assert e_sleep.location == "华东师大宿舍"
        assert e_sleep.home_city == "shanghai"
        variety_aut = engine.recent_7d_variety_summary(t_aut)
        assert "当前处于寒假返乡阶段" not in variety_aut
        assert "当前常驻浙江嘉兴老家" not in variety_aut

        # Even if current_base_note mentions "嘉兴" without repeating "上海", autumn stays in Shanghai
        # and corrects a stale canonical Jiaxing bedroom on wake.
        store.save_kv(
            "macro_life_horizon",
            {"current_base_note": "大三秋季学期论文阶段，惦记嘉兴老街父母书店"},
            at=t_aut,
        )
        engine.save_embodied(
            EmbodiedState(
                location="浙江嘉兴老家卧室",
                location_kind="residence",
                current_activity="熟睡中",
                asleep=True,
                updated_at=t_aut,
            )
        )
        e_wake = engine.reset_affect_on_sleep(now=t_aut + timedelta(hours=8, minutes=30), slept_hours=8.0)
        assert e_wake.location == "华东师大宿舍"
        assert e_wake.home_city == "shanghai"

        # 2. Custom same-city residence is preserved across sleep entry and stamped with `home_city="shanghai"`.
        engine.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区宿舍",
                location_kind="residence",
                current_activity="刷手机准备睡",
                asleep=False,
                updated_at=t_aut - timedelta(minutes=15),
            )
        )
        e_custom = engine.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="睡觉"),
            now=t_aut,
        )
        assert e_custom.location == "华东师大闵行校区宿舍"
        assert e_custom.home_city == "shanghai"

        # Explicit same-city proposal is kept; contradictory city/canonical proposal is corrected.
        e_explicit_sh = engine.apply_state_proposal(
            EmbodiedTransitionProposal(
                sleep_transition="enter",
                location="华东师大四舍302",
                location_kind="residence",
                home_city="shanghai",
                activity="睡着了",
            ),
            now=t_aut + timedelta(minutes=5),
        )
        assert e_explicit_sh.location == "华东师大四舍302"
        e_contradict_loc = engine.apply_state_proposal(
            EmbodiedTransitionProposal(
                sleep_transition="enter",
                location="浙江嘉兴老家卧室",
                location_kind="residence",
                activity="睡着了",
            ),
            now=t_aut + timedelta(minutes=10),
        )
        assert e_contradict_loc.location == "华东师大宿舍"
        e_contradict_city = engine.apply_state_proposal(
            EmbodiedTransitionProposal(
                sleep_transition="enter",
                location="老街小院",
                location_kind="residence",
                home_city="jiaxing",
                activity="睡着了",
            ),
            now=t_aut + timedelta(minutes=15),
        )
        assert e_contradict_city.location == "华东师大宿舍"

        # Non-winter explicit `home_city="jiaxing"` resolves to Jiaxing bedroom and avoids "寒假" phrasing.
        store.save_kv(
            "macro_life_horizon",
            {"home_city": "jiaxing", "current_base_note": "请假回嘉兴老街陪父母几天"},
            at=t_aut,
        )
        assert engine._resolve_home_sleep_location(t_aut) == "浙江嘉兴老家卧室"
        variety_nonwin_jx = engine.recent_7d_variety_summary(t_aut)
        assert "当前常驻浙江嘉兴老家" in variety_nonwin_jx
        assert "当前处于寒假返乡阶段" not in variety_nonwin_jx

        # 3. Winter break migrates custom Shanghai residence (`home_city="shanghai"`) to Jiaxing by default.
        t_win = datetime(2027, 1, 25, 23, 40, tzinfo=SHANGHAI_TZ)
        store.save_kv("macro_life_horizon", {}, at=t_win)
        engine.add_event(
            WorldEvent(
                event_id="we:win-1",
                occurred_at=t_win - timedelta(hours=4),
                causal_weight="ambient",
                summary="傍晚在老街书店帮妈妈擦书架整理新到旧书。",
            )
        )
        engine.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区宿舍",
                location_kind="residence",
                home_city="shanghai",
                current_activity="准备睡",
                asleep=False,
                updated_at=t_win - timedelta(minutes=20),
            )
        )
        e_win = engine.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="睡觉"),
            now=t_win,
        )
        assert e_win.location == "浙江嘉兴老家卧室"
        assert e_win.home_city == "jiaxing"
        assert "当前处于寒假返乡阶段" in engine.recent_7d_variety_summary(t_win)

        # 4. Summer break reverse boundary: returning home note mentioning "上海"/"宿舍" stays Jiaxing;
        # explicit `home_city="shanghai"` keeps Shanghai residence.
        t_sum = datetime(2026, 8, 15, 23, 40, tzinfo=SHANGHAI_TZ)
        store.save_kv(
            "macro_life_horizon",
            {"current_base_note": "7月从上海华东师大宿舍放假回嘉兴老街帮父母看书店"},
            at=t_sum,
        )
        assert engine._resolve_home_sleep_location(t_sum) == "浙江嘉兴老家卧室"
        store.save_kv(
            "macro_life_horizon",
            {"home_city": "shanghai", "current_base_note": "上海暑期实习租住处（周末回嘉兴父母书店）"},
            at=t_sum,
        )
        assert engine._resolve_home_sleep_location(t_sum) == "华东师大宿舍"

        # 5. End-to-end advance_macro_horizon: schema override & same-stage preservation into sleep.
        store.save_kv("macro_life_horizon", {}, at=t_aut)
        hz_aut = await engine.advance_macro_horizon(now=t_aut, force=True)
        assert hz_aut["home_city"] == "shanghai"

        hz_win_stay = await engine.advance_macro_horizon(now=t_win, force=True)
        assert hz_win_stay["home_city"] == "shanghai"
        e_win_stay = engine.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="睡着了"),
            now=t_win + timedelta(minutes=10),
        )
        assert e_win_stay.location == "华东师大宿舍"

        hz_win_same_stage = await engine.advance_macro_horizon(now=t_win + timedelta(days=2), force=True)
        assert hz_win_same_stage["home_city"] == "shanghai"

        t_spr = datetime(2027, 2, 25, 11, 0, tzinfo=SHANGHAI_TZ)
        hz_spr = await engine.advance_macro_horizon(now=t_spr, force=True)
        assert hz_spr["home_city"] == "shanghai"
    finally:
        store.close()


def test_commit2_visible_window_world_event_and_embodied_dedup() -> None:
    """Commit 2 Track A invariants:
    1) Ambient dedup aligns with visible post-sleep chat window (>30m inside window stays deduped,
       probing restores it, and sleep_reset / anchor rollover expires old dedup cleanly);
    2) Unresolved `causal` (`unknown_boundary != ''`) & un-chatted `causal` keep 100% full summary
       and `客观未知边界` regardless of `compact_inbound`, `shared_with_user`, or >6h age; ONLY settled
       (`unknown_boundary == ''`) & `shared_with_user` & visible-covered `causal` avoids re-feeding;
    3) Under `compact_inbound=True`, already-described non-default `appearance` renders `此刻体感`,
       and voiced `current_activity` / `physical_friction` keep full facts with `（刚才聊过，现场未变）`.
    """
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=SHANGHAI_TZ)
    t_now = datetime(2026, 12, 1, 16, 30, tzinfo=SHANGHAI_TZ)
    store = MindV3Store(":memory:", clock=FakeClock(t0))
    engine = WorldEngine(_make_config(), store, clock=FakeClock(t0))
    try:
        store.save_kv("last_sleep_reset_at", datetime(2026, 12, 1, 8, 0, tzinfo=SHANGHAI_TZ).isoformat(), at=t0)
        engine.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区图书馆四楼",
                location_kind="campus_study",
                current_activity="在图书馆四楼靠窗自习准备现代文学读书报告",
                appearance="穿米白高领毛衣配深灰百褶裙，黑发扎低马尾",
                physical_feel="午后稍微有点倦但能专注",
                physical_friction="右手腕前两天搬书扭了一下还有点隐隐酸痛",
                asleep=False,
                updated_at=t_now - timedelta(minutes=15),
            )
        )
        # Ambient occurred 3h ago & voiced 2.5h ago (> 1800s!) in same visible window
        engine.add_event(
            WorldEvent(
                event_id="ev-amb-old-in-window",
                occurred_at=t_now - timedelta(hours=3),
                causal_weight="ambient",
                summary="中午在食堂二楼窗口排了十分钟才买到最后两块糖醋小排，端过去差点烫到手",
            )
        )
        # Unresolved >6h causal event EVEN marked shared_with_user=True + discussed in chat: NEVER hidden or truncated!
        unresolved_long = (
            "早晨接到妈妈沈岚语音说嘉兴老街书店旁边的临街铺子房东年底涨租三成，"
            "爸爸搬新书还闪了腰在屋里贴膏药，但电话里两口子硬说没事不让我周末专门跑回去。"
        )
        unresolved_bound = "房东涨租到底还有没有商量余地、爸爸腰伤要不要去医院拍片至今还没准信。"
        engine.add_event(
            WorldEvent(
                event_id="ev-causal-open",
                occurred_at=t_now - timedelta(hours=7),
                causal_weight="causal",
                summary=unresolved_long,
                unknown_boundary=unresolved_bound,
                shared_with_user=True,
            )
        )
        # Older (>1d) open causal arc MUST also preserve full summary & unknown_boundary under compact_inbound!
        older_arc_sum = "前天文学社学姐苏汀托人问下个月城市书展志愿排班要不要替她顶半天主展台。"
        older_arc_bound = "具体是周六上午还是周日下午、能不能和专业选修课错开还没最后拍板。"
        engine.add_event(
            WorldEvent(
                event_id="ev-causal-yesterday-arc",
                occurred_at=t_now - timedelta(days=1, hours=2),
                causal_weight="causal",
                summary=older_arc_sum,
                unknown_boundary=older_arc_bound,
                shared_with_user=True,
            )
        )
        # Settled & shared & covered causal event -> skipped under compact_inbound when unprobed!
        settled_sum = "上午把导师发来的现代文学论文参考书单全部在馆藏系统核对借齐并登记完了。"
        engine.add_event(
            WorldEvent(
                event_id="ev-causal-settled-voiced",
                occurred_at=t_now - timedelta(hours=4),
                causal_weight="causal",
                summary=settled_sum,
                unknown_boundary="",
                shared_with_user=True,
            )
        )
        # Visible window messages (> 30m ago, inside same wake epoch!)
        first_uid = store.add_message(
            ChatMessage(id=None, speaker="user", text="你今天忙啥呢，穿厚点别冻着", at=t_now - timedelta(hours=2, minutes=40))
        )
        store.save_kv("native_history_anchor_id", first_uid, at=t0)
        store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text=(
                    "中午在食堂二楼窗口排队买到了最后两块糖醋小排，刚才顺便把导师发来的现代文学论文参考书单"
                    "全在馆藏系统核对借齐登记完了；妈妈还顺嘴提了老街书店涨租和爸爸闪了腰的事"
                ),
                at=t_now - timedelta(hours=2, minutes=30),
            )
        )
        store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text=(
                    "今天穿了米白高领毛衣配深灰百褶裙，黑发扎低马尾，现在在图书馆四楼靠窗自习准备现代文学读书报告，"
                    "右手腕前两天搬书扭了一下还有点隐隐酸痛"
                ),
                at=t_now - timedelta(minutes=45),
            )
        )
        store.add_message(ChatMessage(id=None, speaker="user", text="那你专心写着，晚上吃啥", at=t_now - timedelta(minutes=2)))

        wb_compact = engine.render_present_world(t_now, compact_inbound=True, query_hint="晚上吃什么")
        # >30m ambient inside visible window stays suppressed!
        assert "糖醋小排" not in wb_compact
        # Settled shared covered causal event avoids consecutive re-feed!
        assert "馆藏系统核对借齐" not in wb_compact
        # Unresolved causal events (today >6h + older arc) preserve 100% full summary & unknown_boundary!
        assert unresolved_long in wb_compact
        assert f"客观未知边界：{unresolved_bound}" in wb_compact
        assert older_arc_sum in wb_compact
        assert f"客观未知边界：{older_arc_bound}" in wb_compact
        # Embodied: voiced non-default appearance collapses to 此刻体感; location/activity/friction preserved with marker!
        assert "米白高领毛衣配深灰百褶裙" not in wb_compact
        assert "此刻体感：午后稍微有点倦但能专注" in wb_compact
        assert "华东师大闵行校区图书馆四楼" in wb_compact
        assert "在图书馆四楼靠窗自习准备现代文学读书报告（刚才聊过，现场未变）" in wb_compact
        assert "右手腕前两天搬书扭了一下还有点隐隐酸痛（刚才聊过，现场未变）" in wb_compact

        # User probes voiced ambient / settled causal / outfit -> all restore cleanly!
        wb_probe = engine.render_present_world(
            t_now,
            compact_inbound=True,
            query_hint="糖醋小排好吃吗，馆藏系统借齐多少本，米白高领毛衣冷不冷",
        )
        assert "糖醋小排" in wb_probe
        assert "馆藏系统核对借齐" in wb_probe
        assert "外观与体感：穿米白高领毛衣配深灰百褶裙" in wb_probe

        # Sleep reset boundary lifts pre-sleep voiced dedup cleanly without moving anchor!
        store.save_kv("last_sleep_reset_at", (t_now - timedelta(minutes=10)).isoformat(), at=t_now)
        wb_after_sleep = engine.render_present_world(t_now, compact_inbound=True, query_hint="早上好呀")
        assert "糖醋小排" in wb_after_sleep
        assert "馆藏系统核对借齐" in wb_after_sleep
        assert "穿米白高领毛衣配深灰百褶裙" in wb_after_sleep

        # Restore morning sleep_reset, then advance native_history_anchor_id past old chat messages -> dedup lifts naturally!
        store.save_kv("last_sleep_reset_at", datetime(2026, 12, 1, 8, 0, tzinfo=SHANGHAI_TZ).isoformat(), at=t0)
        new_u = store.add_message(ChatMessage(id=None, speaker="user", text="下课了没", at=t_now - timedelta(minutes=1)))
        store.save_kv("native_history_anchor_id", new_u, at=t_now)
        wb_scrolled = engine.render_present_world(t_now, compact_inbound=True, query_hint="下课了没")
        assert "糖醋小排" in wb_scrolled
        assert "馆藏系统核对借齐" in wb_scrolled
        assert "穿米白高领毛衣配深灰百褶裙" in wb_scrolled
        assert "（刚才聊过，现场未变）" not in wb_scrolled
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a1_world_engine_paraphrase_resolutions_open_causal_cutoff_and_prospective_completion() -> None:
    """Commit A1 boundaries:
    1) `_consume_user_lead`, `_resolve_pending_checks`, and NPC `resolve_note` use shared
       `matches_resolution_cue` (bigram paraphrase + async BGE fallback) instead of exact substrings.
    2) `open_causal_events(since=...)` ignores >21d zombie open arcs; `advance_macro_horizon` auto-closes
       them while retaining historical `world_events` rows in DB.
    3) `WorldEngine.tick` completes matching future `prospective_memories` on event/check resolution.
    """
    from dataclasses import replace
    from companion_daemon.mind_v3.config import REPO_ROOT
    from companion_daemon.mind_v3.memory_river import MemoryRiver
    from companion_daemon.mind_v3.models import EpisodicMemory

    cfg = replace(
        _make_config(),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        bge_base_url="",
    )
    store = MindV3Store(":memory:")
    river = MemoryRiver(cfg, store)

    async def _fake_embed(text: str) -> list[float]:
        # Distinct orthogonal embeddings per semantic topic (shares entity "周祺" for包裹/快递 paraphrase)
        if "周祺" in text and ("快递" in text or "包裹" in text):
            return [1.0, 0.0, 0.0, 0.0]
        if "文学社" in text or "征文" in text:
            return [0.0, 1.0, 0.0, 0.0]
        if "桂花糕" in text:
            return [0.0, 0.0, 1.0, 0.0]
        if "课表" in text:
            return [0.0, 0.0, 0.0, 1.0]
        return [0.0, 0.0, 0.5, 0.5]

    river.embed_text = _fake_embed  # type: ignore[method-assign]

    try:
        t0 = datetime(2026, 12, 25, 14, 0, tzinfo=SHANGHAI_TZ)
        llm = _StubLLM(
            [
                {
                    "event": {
                        "causal_weight": "causal",
                        "summary": "顺路去东门驿站帮周祺取完包裹并放到她宿舍楼下。",
                        "unknown_boundary": "",
                        "involved_npcs": ["周祺"],
                    },
                    "npc_updates": [
                        {
                            "name": "周祺",
                            "recent_state": "刚收完驿站包裹",
                            "resolve_note": "取完周祺快递",
                        }
                    ],
                    "consumed_user_lead": "取完周祺快递",
                    "resolved_pending_checks": ["查完周祺还书时间", "带完嘉兴老街点心"],
                    "resolved_event_ids": ["we:fresh-signup"],
                    "embodied": {"activity": "回宿舍途中", "energy_delta": -0.05},
                }
            ]
        )
        we = WorldEngine(cfg, store, llm=llm, memory=river, bootstrap_day0_horizon=False)  # type: ignore[arg-type]

        # Seed: 1 >21d zombie causal arc + 1 fresh causal arc + prospective schedule + leads + checks + NPC note
        zombie_ev = WorldEvent(
            event_id="we:zombie-25d",
            occurred_at=t0 - timedelta(days=25),
            causal_weight="causal",
            summary="二十五天前学生会旧海报印刷排版拖延待确认",
            unknown_boundary="还没拿到印刷厂报价",
        )
        fresh_ev = WorldEvent(
            event_id="we:fresh-signup",
            occurred_at=t0 - timedelta(days=1),
            causal_weight="causal",
            summary="提交文学社征文稿件",
            unknown_boundary="等着周四下午确认收录",
        )
        store.add_world_event(zombie_ev)
        store.add_world_event(fresh_ev)
        store.add_memory(
            EpisodicMemory(
                mem_id="mem:we-prosp",
                kind="episodic_world",
                text="提交文学社征文稿件给社团负责同学",
                occurred_at=t0 - timedelta(days=1),
                known_by={"self"},
                prospective_at=t0 + timedelta(hours=3),
            )
        )

        # >21d zombie excluded by `since=` and `_active_open_causal_events`
        recent_open = store.open_causal_events(limit=10, since=t0 - timedelta(days=21))
        assert [e.event_id for e in recent_open] == ["we:fresh-signup"]

        # Seed paraphrased lead/checks/NPC notes
        we.record_user_lead("帮周祺留意包裹", at=t0)  # entity + BGE paraphrase only!
        we.record_user_lead("帮周祺取快递", at=t0)    # bigram paraphrase!
        we.record_user_lead("林远带了桂花糕", at=t0)  # unrelated: MUST stay!

        store.save_kv(
            "pending_world_checks",
            [
                "查好周祺图书馆还书时间",
                "帮忙带回嘉兴老街点心",
                "核对下周四课表调停通知",
            ],
            at=t0,
        )
        zq = [n for n in store.all_npcs() if n.name == "周祺"][0]
        zq.open_notes = ["帮周祺留意包裹", "帮周祺取快递", "周五一起去旧书店"]
        store.upsert_npc(zq)

        # Direct unit check of offline bigram paraphrase before async tick:
        we._consume_user_lead("林远带完桂花糕礼盒", at=t0)
        assert "林远带了桂花糕" not in we.get_user_leads()
        we.record_user_lead("林远带了桂花糕", at=t0)

        # Keep macro horizon fresh so `tick()` goes straight to `world_engine_step`
        bio_t0 = compute_biographical_stage(t0)
        store.save_kv(
            "macro_life_horizon",
            {"last_updated_at": (t0 - timedelta(hours=12)).isoformat(), "last_stage": bio_t0["life_stage"]},
            at=t0,
        )

        await we.tick(now=t0)

        # Paraphrased lead, pending checks, and NPC notes all resolved; unrelated entries untouched!
        assert we.get_user_leads() == ["林远带了桂花糕"]
        assert we.get_pending_world_checks() == ["核对下周四课表调停通知"]
        zq_after = [n for n in store.all_npcs() if n.name == "周祺"][0]
        assert zq_after.open_notes == ["周五一起去旧书店"]

        # Resolved WorldEvent completed matching prospective schedule while keeping episodic text!
        assert not river.prospective_countdown_cues(t0)
        mem_rows = [m for m in store.all_active_memories(limit=50) if m.mem_id == "mem:we-prosp"]
        assert len(mem_rows) == 1 and mem_rows[0].prospective_at is None

        # advance_macro_horizon (even with llm=None!) auto-closes >21d open causal arc without deleting event!
        we_no_llm = WorldEngine(cfg, store, llm=None, memory=river, bootstrap_day0_horizon=False)
        await we_no_llm.advance_macro_horizon(now=t0, force=True)
        assert store.open_causal_events(limit=20) == []
        assert any(e.event_id == "we:zombie-25d" for e in store.recent_world_events(limit=20))

        # WorldEngine(memory=None) still records NPC resolve_note into `last_resolved_cues`
        we_no_mem = WorldEngine(
            cfg,
            store,
            llm=_StubLLM([{"npc_updates": [{"name": "周祺", "resolve_note": "取完书店快递"}]}]),  # type: ignore[arg-type]
            memory=None,
            clock=FakeClock(t0 + timedelta(hours=3)),
            bootstrap_day0_horizon=False,
        )
        await we_no_mem.tick(now=t0 + timedelta(hours=3))
        assert "取完书店快递" in we_no_mem.last_resolved_cues
    finally:
        store.close()


def test_a2_sensory_adaptation_folding_and_attentional_focus_unfolding() -> None:
    """Commit A2 boundaries:
    1) Settled scene (>=45m or >=2 self turns at same location+appearance, calm physiology, empty/voiced
       friction, casual query) folds embodied header into 1-line `此刻坐标`.
    2) Fresh location/outfit change, physiological low energy/friction, 2-char short probes (`穿啥`/
       `在哪`/`冷吗`), and `compact_inbound=False` each immediately unfold full embodied details, while
       underlying `EmbodiedState` remains lossless throughout.
    """
    t0 = datetime(2026, 12, 20, 14, 0, tzinfo=SHANGHAI_TZ)
    store = MindV3Store(":memory:", clock=FakeClock(t0))
    we = WorldEngine(_make_config(), store, clock=FakeClock(t0))
    try:
        we.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="在书桌前整理读书笔记",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                physical_friction="",
                co_presence="周祺戴着耳机在看网课",
                weather="上海多云，13°C，微风",
                asleep=False,
                energy_level=0.78,
                updated_at=t0,
            )
        )

        # 1. Fresh arrival (10m dwell, 0 turns) -> EXPANDED
        wb_fresh = we.render_present_world(t0 + timedelta(minutes=10), compact_inbound=True, query_hint="晚饭吃啥")
        assert "外观与体感：米白高领毛衣配深灰百褶裙" in wb_fresh
        assert "此刻坐标：" not in wb_fresh

        # 2. Settled (>=45m dwell, updated_at refreshed cleanly <75m, calm state, casual query) -> FOLDED!
        t_settled = t0 + timedelta(minutes=50)
        we.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="在书桌前整理读书笔记",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                physical_friction="",
                co_presence="周祺戴着耳机在看网课",
                weather="上海多云，13°C，微风",
                asleep=False,
                energy_level=0.78,
                updated_at=t_settled,
            )
        )
        wb_folded = we.render_present_world(t_settled, compact_inbound=True, query_hint="晚饭打算吃点啥")
        assert "此刻坐标：华东师大宿舍（在书桌前整理读书笔记｜" in wb_folded
        assert "阶段：21岁" in wb_folded
        assert "外观与体感：" not in wb_folded
        assert "周祺戴着耳机" not in wb_folded

        # Underlying EmbodiedState remains 100% lossless!
        persisted = we.load_embodied()
        assert "米白高领毛衣" in persisted.appearance and "周祺戴着耳机" in persisted.co_presence

        # 3. Trigger (3): 2-char short probes AND single-entity roommate query immediately unfold!
        for short_q, expected_sub in (
            ("穿啥", "米白高领毛衣配深灰百褶裙"),
            ("在哪", "地点与活动：华东师大宿舍｜在书桌前整理读书笔记"),
            ("冷吗", "天气与身边环境：室外偏凉"),
            ("周祺回来没", "周祺戴着耳机在看网课"),
            ("你室友睡了吗", "周祺戴着耳机在看网课"),
            ("方便开语音吗", "周祺戴着耳机在看网课"),
        ):
            wb_short = we.render_present_world(t_settled, compact_inbound=True, query_hint=short_q)
            assert expected_sub in wb_short, f"short probe {short_q!r} failed to expand: {wb_short}"
            assert "此刻坐标：" not in wb_short

        # Co-presence change (new person walks in) immediately resets dwell & unfolds!
        we.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="在书桌前整理读书笔记",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                physical_friction="",
                co_presence="许桥敲门进来顺手递了张社团传单",
                weather="上海多云，13°C，微风",
                asleep=False,
                energy_level=0.78,
                updated_at=t_settled,
            )
        )
        wb_new_cp = we.render_present_world(t_settled, compact_inbound=True, query_hint="晚饭吃啥")
        assert "许桥敲门进来" in wb_new_cp and "此刻坐标：" not in wb_new_cp

        # Restore original co_presence at t0+50m so settled tests below proceed cleanly
        we.store.save_kv(
            "embodied_scene_anchor",
            {
                "location": "华东师大宿舍",
                "appearance": "米白高领毛衣配深灰百褶裙，长发低扎",
                "co_presence": "周祺戴着耳机在看网课",
                "changed_at": t0.isoformat(),
            },
            at=t0,
        )

        # 4. Trigger (4): non-compact (`compact_inbound=False`) expands!
        wb_full = we.render_present_world(t_settled, compact_inbound=False, query_hint="晚饭吃啥")
        assert "外观与体感：米白高领毛衣配深灰百褶裙" in wb_full

        # 5. Trigger (2): unvoiced physical_friction expands; once voiced, settles back cleanly!
        we.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="在书桌前整理读书笔记",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                physical_friction="右手腕搬书扭到还有点酸",
                co_presence="周祺戴着耳机在看网课",
                weather="上海多云，13°C，微风",
                asleep=False,
                energy_level=0.78,
                updated_at=t_settled,
            )
        )
        wb_fric = we.render_present_world(t_settled, compact_inbound=True, query_hint="晚饭吃啥")
        assert "当下现实限制：右手腕搬书扭到还有点酸" in wb_fric
        assert "此刻坐标：" not in wb_fric

        # Voiced friction + 2 self turns in same scene -> folds again until probed by "手腕"
        store.add_message(ChatMessage(id=None, speaker="user", text="怎么突然半天没回", at=t_settled))
        store.add_message(ChatMessage(id=None, speaker="self", text="刚刚右手腕搬书扭到还有点酸，先贴了膏药", at=t_settled + timedelta(minutes=1)))
        store.add_message(ChatMessage(id=None, speaker="user", text="注意别提重东西", at=t_settled + timedelta(minutes=2)))
        store.add_message(ChatMessage(id=None, speaker="self", text="好呀放心吧", at=t_settled + timedelta(minutes=4)))
        wb_refolded = we.render_present_world(t_settled + timedelta(minutes=5), compact_inbound=True, query_hint="等会聊")
        assert "此刻坐标：华东师大宿舍" in wb_refolded
        wb_wrist = we.render_present_world(t_settled + timedelta(minutes=5), compact_inbound=True, query_hint="手腕还疼吗")
        assert "当下现实限制：右手腕搬书扭到" in wb_wrist

        # 6. Trigger (1): changing location/appearance immediately resets dwell and unfolds!
        we.save_embodied(
            EmbodiedState(
                location="闵行校区图书馆三楼",
                current_activity="借两本散文集",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                physical_friction="",
                asleep=False,
                energy_level=0.78,
                updated_at=t_settled + timedelta(minutes=6),
            )
        )
        wb_moved = we.render_present_world(t_settled + timedelta(minutes=7), compact_inbound=True, query_hint="晚饭吃啥")
        assert "地点与活动：闵行校区图书馆三楼｜借两本散文集" in wb_moved
        assert "此刻坐标：" not in wb_moved

        # Even if dwell < 45m, >= 2 settled self turns AT THIS NEW SCENE folds it!
        t_lib = t_settled + timedelta(minutes=8)
        store.add_message(ChatMessage(id=None, speaker="self", text="刚在三楼找座位坐下", at=t_lib))
        store.add_message(ChatMessage(id=None, speaker="user", text="嗯嗯", at=t_lib + timedelta(minutes=1)))
        store.add_message(ChatMessage(id=None, speaker="self", text="翻开第一页了", at=t_lib + timedelta(minutes=5)))
        wb_turns_folded = we.render_present_world(t_lib + timedelta(minutes=6), compact_inbound=True, query_hint="哈哈")
        assert "此刻坐标：闵行校区图书馆三楼（借两本散文集｜" in wb_turns_folded

        # Trigger (2): low energy / physiological discomfort immediately unfolds settled scene!
        we.save_embodied(
            EmbodiedState(
                location="闵行校区图书馆三楼",
                current_activity="借两本散文集",
                appearance="米白高领毛衣配深灰百褶裙，长发低扎",
                physical_feel="精力正常",
                asleep=False,
                awake_hours=15.0,
                energy_level=0.20,
                updated_at=t_lib + timedelta(minutes=6),
            )
        )
        wb_tired = we.render_present_world(t_lib + timedelta(minutes=7), compact_inbound=True, query_hint="哈哈")
        assert "此刻坐标：" not in wb_tired and "很困" in wb_tired
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a3_bidirectional_personal_threads_progress_and_bottom_up_stall(tmp_path: Path) -> None:
    """Commit A3 boundaries:
    1) Top-down `personal_thread_updates` creates, silently advances even when `event: null`,
       and archives `"done"` threads while injecting active/stalled threads into prompt & world_block.
    2) Bottom-up triggers cleanly stall active threads: (a) low energy/valence or active
       `dominant_tide`, (b) unrelated `apply_self_intention` reroute, (c) high-involvement QQ chat.
    3) Active personal thread slot strictly capped at 2 (overflow archived to `archived_personal_threads`).
    """
    from dataclasses import replace
    from companion_daemon.mind_v3.config import REPO_ROOT
    from companion_daemon.mind_v3.runtime import MindV3Runtime

    base_t = datetime(2026, 12, 22, 10, 0, tzinfo=SHANGHAI_TZ)
    llm = _StubLLM(
        [
            # Tick 1 (event=None!): silently creates active personal thread!
            {
                "event": None,
                "embodied": {"location": "华东师大图书馆三楼", "activity": "整理现代文学读书报告目录"},
                "personal_thread_updates": [
                    {"title": "整理大三现代文学读书报告", "progress": "先列好三本参考书目录", "state": "active"}
                ],
            },
            # Tick 2 (event=None!): silently advances progress!
            {
                "event": None,
                "embodied": {"activity": "精读张爱玲流言章节摘录"},
                "personal_thread_updates": [
                    {"title": "整理大三现代文学读书报告", "progress": "写完前两章批注摘要", "state": "active"}
                ],
            },
            # Tick 3 (low energy <0.35 + untouched thread): bottom-up stalls active thread!
            {
                "event": None,
                "embodied": {"activity": "回宿舍瘫在桌前", "energy_delta": -0.60},
            },
            # Tick 4: reactivates stalled thread + adds a 2nd thread + triggers overflow cap (max 2)
            {
                "event": None,
                "embodied": {"activity": "精力缓过来了接着改报告"},
                "personal_thread_updates": [
                    {"title": "整理大三现代文学读书报告", "progress": "接着写第三部分提纲", "state": "active"},
                    {"title": "给嘉兴老街书店做寒假选书清单", "progress": "列了八本现当代散文", "state": "active"},
                ],
            },
            # Tick 5: marks 2nd thread done -> archived, while adding a new active thread (keeps <=2!)
            {
                "event": None,
                "embodied": {"activity": "做完书单核对"},
                "personal_thread_updates": [
                    {"title": "给嘉兴老街书店做寒假选书清单", "progress": "发给爸妈确认定稿", "state": "done"},
                    {"title": "把秋季社团活动报销发票贴好", "progress": "刚凑齐票据", "state": "active"},
                ],
            },
            # Tick 6: adding a 3rd simultaneous active thread enforces max 2 active cap & archives oldest!
            {
                "event": None,
                "embodied": {"activity": "收拾下周返乡行李"},
                "personal_thread_updates": [
                    {"title": "收拾月底回嘉兴的随身行李", "progress": "翻出大衣和常用药", "state": "active"},
                ],
            },
        ]
    )
    store = MindV3Store(":memory:", clock=FakeClock(base_t))
    cfg = replace(_make_config(), character_yaml_path=REPO_ROOT / "configs" / "character.yaml", bge_base_url="")
    store.save_kv(
        "macro_life_horizon",
        {"last_updated_at": base_t.isoformat(), "last_stage": compute_biographical_stage(base_t)["life_stage"]},
        at=base_t,
    )
    we = WorldEngine(cfg, store, llm=llm, clock=FakeClock(base_t), bootstrap_day0_horizon=False)  # type: ignore[arg-type]
    try:
        # Tick 1: silent event:null thread creation
        ev1 = await we.tick(now=base_t)
        assert ev1 is None
        assert store.recent_world_events(limit=5) == []
        ths1 = we.get_active_personal_threads()
        assert len(ths1) == 1 and ths1[0]["state"] == "active" and "三本参考书" in ths1[0]["progress"]
        assert "整理大三现代文学读书报告（推进中｜先列好三本参考书目录）" in we.render_present_world(base_t)

        # Tick 2: prompt injects existing active thread & tick silently updates progress
        ev2 = await we.tick(now=base_t + timedelta(hours=2))
        assert ev2 is None
        assert "整理大三现代文学读书报告" in llm.calls[-1]["user_prompt"]
        assert we.get_active_personal_threads()[0]["progress"] == "写完前两章批注摘要"

        # Tick 3: bottom-up low energy (<0.35) stalls untouched active thread!
        emb3 = we.load_embodied()
        emb3.awake_hours = 18.0  # forces Borbély energy well below 0.35 on decay/tick
        emb3.energy_level = 0.20
        emb3.updated_at = base_t + timedelta(hours=4)
        we.save_embodied(emb3)
        await we.tick(now=base_t + timedelta(hours=5))
        ths3 = we.get_active_personal_threads()
        assert ths3[0]["state"] == "stalled"
        assert "暂搁" in we.render_present_world(base_t + timedelta(hours=5))

        # Tick 4: restored morning energy reactivates + adds 2nd thread; then unrelated apply_self_intention stalls both!
        emb4 = we.load_embodied()
        emb4.awake_hours = 2.0
        emb4.energy_level = 0.88
        emb4.updated_at = base_t + timedelta(days=1)
        we.save_embodied(emb4)
        await we.tick(now=base_t + timedelta(days=1, hours=1))
        assert all(t["state"] == "active" for t in we.get_active_personal_threads())

        # Matching intention does NOT falsely stall the matching thread, unrelated intention DOES!
        we.apply_self_intention("继续整理大三现代文学读书报告", now=base_t + timedelta(days=1, hours=1, minutes=5))
        by_title_match = {t["title"]: t["state"] for t in we.get_active_personal_threads()}
        assert by_title_match["整理大三现代文学读书报告"] == "active"
        assert by_title_match["给嘉兴老街书店做寒假选书清单"] == "stalled"

        # Tick 5: done archival removes completed thread cleanly while adding 2nd active thread
        await we.tick(now=base_t + timedelta(days=1, hours=4))
        active_t5 = we.get_active_personal_threads()
        assert [t["title"] for t in active_t5] == [
            "整理大三现代文学读书报告",
            "把秋季社团活动报销发票贴好",
        ]
        archived = we._load_meta().get("archived_personal_threads") or []
        assert any(a["title"] == "给嘉兴老街书店做寒假选书清单" and a["state"] == "done" for a in archived)

        # Tick 6: adding a 3rd concurrent active thread enforces max-2 cap and archives oldest
        await we.tick(now=base_t + timedelta(days=1, hours=7))
        active_after = we.get_active_personal_threads()
        assert [t["title"] for t in active_after] == [
            "把秋季社团活动报销发票贴好",
            "收拾月底回嘉兴的随身行李",
        ]
        archived_after = we._load_meta().get("archived_personal_threads") or []
        assert any(a["title"] == "整理大三现代文学读书报告" for a in archived_after)
        # Negative control 1: two distinct threads sharing proper noun "嘉兴老街书店" MUST NOT collide!
        we.apply_personal_thread_updates(
            [
                {"title": "给嘉兴老街书店做寒假选书清单", "progress": "第一版", "state": "active"},
                {"title": "联系嘉兴老街书店换掉门口旧招牌", "progress": "问了两家广告店报价", "state": "active"},
            ],
            local=base_t + timedelta(days=2),
        )
        titles_now = [t["title"] for t in we.get_active_personal_threads()]
        assert "给嘉兴老街书店做寒假选书清单" in titles_now
        assert "联系嘉兴老街书店换掉门口旧招牌" in titles_now

        # Negative control 2: positive happy dominant_tide MUST NOT stall active threads!
        nb_happy = store.load_notebook()
        nb_happy.dominant_tide = "收到期刊初审通过的邮件开心到原地转圈"
        nb_happy.current_mood = "雀跃放松"
        store.save_notebook(nb_happy, at=base_t + timedelta(days=2, hours=1))
        emb_ok = we.load_embodied()
        emb_ok.awake_hours = 3.0
        emb_ok.energy_level = 0.85
        emb_ok.core_affect_valence = 0.30
        emb_ok.updated_at = base_t + timedelta(days=2, hours=1)
        we.save_embodied(emb_ok)
        await we.tick(now=base_t + timedelta(days=2, hours=3))
        assert all(t["state"] == "active" for t in we.get_active_personal_threads())

        # Concurrency check: stall_active_personal_threads called mid-tick LLM await MUST NOT be clobbered!
        class _ConcurrentRaceLLM:
            async def complete_json(self, **_kw: Any) -> tuple[dict[str, Any], Any]:
                we.stall_active_personal_threads(
                    now=base_t + timedelta(days=2, hours=6, minutes=1),
                    reason="并发QQ来消息先打断了",
                )
                return (
                    {"event": None, "embodied": {"activity": "回神接着收拾桌面"}},
                    type("T", (), {"cost_cny": 0.0, "prompt_tokens": 1, "cache_hit_tokens": 0, "completion_tokens": 1})(),
                )

        we.llm = _ConcurrentRaceLLM()  # type: ignore[assignment]
        await we.tick(now=base_t + timedelta(days=2, hours=6))
        after_race = we.get_active_personal_threads()
        assert all(t["state"] == "stalled" and "并发QQ" in t["progress"] for t in after_race)
    finally:
        store.close()

    # Trigger C: high-involvement QQ interaction in MindV3Runtime stalls an active personal thread!
    class _PlainStubLLM:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def complete_text(self, **kwargs: Any) -> tuple[str, str, Any]:
            from companion_daemon.mind_v3.models import CallTelemetry

            self.calls.append(kwargs)
            idx = len(self.calls)
            reply_line = (
                "食堂二楼糖醋排骨确实挺香的，我晚上看看吃啥"
                if idx == 1
                else "啊等等怎么突然出这种事，你现在人在哪儿先别慌跟我说说"
            )
            return (
                f"<想>先看看他说了啥</想>\n<说>\n{reply_line}\n</说>",
                "",
                CallTelemetry(
                    recorded_at=base_t,
                    provider="test",
                    model="test",
                    purpose=str(kwargs.get("purpose") or "chat"),
                    latency_ms=1,
                    prompt_tokens=10,
                    cache_hit_tokens=0,
                    completion_tokens=10,
                    cost_cny=0.0,
                ),
            )

        async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], Any]:
            from companion_daemon.mind_v3.models import CallTelemetry

            return (
                {},
                CallTelemetry(
                    recorded_at=base_t,
                    provider="test",
                    model="test",
                    purpose=str(kwargs.get("purpose") or "bookkeeper"),
                    latency_ms=1,
                    prompt_tokens=10,
                    cache_hit_tokens=0,
                    completion_tokens=5,
                    cost_cny=0.0,
                ),
            )

    class _NoopFeeds:
        async def fetch_all(self, *_a: Any, **_kw: Any) -> list[str]:
            return []

    class _NoopTarget:
        def __init__(self) -> None:
            self._seq = 0

        async def reply(self, **_kw: Any) -> dict[str, Any]:
            self._seq += 1
            return {"status": "ok", "retcode": 0, "data": {"message_id": f"m-reply-{self._seq}"}}

    cfg_rt = replace(
        _make_config(),
        db_path=tmp_path / "rt_a3.sqlite",
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        bge_base_url="",
        mind_output_mode="plain_tags",
    )
    rt_clock = FakeClock(base_t)
    noop_target = _NoopTarget()
    rt = MindV3Runtime(
        cfg_rt,
        llm=_PlainStubLLM(),  # type: ignore[arg-type]
        feeds=_NoopFeeds(),  # type: ignore[arg-type]
        reply_target_factory=lambda: noop_target,  # type: ignore[arg-type]
        clock=rt_clock,
        pacing_enabled=False,
    )
    try:
        rt.world.save_embodied(EmbodiedState(asleep=False, awake_hours=4.0, energy_level=0.80, updated_at=base_t))
        rt.world.apply_personal_thread_updates(
            {"title": "把社团展签排版调完", "progress": "调到第三页", "state": "active"},
            local=base_t,
        )
        assert rt.world.get_active_personal_threads()[0]["state"] == "active"
        # Casual routine 1-turn QQ chat MUST NOT falsely stall active personal threads!
        t_casual = base_t + timedelta(minutes=2)
        rt_clock.set(t_casual)
        await rt.handle_inbound_burst(
            [
                ChatMessage(
                    id=None,
                    speaker="user",
                    text="哈哈今天食堂二楼的糖醋排骨真不错你晚饭打算吃啥",
                    at=t_casual,
                    platform_msg_id="qq-casual-1",
                )
            ]
        )
        assert rt.world.get_active_personal_threads()[0]["state"] == "active"

        # High-involvement phasic crisis message DOES interrupt and stall active thread!
        t_urgent = base_t + timedelta(minutes=10)
        rt_clock.set(t_urgent)
        await rt.handle_inbound_burst(
            [
                ChatMessage(
                    id=None,
                    speaker="user",
                    text="完了出大事了！刚被通知我负责的展板全砸了，现在急得不行怎么办？！",
                    at=t_urgent,
                    platform_msg_id="qq-urgent-1",
                )
            ]
        )
        stalled_threads = rt.world.get_active_personal_threads()
        assert stalled_threads[0]["state"] == "stalled"
        assert "QQ消息" in stalled_threads[0]["progress"]
    finally:
        await rt.aclose()






