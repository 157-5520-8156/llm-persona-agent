"""Offline deterministic unit tests for Mind v3 Ring 3 (MediaPlugin, QQChannelPlugin, Runtime, FastAPI App & CLI)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from companion_daemon.image_generation import GeneratedImage
from companion_daemon.mind_v3.app import create_mind_v3_app
from companion_daemon.mind_v3.channel_qq import QQChannelPlugin
from companion_daemon.mind_v3.cli import build_parser
from companion_daemon.mind_v3.config import MindV3Config
from companion_daemon.mind_v3.media_plugin import MAX_WEB_SEARCH_CHARS, MediaPlugin
from companion_daemon.mind_v3.models import (
    SHANGHAI_TZ,
    CallTelemetry,
    ChatMessage,
    EmbodiedState,
    MindAction,
    NPCProfile,
    ScheduledWake,
    WorldEvent,
)
from companion_daemon.mind_v3.runtime import MindV3Runtime
from companion_daemon.mind_v3.store import MindV3Store
from companion_daemon.world_v2.qq_voice import SynthesizedVoiceNote
from companion_daemon.world_v2.web_search_executor import WebSearchBundle, WebSearchResultItem


# -------------------- Deterministic Test Doubles --------------------
def _make_config(tmp_path: Path, *, event_token: str | None = None) -> MindV3Config:
    return MindV3Config(
        primary_provider="deepseek",
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=tmp_path / "mind_v3.sqlite",
        prehistory_db_path=tmp_path / "nonexistent_prehistory.sqlite",
        character_yaml_path=tmp_path / "character.yaml",
        sticker_vault_dir=tmp_path / "sticker_vault",
        bge_base_url="http://127.0.0.1:8190/v1",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token="access-secret",
        onebot_event_token=event_token,
        target_user_id="123456789",
        counterpart_name="对方",
        ingress_coalesce_seconds=0.05,
    )


def _sample_png_bytes(color: tuple[int, int, int] = (230, 180, 120)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="PNG")
    return buf.getvalue()


class StubOneBotReplyTarget:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._msg_seq = 9000

    def _next_id(self) -> str:
        self._msg_seq += 1
        return str(self._msg_seq)

    async def reply(self, **kwargs: object) -> dict[str, Any]:
        mid = self._next_id()
        self.calls.append(("reply", str(kwargs.get("content") or "")))
        return {"status": "ok", "retcode": 0, "data": {"message_id": mid}}

    async def send_image(self, image_path: Path) -> dict[str, Any]:
        mid = self._next_id()
        self.calls.append(("send_image", str(image_path)))
        return {"status": "ok", "retcode": 0, "data": {"message_id": mid}}

    async def send_face(self, face_id: str) -> dict[str, Any]:
        mid = self._next_id()
        self.calls.append(("send_face", face_id))
        return {"status": "ok", "retcode": 0, "data": {"message_id": mid}}

    async def send_voice(self, audio_bytes: bytes) -> dict[str, Any]:
        mid = self._next_id()
        self.calls.append(("send_voice", len(audio_bytes)))
        return {"status": "ok", "retcode": 0, "data": {"message_id": mid}}

    async def react_with_emoji(self, message_id: str, emoji_id: str) -> dict[str, Any]:
        self.calls.append(("react_with_emoji", (message_id, emoji_id)))
        return {"status": "ok", "retcode": 0, "data": {}}

    async def delete_msg(self, message_id: str) -> dict[str, Any]:
        self.calls.append(("delete_msg", message_id))
        return {"status": "ok", "retcode": 0, "data": {}}

    async def send_poke(self) -> dict[str, Any]:
        self.calls.append(("send_poke", True))
        return {"status": "ok", "retcode": 0, "data": {}}


class StubImageGenerator:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Any = (),
    ) -> GeneratedImage:
        self.prompts.append(prompt)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(_sample_png_bytes((120, 180, 220)))
        return GeneratedImage(path=output_path, prompt=prompt, content_type="image/png")


class StubMemoryRiver:
    def __init__(self) -> None:
        self.core_life_atlas = "stub-atlas"
        self.bge_matched_count = 42


class StubLLMClient:
    def __init__(self) -> None:
        self.provider = "deepseek"
        self.model = "deepseek-chat"
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class StubWorldEngine:
    def __init__(self, embodied: EmbodiedState | None = None) -> None:
        self._embodied = embodied or EmbodiedState(
            location="华东师大丽娃河边",
            current_activity="饭后散步吹风",
            appearance="米白针织开衫配牛仔裤",
            weather="上海多云，17°C",
            asleep=False,
        )
        self.user_leads: list[str] = []
        self.reconciled: list[tuple[str, str]] = []
        self.tick_count = 0

    def load_embodied(self) -> EmbodiedState:
        return self._embodied

    def save_embodied(self, state: EmbodiedState) -> None:
        self._embodied = state

    def record_user_lead(self, lead: str) -> None:
        self.user_leads.append(lead)

    def async_reconcile_from_speech(
        self,
        *,
        note: str,
        npc_name: str = "",
        at: datetime | None = None,
    ) -> None:
        self.reconciled.append((note, npc_name))

    async def tick(self, *, now: datetime) -> WorldEvent | None:
        self.tick_count += 1
        return None

    def render_present_world(self, now: datetime) -> str:
        return f"此刻地点：{self._embodied.location}；天气：{self._embodied.weather}"


class StubMindCore:
    def __init__(self, actions: list[MindAction]) -> None:
        self.static_prefix = "stub-prefix"
        self._actions = list(actions)
        self.calls: list[dict[str, Any]] = []

    async def think(
        self,
        *,
        now: datetime,
        wakeup_kind: str,
        world_block: str,
        qq_feed_block: str,
        query_hint: str,
        recent_own_block: str = "",
        image_data_urls: list[str] | None = None,
        web_search_result: str = "",
    ) -> tuple[MindAction, CallTelemetry]:
        self.calls.append(
            {
                "now": now,
                "wakeup_kind": wakeup_kind,
                "world_block": world_block,
                "qq_feed_block": qq_feed_block,
                "query_hint": query_hint,
                "recent_own_block": recent_own_block,
                "image_data_urls": image_data_urls,
                "web_search_result": web_search_result,
            }
        )
        action = self._actions.pop(0) if self._actions else MindAction()
        tel = CallTelemetry(
            recorded_at=now,
            provider="deepseek",
            model="deepseek-chat",
            purpose=wakeup_kind,
            latency_ms=42,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=30,
            cost_cny=0.001,
        )
        return action, tel


# -------------------- 1. OneBot Parsing & Honest Recall --------------------
def test_onebot_event_parsing_and_group_filtering(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    media = MediaPlugin(cfg, store)
    qq = QQChannelPlugin(cfg, store, media, pacing_enabled=False)

    # Heartbeat ignored
    assert qq.parse_onebot_event({"post_type": "meta_event", "meta_event_type": "heartbeat"}) is None
    # Group message ignored
    assert (
        qq.parse_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 88888,
                "user_id": 123456789,
                "message_id": 1,
                "message": [{"type": "text", "data": {"text": "群里说话"}}],
            }
        )
        is None
    )
    # Wrong private user ignored
    assert (
        qq.parse_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 999999999,
                "message_id": 2,
                "message": [{"type": "text", "data": {"text": "陌生人"}}],
            }
        )
        is None
    )

    # Rich private C2C message (reply + text + face + Bilibili BV + image)
    ts = int(datetime(2026, 11, 25, 14, 30, tzinfo=SHANGHAI_TZ).timestamp())
    parsed = qq.parse_onebot_event(
        {
            "post_type": "message",
            "message_type": "private",
            "self_id": 55555,
            "user_id": 123456789,
            "message_id": "m-100",
            "time": ts,
            "message": [
                {"type": "reply", "data": {"id": "m-99"}},
                {"type": "text", "data": {"text": "快看这个视频 https://www.bilibili.com/video/BV1xx411c7mD"}},
                {"type": "face", "data": {"id": "179"}},
                {"type": "image", "data": {"file": "abc.png", "url": "https://img.example/a.png"}},
            ],
        }
    )
    assert parsed is not None
    assert parsed["kind"] == "message"
    assert parsed["reply_to_msg_id"] == "m-99"
    assert parsed["bilibili_bvids"] == ["BV1xx411c7mD"]
    assert len(parsed["attachments"]) == 1
    assert parsed["attachments"][0]["kind"] == "image"
    assert "[doge]" in parsed["message"].text
    assert parsed["message"].platform_msg_id == "m-100"

    # Private poke notice
    poke = qq.parse_onebot_event(
        {
            "post_type": "notice",
            "notice_type": "notify",
            "sub_type": "poke",
            "self_id": 55555,
            "user_id": 123456789,
            "target_id": 55555,
            "time": ts + 5,
            "raw_info": [{"txt": "戳了戳知栀的丸子头"}],
        }
    )
    assert poke is not None
    assert poke["kind"] == "poke"
    assert poke["message"].modality == "poke"
    assert "戳了戳知栀的丸子头" in poke["message"].text
    store.close()


def test_friend_recall_honesty_seen_vs_unseen_and_sensory_feed(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    media = MediaPlugin(cfg, store)
    qq = QQChannelPlugin(cfg, store, media, pacing_enabled=False)

    t0 = datetime(2026, 11, 25, 10, 0, tzinfo=SHANGHAI_TZ)
    # Message 1: seen & replied to -> seen_before_recall must be True
    m1 = ChatMessage(id=None, speaker="user", text="刚才想说我其实挺紧张的", at=t0, platform_msg_id="u-1")
    store.add_message(m1)
    store.save_kv("last_processed_user_msg_id", m1.id)
    store.add_message(ChatMessage(id=None, speaker="self", text="别紧张啦慢慢来", at=t0 + timedelta(minutes=1), platform_msg_id="s-1"))

    # Recall M1 after we processed it
    r1 = qq.parse_onebot_event(
        {
            "post_type": "notice",
            "notice_type": "friend_recall",
            "self_id": 55555,
            "user_id": 123456789,
            "message_id": "u-1",
            "time": int((t0 + timedelta(minutes=2)).timestamp()),
        }
    )
    assert r1 is not None
    assert r1["kind"] == "friend_recall"
    assert r1["seen_before_recall"] is True

    # Message 2: 3 hours later, NOT processed yet -> seen_before_recall must be False!
    t1 = t0 + timedelta(hours=3)
    m2 = ChatMessage(id=None, speaker="user", text="绝对不该泄露的未读秘密", at=t1, platform_msg_id="u-2")
    store.add_message(m2)
    r2 = qq.parse_onebot_event(
        {
            "post_type": "notice",
            "notice_type": "friend_recall",
            "self_id": 55555,
            "user_id": 123456789,
            "message_id": "u-2",
            "time": int((t1 + timedelta(seconds=8)).timestamp()),
        }
    )
    assert r2 is not None
    assert r2["seen_before_recall"] is False

    # Add a pending come_back wake and shared copresence (within 30m TTL)
    qq.set_shared_copresence("B站视频 BV1xx411c7mD", at=t1 + timedelta(hours=1, minutes=50))
    store.schedule_wake(
        ScheduledWake(
            wake_id="cb-1",
            kind="come_back",
            due_at=t1 + timedelta(minutes=40),
            note="下课后聊聊那本书",
        )
    )

    feed = qq.render_sensory_feed(t1 + timedelta(hours=2), is_inbound=False)
    assert "—— 间隔约 3 小时 ——" in feed
    assert "撤回前我刚瞥见是：“刚才想说我其实挺紧张的”" in feed
    assert "撤回了一条消息，我没来得及看清内容" in feed
    assert "绝对不该泄露的未读秘密" not in feed  # Strictly never leak unread recall!
    assert "当前共同看着的内容：B站视频 BV1xx411c7mD" in feed
    assert "下课后聊聊那本书" in feed
    assert "截至此刻" in feed
    # Zero hardcoded bossy *_note directives
    assert "gap_note" not in feed
    assert "rhythm_note" not in feed
    # After 30m TTL, shared_copresence naturally expires
    expired_feed = qq.render_sensory_feed(t1 + timedelta(hours=3), is_inbound=False)
    assert "当前共同看着的内容" not in expired_feed
    store.close()


# -------------------- 2. MediaPlugin (Voice Guard, Stickers, Web Search, Photos, Image Prep) --------------------
def test_media_plugin_doubao_only_voice_no_dashscope_misroute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")

    # Even if qwen_api_key IS set, missing DOUBAO_SPEECH_API_KEY must NEVER call DashScope!
    settings_no_doubao = SimpleNamespace(
        voice_enabled=True,
        doubao_speech_api_key="",
        doubao_speech_voice="S_jvguO05k2",
        doubao_speech_resource_id="seed-icl-2.0",
        qwen_api_key="sk-dashscope-should-never-be-called",
        qwen_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    called = False

    async def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("Should not invoke synthesis when Doubao credentials are missing")

    monkeypatch.setattr(
        "companion_daemon.mind_v3.media_plugin.synthesize_companion_voice_note",
        _fail_if_called,
    )
    media = MediaPlugin(cfg, store, settings=settings_no_doubao)  # type: ignore[arg-type]
    assert asyncio.run(media.synthesize_voice("晚上好呀")) is None
    assert called is False

    # When Doubao IS configured, qwen_api_key is forced empty so qq_voice can NEVER fall through to DashScope.
    captured_settings: list[Any] = []

    async def _stub_synth(text: str, *, settings: Any = None, **kwargs: Any) -> SynthesizedVoiceNote:
        captured_settings.append(settings)
        return SynthesizedVoiceNote(
            voice_id="voice-20261125T120000Z-abcdef1234",
            spoken_text=text,
            voice_name="沈知栀·豆包声音复刻2.0原声",
            model_name="seed-icl-2.0",
            audio_bytes=b"RIFF....WAVEfmt ",
            duration_seconds=1.8,
        )

    monkeypatch.setattr(
        "companion_daemon.mind_v3.media_plugin.synthesize_companion_voice_note",
        _stub_synth,
    )
    settings_with_doubao = SimpleNamespace(
        voice_enabled=True,
        doubao_speech_api_key="doubao-live-key",
        doubao_speech_app_id="app-123",
        doubao_speech_voice="S_jvguO05k2",
        doubao_speech_resource_id="seed-icl-2.0",
        qwen_api_key="sk-dashscope-must-be-cleared",
    )
    media2 = MediaPlugin(cfg, store, settings=settings_with_doubao)  # type: ignore[arg-type]
    audio = asyncio.run(media2.synthesize_voice("刚下晚自习"))
    assert audio == b"RIFF....WAVEfmt "
    assert len(captured_settings) == 1
    assert captured_settings[0].qwen_api_key == ""
    assert captured_settings[0].doubao_speech_voice == "S_jvguO05k2"
    store.close()


def test_media_plugin_stickers_photo_and_image_data_url(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    stub_gen = StubImageGenerator()
    media = MediaPlugin(cfg, store, image_generator=stub_gen, photo_dir=tmp_path / "photos")

    # Stickers resolve + collect
    assert media.resolve_sticker_path("无语猫") is not None
    assert media.resolve_sticker_path("meme:cat_eyeroll") is not None

    meme_file = tmp_path / "user_meme.png"
    meme_file.write_bytes(_sample_png_bytes((200, 100, 150)))
    data_url = asyncio.run(media.load_image_as_data_url(str(meme_file)))
    assert data_url is not None and data_url.startswith("data:image/png;base64,")

    collected = media.collect_user_sticker(source_ref="att:user_meme", note="哈哈偷了这张猫猫图", data_url=data_url)
    assert collected is not None
    assert collected.option_id.startswith("meme:user_")
    assert media.resolve_sticker_path(collected.option_id) is not None

    # Living photo rendering with M6 mobile camera realism + API compliance guard
    photo_path = asyncio.run(
        media.render_living_photo(
            "傍晚在丽娃河边拍到的橘色晚霞和湖面反光",
            appearance="米白针织衫",
            weather="上海多云，17°C",
        )
    )
    assert photo_path is not None and photo_path.is_file()
    assert len(stub_gen.prompts) == 1
    assert "smartphone" in stub_gen.prompts[0].lower()
    assert "zero studio strobe lighting" in stub_gen.prompts[0].lower()

    # Non-compliant prompt blocked strictly at image render API check
    blocked = asyncio.run(
        media.render_living_photo("explicit sex nsfw nude body", appearance="", weather="")
    )
    assert blocked is None
    assert len(stub_gen.prompts) == 1
    store.close()


# -------------------- 3. Multi-Bubble Delivery, Recall 120s Window & Wakes --------------------
def test_deliver_action_and_recall_120s_window(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    stub_gen = StubImageGenerator()
    media = MediaPlugin(cfg, store, image_generator=stub_gen, photo_dir=tmp_path / "photos")
    stub_target = StubOneBotReplyTarget()
    qq = QQChannelPlugin(
        cfg,
        store,
        media,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )

    now = datetime(2026, 11, 25, 15, 0, tzinfo=SHANGHAI_TZ)
    # Seed own message sent 40 seconds ago (within 120s recall window)
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="打错字了",
            at=now - timedelta(seconds=40),
            platform_msg_id="self-recent-1",
        )
    )

    action = MindAction(
        inner_thought="撤回错字再补两句",
        messages=["啊刚刚打错字了", "我是想说今晚去食堂吃面"],
        react_emoji="赞",
        poke=True,
        recall_own_last=True,
        sticker="qq-face:179",
        come_back_minutes=30,
        come_back_note="吃完饭再聊",
        micro_followup="对了记得带伞",
        micro_followup_seconds=5,  # should clamp to 10s!
    )
    delivered = asyncio.run(qq.deliver_action(action, now=now, reply_to_platform_id="u-55"))
    assert any(d.startswith("react:128077") for d in delivered)
    assert "recall:self-recent-1" in delivered
    assert "poke" in delivered
    assert "sticker:qq-face:179" in delivered
    assert "come_back:30m" in delivered
    assert "micro_followup:10s" in delivered

    methods = [c[0] for c in stub_target.calls]
    assert "react_with_emoji" in methods
    assert "delete_msg" in methods
    assert "send_poke" in methods
    assert methods.count("reply") == 2
    assert "send_face" in methods

    # Now test recall past QQ's 120s physical window (must NOT call delete_msg)
    old_target = StubOneBotReplyTarget()
    qq_old = QQChannelPlugin(
        cfg,
        store,
        media,
        reply_target_factory=lambda: old_target,
        pacing_enabled=False,
    )
    later = now + timedelta(seconds=180)
    asyncio.run(qq_old.deliver_action(MindAction(recall_own_last=True), now=later))
    assert not any(c[0] == "delete_msg" for c in old_target.calls)
    store.close()


# -------------------- 4. Runtime: Web Search (>500 chars!), Native Vision, Wakes & Sleep Skip --------------------
def test_runtime_web_search_two_step_no_196_truncation_and_world_reconcile(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")

    long_summary_a = (
        "华东师范大学闵行校区樱桃河畔本周举办秋季银杏诗歌市集，周六下午两点到六点开放，现场有中文系同学手工印制的诗签、"
        "旧书交换摊位和桂花热饮，校外朋友刷身份证可预约入校；现场还设有一处露天读诗麦和古籍修复体验角，凭集章卡片可以领一枚限定银杏书签。"
    ) * 3
    long_summary_b = (
        "上海气象台发布本周后半段天气趋势：周六白天多云转晴，最高气温19度，傍晚微风转凉到12度，体感清爽舒适，"
        "很适合带一件轻薄针织开衫或风衣出门散步；周日午后可能转为阴天并伴随零星小雨，外出建议备一把折叠伞。"
    ) * 3

    async def _stub_search(query: str) -> WebSearchBundle:
        return WebSearchBundle(
            query=query,
            provider="override",
            ok=True,
            results=(
                WebSearchResultItem("W1", "华师大秋季银杏诗歌市集公告", "华师大青年", "2026-11-24", "", long_summary_a),
                WebSearchResultItem("W2", "上海周末天气预报", "上海天气", "2026-11-25", "", long_summary_b),
            ),
        )

    media = MediaPlugin(cfg, store, web_search_fn=_stub_search)
    stub_target = StubOneBotReplyTarget()
    stub_world = StubWorldEngine()
    stub_mind = StubMindCore(
        actions=[
            MindAction(inner_thought="我刚不太确定开放时间，查一下", web_search_query="华师大银杏诗歌市集时间"),
            MindAction(
                inner_thought="查到了，顺口告诉他",
                messages=["我刚用手机搜了下", "说是周六下午两点到六点，还有诗签和热饮诶"],
                notebook_update={
                    "world_lead_from_user": "去愚园路那家旧书店逛逛",
                    "external_unknown_check": {"note": "问问妈妈书店新书摆好了没", "npc_name": "沈岚"},
                },
            ),
        ]
    )
    runtime = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=stub_world,
        media=media,
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )

    img_file = tmp_path / "inbound_cat.png"
    img_file.write_bytes(_sample_png_bytes((50, 90, 140)))
    now = datetime(2026, 11, 25, 16, 0, tzinfo=SHANGHAI_TZ)
    inbound = ChatMessage(
        id=None,
        speaker="user",
        text="你们学校银杏市集几点开始呀？顺便看我拍的猫",
        at=now,
        platform_msg_id="u-200",
        attachments=[{"kind": "image", "path": str(img_file)}],
    )
    action = asyncio.run(runtime.handle_inbound_burst([inbound], now=now))
    assert len(action.messages) == 2
    assert len(stub_mind.calls) == 2

    # Native multimodal vision passthrough (NO 17K-token vision detour!)
    assert stub_mind.calls[0]["image_data_urls"] is not None
    assert stub_mind.calls[0]["image_data_urls"][0].startswith("data:image/png;base64,")

    # Search result in Pass 2 preserves > 500 chars and <= 1600 chars (NEVER truncated to 196!)
    search_passed = stub_mind.calls[1]["web_search_result"]
    assert search_passed.startswith("【刚用手机联网搜到的结果")
    assert len(search_passed) > 500
    assert len(search_passed) <= MAX_WEB_SEARCH_CHARS
    assert "桂花热饮" in search_passed
    assert "最高气温19度" in search_passed

    # World lead & external unknown check forwarded cleanly
    assert stub_world.user_leads == ["去愚园路那家旧书店逛逛"]
    assert stub_world.reconciled == [("问问妈妈书店新书摆好了没", "沈岚")]
    store.close()


def test_runtime_micro_followup_cancellation_come_back_and_sleep_skip(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    stub_target = StubOneBotReplyTarget()
    stub_world = StubWorldEngine()
    stub_mind = StubMindCore(
        actions=[
            MindAction(
                inner_thought="先回一句，等下补一句",
                messages=["好呀我先去拿快递"],
                micro_followup="对了楼下便利店关东煮今天打折",
                micro_followup_seconds=20,
            ),
            MindAction(
                inner_thought="忙完了回来找他聊",
                messages=["拿完快递回来啦"],
            ),
        ]
    )
    runtime = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=stub_world,
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )

    t0 = datetime(2026, 11, 25, 17, 0, tzinfo=SHANGHAI_TZ)
    asyncio.run(
        runtime.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="你现在忙吗", at=t0, platform_msg_id="u-301")],
            now=t0,
        )
    )
    assert len(store.pending_wakes()) == 1
    assert store.pending_wakes()[0].kind == "micro_followup"

    # Case A: User interjects BEFORE micro_followup fires -> deterministically cancelled!
    store.add_message(
        ChatMessage(id=None, speaker="user", text="哈哈别忘了拿门禁卡", at=t0 + timedelta(seconds=5), platform_msg_id="u-302")
    )
    fired = asyncio.run(runtime.process_due_wakes(now=t0 + timedelta(seconds=30)))
    assert fired == 0
    assert store.pending_wakes() == []
    assert not any("关东煮" in str(c[1]) for c in stub_target.calls)

    # Case B: Uninterrupted micro_followup fires cleanly!
    latest_id = store.latest_message_id()
    store.schedule_wake(
        ScheduledWake(
            wake_id="mf-clean",
            kind="micro_followup",
            due_at=t0 + timedelta(seconds=50),
            note="micro_followup",
            messages=["差点忘了说晚安前把窗户关上"],
            created_after_msg_id=latest_id,
        )
    )
    fired2 = asyncio.run(runtime.process_due_wakes(now=t0 + timedelta(seconds=55)))
    assert fired2 == 1
    assert any("差点忘了说晚安前把窗户关上" in str(c[1]) for c in stub_target.calls)

    # Case C: Living check-in silently skips when asleep
    stub_world.save_embodied(EmbodiedState(asleep=True))
    asleep_action = asyncio.run(runtime.run_living_checkin(now=t0 + timedelta(hours=6)))
    assert asleep_action is None

    # Case D: Awake come_back wake triggers run_living_checkin with wake.note hint
    stub_world.save_embodied(EmbodiedState(asleep=False))
    store.schedule_wake(
        ScheduledWake(
            wake_id="cb-wake",
            kind="come_back",
            due_at=t0 + timedelta(hours=1),
            note="拿完快递回来续聊",
        )
    )
    fired3 = asyncio.run(runtime.process_due_wakes(now=t0 + timedelta(hours=1, minutes=1)))
    assert fired3 == 1
    assert stub_mind.calls[-1]["wakeup_kind"] == "come_back"
    assert stub_mind.calls[-1]["query_hint"] == "拿完快递回来续聊"
    assert any("拿完快递回来啦" in str(c[1]) for c in stub_target.calls)
    store.close()


# -------------------- 5. FastAPI Endpoints & CLI --------------------
def test_fastapi_app_onebot_event_health_and_snapshot(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, event_token="secret-webhook-token")
    store = MindV3Store(":memory:")
    store.upsert_npc(
        NPCProfile(
            npc_id="npc:linwan",
            name="林晚",
            relation="室友",
            recent_state="在图书馆写论文",
        )
    )
    store.add_world_event(
        WorldEvent(
            event_id="ev-1",
            occurred_at=datetime(2026, 11, 25, 13, 0, tzinfo=SHANGHAI_TZ),
            causal_weight="ambient",
            summary="丽娃河边起了点风，银杏叶落了一地",
        )
    )

    stub_target = StubOneBotReplyTarget()
    stub_mind = StubMindCore(
        actions=[MindAction(inner_thought="打招呼", messages=["我在呢，刚刷手机"])]
    )
    runtime = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    app = create_mind_v3_app(runtime=runtime, start_scheduler=False)

    with TestClient(app) as client:
        # 1. GET /health
        h = client.get("/health")
        assert h.status_code == 200
        h_json = h.json()
        assert h_json["status"] == "ok"
        assert h_json["engine"] == "mind_v3"
        assert h_json["provider"] == "deepseek"
        assert h_json["model"] == "deepseek-chat"
        assert h_json["bge_prehistory_matched"] == 42
        assert h_json["writable"] is True
        assert "scheduler" in h_json
        assert "usage_24h" in h_json
        assert "embodied" in h_json
        assert "notebook_mood" in h_json

        # 2. POST /onebot/event rejects bad token
        bad = client.post(
            "/onebot/event",
            json={"post_type": "meta_event"},
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert bad.status_code == 401

        # 3. POST /onebot/event accepts valid token & ignores heartbeat / group fast
        hb = client.post(
            "/onebot/event",
            json={"post_type": "meta_event", "meta_event_type": "heartbeat"},
            headers={"Authorization": "Bearer secret-webhook-token"},
        )
        assert hb.status_code == 200
        assert hb.json() == {"status": "ok"}

        grp = client.post(
            "/onebot/event",
            json={
                "post_type": "message",
                "message_type": "group",
                "group_id": 10001,
                "user_id": 123456789,
                "message_id": "g-1",
                "message": [{"type": "text", "data": {"text": "群消息"}}],
            },
            headers={"X-Signature": "secret-webhook-token"},
        )
        assert grp.status_code == 200
        assert store.recent_messages(10) == []

        # 4. POST /onebot/event enqueues private C2C message non-blockingly
        priv = client.post(
            "/onebot/event",
            json={
                "post_type": "message",
                "message_type": "private",
                "self_id": 55555,
                "user_id": 123456789,
                "message_id": "p-900",
                "time": int(datetime(2026, 11, 25, 18, 0, tzinfo=SHANGHAI_TZ).timestamp()),
                "message": [{"type": "text", "data": {"text": "晚饭吃了吗"}}],
            },
            headers={"Authorization": "Bearer secret-webhook-token"},
        )
        assert priv.status_code == 200
        assert priv.json() == {"status": "ok"}
        assert any(m.platform_msg_id == "p-900" for m in store.recent_messages(10))

        # 5. GET /mind-v3/snapshot returns loopback read-only snapshot
        snap = client.get("/mind-v3/snapshot")
        assert snap.status_code == 200
        s_json = snap.json()
        assert "notebook" in s_json
        assert "recent_messages" in s_json
        assert "world_events" in s_json
        assert "npcs" in s_json
        assert "pending_wakes" in s_json
        assert "usage_24h" in s_json
        assert len(s_json["npcs"]) == 1
        assert len(s_json["world_events"]) == 1

    # 6. CLI arg parser sanity check
    args = build_parser().parse_args(["--host", "127.0.0.1", "--port", "8787", "--provider", "gemini"])
    assert args.host == "127.0.0.1"
    assert args.port == 8787
    assert args.provider == "gemini"
    store.close()


@pytest.mark.asyncio
async def test_rich_inbound_video_forward_file_and_bilibili_enrichment(tmp_path: Path) -> None:
    """Verify OneBot video/forward/file parsing + inbound Bilibili & rich attachment enrichment."""
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    media = MediaPlugin(cfg, store)
    qq = QQChannelPlugin(cfg, store, media, pacing_enabled=False)

    # 1. Parse video, forward, file, and multimsg json card without dropping
    for seg, expected_kind, expected_marker in [
        ({"type": "video", "data": {"file": "clip.mp4", "url": "https://cdn.example/clip.mp4"}}, "video", "短视频"),
        ({"type": "forward", "data": {"id": "fwd-42"}}, "forward", "合并转发"),
        ({"type": "file", "data": {"file": "notes.txt", "name": "notes.txt", "file_size": 128}}, "file", "notes.txt"),
    ]:
        parsed = qq.parse_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "self_id": 55555,
                "user_id": 123456789,
                "message_id": f"m-{expected_kind}",
                "message": [seg],
            }
        )
        assert parsed is not None
        assert parsed["message"].modality == expected_kind
        assert expected_marker in parsed["message"].text
        assert parsed["attachments"][0]["kind"] == expected_kind

    # 2. Runtime enriches forward & b23.tv Bilibili shortlink cleanly into stored message & sensory feed
    async def fake_rich(**kwargs: Any) -> str:
        return f"{kwargs['text']}\n【合并转发聊天记录：\n- 室友：周五六点半准时碰头】"

    async def fake_bili(text: str) -> tuple[str, str]:
        return ("BV1ab411c7mD", "B站热门视频《秋日梧桐漫步》（BV号：BV1ab411c7mD）；字幕原文实读：风吹过武康路")

    media.enrich_inbound_rich_attachments = fake_rich  # type: ignore[method-assign]
    media.enrich_inbound_bilibili = fake_bili  # type: ignore[method-assign]

    stub_mind = StubMindCore(
        actions=[
            MindAction(
                inner_thought="这个视频挺有意思",
                messages=["这个拍得好好看 https://www.bilibili.com/video/BV1ab411c7mD"],
            )
        ]
    )
    stub_target = StubOneBotReplyTarget()
    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        media=media,
        qq=qq,
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    now = datetime(2026, 11, 26, 17, 0, tzinfo=SHANGHAI_TZ)
    m_fwd = ChatMessage(
        id=None,
        speaker="user",
        text="[发来一条合并转发聊天记录]",
        at=now,
        modality="forward",
        attachments=[{"kind": "forward", "id": "fwd-42"}],
    )
    m_bili = ChatMessage(
        id=None,
        speaker="user",
        text="你看这个 https://b23.tv/abcXYZ1",
        at=now + timedelta(seconds=1),
        modality="text",
    )
    await rt.handle_inbound_burst([m_fwd, m_bili], now=now + timedelta(seconds=2))

    assert "周五六点半准时碰头" in stub_mind.calls[0]["query_hint"]
    assert "对方分享的B站视频实看：B站热门视频《秋日梧桐漫步》" in stub_mind.calls[0]["query_hint"]
    assert "BV1ab411c7mD" in qq.active_shared_copresence(now + timedelta(seconds=5))
    store.close()


@pytest.mark.asyncio
async def test_dual_track_civitai_lora_photo_routing(tmp_path: Path) -> None:
    """Verify Track 1 everyday SFW vs Track 2 Civitai Celia LoRA routing (including pending reconcile & hard safety block)."""
    from companion_daemon.image_generation import GeneratedImage, ImageGenerationProviderError

    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    sfw_calls: list[str] = []
    lora_calls: list[str] = []

    class FakeSFWGen:
        async def generate(self, prompt: str, *, output_path: Path, **_: Any) -> GeneratedImage:
            sfw_calls.append(prompt)
            output_path.write_bytes(b"\x89PNG\r\n\x1a\nfake-sfw")
            return GeneratedImage(path=output_path, prompt=prompt, content_type="image/png")

    class FakeCivitaiLoraGen:
        def __init__(self) -> None:
            self.attempts = 0

        async def generate(self, prompt: str, *, output_path: Path, **_: Any) -> GeneratedImage:
            self.attempts += 1
            lora_calls.append(prompt)
            if self.attempts == 1:
                raise ImageGenerationProviderError(
                    provider="civitai_template", kind="pending", detail="image_provider_pending:wf-1"
                )
            output_path.write_bytes(b"\xff\xd8\xff\xe0fake-lora-jpg")
            return GeneratedImage(path=output_path, prompt=prompt, content_type="image/jpeg")

    fake_lora = FakeCivitaiLoraGen()
    media = MediaPlugin(
        cfg,
        store,
        image_generator=FakeSFWGen(),  # type: ignore[arg-type]
        civitai_image_generator=fake_lora,  # type: ignore[arg-type]
        photo_dir=tmp_path / "photos",
    )

    # Patch asyncio.sleep so pending reconciliation runs instantly in test
    orig_sleep = asyncio.sleep
    async def _fast_sleep(_sec: float) -> None:
        await orig_sleep(0)

    import companion_daemon.mind_v3.media_plugin as mp_mod
    mp_mod.asyncio.sleep = _fast_sleep  # type: ignore[assignment]
    try:
        # 1. Everyday photo -> Track 1 SFW
        p_sfw = await media.render_living_photo(
            "图书馆靠窗书桌前随手自拍，举着热拿铁微笑",
            appearance="米白针织衫",
            weather="上海晴 15°C",
        )
        assert p_sfw is not None and p_sfw.is_file()
        assert len(sfw_calls) == 1 and len(lora_calls) == 0

        # 2. Private/suggestive scene -> Track 2 Civitai LoRA (reconciles pending cleanly!)
        p_lora = await media.render_living_photo(
            "刚洗完澡穿着吊带睡衣在床边自拍，只给你看",
            appearance="米白色真丝吊带睡裙",
            weather="上海夜里 11°C",
        )
        assert p_lora is not None and p_lora.is_file()
        assert len(lora_calls) == 2 and fake_lora.attempts == 2
        assert "Celia" in lora_calls[0]

        # 3. Hard illegal safety block ALWAYS refuses across all tracks
        p_blocked = await media.render_living_photo(
            "暴力血腥 gore 场面自拍",
            appearance="",
            weather="",
        )
        assert p_blocked is None

        assets = store.recent_media_assets(limit=10, kind="living_photo")
        tracks = {a["metadata"].get("track") for a in assets}
        assert tracks == {"sfw_everyday", "civitai_lora"}
    finally:
        mp_mod.asyncio.sleep = orig_sleep
        store.close()


@pytest.mark.asyncio
async def test_qq_startup_backfill_fresh_anchor_and_downtime_recovery(tmp_path: Path) -> None:
    """Verify QQ backfill never replays pre-save chats on fresh DB, and recovers missed bursts after downtime."""
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    stub_mind = StubMindCore(actions=[MindAction(inner_thought="收到补录消息", messages=["刚看到，刚才电脑睡着了"])])
    stub_target = StubOneBotReplyTarget()
    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    t0 = datetime(2026, 11, 26, 10, 0, tzinfo=SHANGHAI_TZ)

    # 1. Fresh empty DB: sets anchor, never fetches or replays pre-save history
    called = 0
    async def fetcher_should_not_run() -> list[dict[str, Any]]:
        nonlocal called
        called += 1
        return []

    rep_fresh = await rt.backfill_missed_qq_messages(now=t0, history_fetcher=fetcher_should_not_run)
    assert rep_fresh["status"] == "fresh_anchor_set"
    assert called == 0

    # 2. Simulate existing chat at 10:00, daemon offline until 11:00, 2 missed user bubbles at 10:30 & 10:31
    store.add_message(ChatMessage(id=None, speaker="user", text="早安", at=t0, platform_msg_id="old-1"))
    t_back = t0 + timedelta(hours=1)
    async def fetcher_downtime() -> list[dict[str, Any]]:
        return [
            {
                "message_id": "old-1",
                "message_type": "private",
                "sender": {"user_id": 123456789},
                "time": int(t0.timestamp()),
                "message": [{"type": "text", "data": {"text": "早安"}}],
            },
            {
                "message_id": "missed-1",
                "message_type": "private",
                "sender": {"user_id": 123456789},
                "time": int((t0 + timedelta(minutes=30)).timestamp()),
                "message": [{"type": "text", "data": {"text": "在吗"}}],
            },
            {
                "message_id": "missed-2",
                "message_type": "private",
                "sender": {"user_id": 123456789},
                "time": int((t0 + timedelta(minutes=31)).timestamp()),
                "message": [{"type": "text", "data": {"text": "中午吃啥"}}],
            },
        ]

    rep = await rt.backfill_missed_qq_messages(now=t_back, history_fetcher=fetcher_downtime)
    assert rep["status"] == "ok"
    assert rep["replayed"] == 2
    assert len(stub_mind.calls) == 1
    assert "在吗" in stub_mind.calls[0]["query_hint"] and "中午吃啥" in stub_mind.calls[0]["query_hint"]
    store.close()


@pytest.mark.asyncio
async def test_real_world_interactions_and_gardenia_dashboard_endpoints(tmp_path: Path) -> None:
    """Verify transfer / takeaway / parcel / custom interactions + Gardenia Dashboard HTTP endpoints."""
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    stub_mind = StubMindCore(
        actions=[
            MindAction(inner_thought="居然转了52块让我喝奶茶，有点不好意思又好笑", messages=["干嘛突然转账啦"]),
            MindAction(inner_thought="把子肉送到楼下了！", messages=["哇外卖到了我马上下楼拿"]),
        ]
    )
    stub_target = StubOneBotReplyTarget()
    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    t0 = datetime(2026, 11, 26, 12, 0, tzinfo=SHANGHAI_TZ)

    # 1. Instant transfer (eta=0) -> immediate causal WorldEvent + MindCore wakeup + reaction stored
    ix_t = await rt.dispatch_real_world_interaction(
        kind="transfer",
        title="请喝热桂花拿铁",
        amount_cny=52.0,
        sender_note="天气凉了喝点热的",
        eta_minutes=0,
        now=t0,
        deliver_immediately_in_background=False,
    )
    assert ix_t["status"] == "delivered"
    assert ix_t["amount_cny"] == 52.0
    assert "干嘛突然转账啦" in ix_t["character_reaction"]
    assert any("¥52.00" in ev.summary for ev in store.recent_world_events(5))

    # 2. Delayed takeaway (eta=15) -> stays in_transit, fires via process_due_wakes at t0 + 16m!
    ix_d = await rt.dispatch_real_world_interaction(
        kind="instant_delivery",
        title="把子肉盖饭 + 热汤",
        target_place="华东师大宿舍楼下",
        eta_minutes=15,
        now=t0,
    )
    assert ix_d["status"] == "in_transit"
    assert len(store.pending_wakes()) == 1
    fired = await rt.process_due_wakes(now=t0 + timedelta(minutes=16))
    assert fired == 1
    assert any("把子肉盖饭" in ev.summary for ev in store.recent_world_events(5))

    # 3. Gardenia Midnight-Aurora Dashboard & Interaction HTTP endpoints
    app = create_mind_v3_app(runtime=rt, start_scheduler=False)
    with TestClient(app) as client:
        html_resp = client.get("/dashboard")
        assert html_resp.status_code == 200
        assert "沈知栀" in html_resp.text
        assert "转账/红包" in html_resp.text
        assert "自由交互" in html_resp.text

        data_resp = client.get("/mind-v3/dashboard/data")
        assert data_resp.status_code == 200
        dj = data_resp.json()
        assert len(dj["interactions"]) == 2
        assert len(dj["turn_studio"]) >= 2
        assert "usage_7d" in dj

        post_resp = client.post(
            "/mind-v3/interactions",
            json={
                "kind": "custom",
                "title": "上海当代艺术博物馆特展电子票",
                "sender_note": "周末一起去看",
                "eta_minutes": 10,
            },
        )
        assert post_resp.status_code == 200
        new_id = post_resp.json()["interaction"]["interaction_id"]

        deliver_resp = client.post(f"/mind-v3/interactions/{new_id}/deliver")
        assert deliver_resp.status_code == 200
        assert deliver_resp.json()["interaction"]["status"] == "delivered"

    store.close()


@pytest.mark.asyncio
async def test_monotonic_sticker_timestamps_duplicate_bubble_guard_and_no_aftermath_chain(tmp_path: Path) -> None:
    """Verify live chat regressions:
    1. Sticker timestamp is strictly AFTER preceding text bubbles (never jumps backwards!).
    2. Identical bubble within 90s is suppressed unless recalled first.
    3. `self_aftermath` NEVER chains another `self_aftermath`.
    4. Recent sticker triggers factual self-awareness mirror in MindCore.
    """
    from companion_daemon.mind_v3.memory_river import MemoryRiver
    from companion_daemon.mind_v3.mind_core import MindCore

    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    media = MediaPlugin(cfg, store)
    stub_target = StubOneBotReplyTarget()
    qq = QQChannelPlugin(
        cfg,
        store,
        media,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    t0 = datetime(2026, 11, 26, 20, 20, 0, tzinfo=SHANGHAI_TZ)

    # 1. Text bubbles + trailing sticker -> timestamps strictly monotonically increasing!
    await qq.deliver_action(
        MindAction(messages=["谁恨你了", "少自作多情"], sticker="猫猫问号"),
        now=t0,
    )
    stored = store.recent_messages(10)
    assert len(stored) == 3
    assert stored[0].modality == "text"
    assert stored[1].modality == "text"
    assert stored[2].modality == "sticker"
    assert stored[0].at < stored[1].at < stored[2].at

    # 2. 46s later, exact duplicate bubbles (without recalling) MUST be suppressed!
    delivered_dup = await qq.deliver_action(
        MindAction(messages=["谁恨你了。", "少自作多情"]),
        now=t0 + timedelta(seconds=46),
    )
    assert not any(d.startswith("message:") for d in delivered_dup)
    assert len(store.recent_messages(10)) == 3

    # 3. MindCore factual self-awareness cue notices recent sticker
    river = MemoryRiver(cfg, store)
    mind = MindCore(cfg, store, river, StubLLMClient())  # type: ignore[arg-type]
    cue = mind._measure_self_repetition_cue()
    assert cue is not None and "发过表情包" in cue

    # 4. Bookkeeper flushing a `self_aftermath` turn MUST NOT schedule another chained aftermath!
    class _BkMind(StubMindCore):
        output_mode = "plain_tags"

        async def bookkeep_turns(self, turns: list[dict[str, Any]]) -> dict[str, Any]:
            return {"notebook_update": {}, "aftermath_seconds": 45, "now_cst": t0 + timedelta(seconds=50)}

    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=river,
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        media=media,
        qq=qq,
        mind=_BkMind(actions=[]),
        pacing_enabled=False,
    )
    rt._pending_bookkeep_turns.append(
        {
            "at": t0 + timedelta(seconds=46),
            "wakeup_kind": "self_aftermath",
            "user_text": "少自作多情",
            "inner_thought": "算了",
            "self_messages": ["哦"],
            "voice_text": "",
            "had_life_intention": False,
            "had_aftermath": False,
            "delivered_msg_id": store.latest_message_id(),
        }
    )
    await rt.flush_bookkeeper_now()
    assert store.pending_wakes() == []
    store.close()


@pytest.mark.asyncio
async def test_outreach_governor_pressure_decay_2stage_afterglow_hot_lull_and_rapid_burst(
    tmp_path: Path,
) -> None:
    """Verify Ring 3 OutreachGovernor, 2-stage Attention Afterglow, rare hot-chat lull,
    zero-censoring factual tool mirror, and dynamic rapid/hesitant bubble pacing."""
    from companion_daemon.mind_v3.channel_qq import _compute_bubble_cadence_delays
    from companion_daemon.mind_v3.outreach_governor import (
        TIER_AMBIENT_RIPPLE,
        TIER_DIRECT,
        TIER_HIGH_SALIENCE,
        OutreachGovernor,
    )

    # 1. Dynamic bubble cadence purely from authored bubbles (rapid burst vs hesitant vs conversational)
    p_rapid, d_rapid = _compute_bubble_cadence_delays(
        ["等一下", "你刚说什么", "怎么突然不说话了", "人呢？"],
        plan_id="rapid-test",
    )
    assert p_rapid == "rapid"
    assert d_rapid[0] == 0.0 and all(0.35 <= d <= 0.85 for d in d_rapid[1:])

    p_esc, d_esc = _compute_bubble_cadence_delays(
        ["你认真的？！", "怎么又不提前说！", "气死我了！"],
        plan_id="esc-test",
    )
    assert p_esc == "escalating"
    assert all(0.40 <= d <= 1.05 for d in d_esc[1:])

    p_hes, d_hes = _compute_bubble_cadence_delays(
        ["其实……", "算了没什么"],
        plan_id="hes-test",
    )
    assert p_hes == "hesitant"
    assert d_hes[1] >= 1.5

    # 2. Continuous exponential-decay social pressure P + tier arbitration (never blocks Tier 0!)
    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    gov = OutreachGovernor(store, half_life_hours=3.0)
    t0 = datetime(2026, 11, 26, 20, 0, tzinfo=SHANGHAI_TZ)

    # Silent private thought barely nudges pressure (+0.15)
    gov.record_wakeup_outcome(wakeup_kind="afterglow_w1", now=t0, spoke_qq=False, anchor_msg_id=1)
    assert gov.snapshot(t0)["social_pressure"] == pytest.approx(0.15, abs=0.01)

    # Ambient proactive message raises pressure (+1.0 -> 1.15) -> blocks another ambient ripple 20m later
    gov.record_wakeup_outcome(wakeup_kind="world_event", now=t0, spoke_qq=True, tier=TIER_AMBIENT_RIPPLE)
    dec_amb = gov.evaluate_wakeup(wakeup_kind="world_event", now=t0 + timedelta(minutes=20))
    assert dec_amb.allowed is False
    # Tier 0 (real-world milk tea / transfer) is ALWAYS allowed!
    dec_dir = gov.evaluate_wakeup(
        wakeup_kind="world_interaction",
        now=t0 + timedelta(minutes=20),
        is_real_world_interaction=True,
    )
    assert dec_dir.allowed is True and dec_dir.tier == TIER_DIRECT
    # Tier 2 (BGE 20y echo) still passes when pressure < 1.80!
    dec_hi = gov.evaluate_wakeup(
        wakeup_kind="spontaneous_resonance",
        now=t0 + timedelta(minutes=20),
        is_bge_20y_echo=True,
    )
    assert dec_hi.allowed is True and dec_hi.tier == TIER_HIGH_SALIENCE

    # After 6 hours (2 half-lives), pressure naturally decays to ~1/4 -> ambient ripple allowed again!
    dec_later = gov.evaluate_wakeup(wakeup_kind="world_event", now=t0 + timedelta(hours=6))
    assert dec_later.allowed is True and dec_later.social_pressure < 0.35

    # Inbound user reply releases 75% of pressure immediately
    gov.record_wakeup_outcome(wakeup_kind="world_event", now=t0 + timedelta(hours=6), spoke_qq=True, tier=TIER_AMBIENT_RIPPLE)
    p_before = gov.snapshot(t0 + timedelta(hours=6))["social_pressure"]
    gov.on_inbound_message(t0 + timedelta(hours=6, minutes=1))
    assert gov.snapshot(t0 + timedelta(hours=6, minutes=1))["social_pressure"] < p_before * 0.3

    # 3. Pure observational tool mirror (ZERO censoring!) surfaces when repeated or photo recently sent
    gov.record_delivered_tools(["poke"], now=t0)
    assert gov.factual_tool_mirror(now=t0 + timedelta(minutes=1)) == []
    gov.record_delivered_tools(["poke"], now=t0 + timedelta(minutes=2))
    assert any("拍一拍" in n for n in gov.factual_tool_mirror(now=t0 + timedelta(minutes=3)))
    gov.record_delivered_tools(["photo:123"], now=t0 + timedelta(minutes=5))
    photo_notes = gov.factual_tool_mirror(now=t0 + timedelta(minutes=10))
    assert any("照片" in n for n in photo_notes)
    # 2 hours later, single older photo no longer clutters mirror
    assert not any("照片" in n for n in gov.factual_tool_mirror(now=t0 + timedelta(hours=2)))

    # 4. End-to-end 2-stage afterglow (Wave 1 silent reflection -> Wave 2 deeper follow-up) & rare hot_lull
    store2 = MindV3Store(":memory:")
    stub_target = StubOneBotReplyTarget()
    # Milk tea delivered -> Wave 1 silent reflection -> Wave 2 asks "你怎么了"
    stub_mind = StubMindCore(
        actions=[
            MindAction(inner_thought="收到热桂花乌龙嘴上还刺他一句", messages=["谁要你点奶茶了"]),
            MindAction(inner_thought="喝了一口奶茶突然想：我刚才是不是太过分了，先忍住没发", messages=[]),
            MindAction(inner_thought="还是放不下，问问他到底怎么了", messages=["诶", "你刚刚到底怎么了啊"]),
            MindAction(inner_thought="刚刚热聊着怎么突然没声了", messages=["人呢？忙去了？"]),
        ]
    )
    rt = MindV3Runtime(
        cfg,
        store=store2,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        mind=stub_mind,
        reply_target_factory=lambda: stub_target,
        pacing_enabled=False,
    )
    t_milk = datetime(2026, 11, 26, 21, 0, tzinfo=SHANGHAI_TZ)
    # Tier 0 real-world milk tea interaction wakes her immediately with wakeup_kind="world_interaction"
    await rt.dispatch_real_world_interaction(
        kind="instant_delivery",
        title="热桂花乌龙",
        eta_minutes=0,
        now=t_milk,
        deliver_immediately_in_background=False,
    )
    assert stub_mind.calls[0]["wakeup_kind"] == "world_interaction"
    anchor_id = store2.latest_message_id()

    # Schedule Wave 1 afterglow (15m) -> she reflects silently (messages=[]) -> allows Wave 2 (75m)!
    store2.schedule_wake(
        ScheduledWake(
            wake_id="ag-w1",
            kind="afterglow_w1",
            due_at=t_milk + timedelta(minutes=15),
            note="他点了热桂花乌龙自己反倒不说话了",
            created_after_msg_id=anchor_id,
        )
    )
    assert await rt.process_due_wakes(now=t_milk + timedelta(minutes=16)) == 1
    assert stub_mind.calls[1]["wakeup_kind"] == "afterglow_w1"

    # Wave 1 was silent -> Wave 2 is admitted and fires 75m later!
    store2.schedule_wake(
        ScheduledWake(
            wake_id="ag-w2",
            kind="afterglow_w2",
            due_at=t_milk + timedelta(minutes=75),
            note="喝完奶茶越想越觉得刚才说话太冲了，想知道他怎么了",
            created_after_msg_id=anchor_id,
        )
    )
    assert await rt.process_due_wakes(now=t_milk + timedelta(minutes=76)) == 1
    assert stub_mind.calls[2]["wakeup_kind"] == "afterglow_w2"
    # Second Wave 2 on the same anchor MUST be blocked cleanly
    assert rt.governor.evaluate_wakeup(
        wakeup_kind="afterglow_w2", now=t_milk + timedelta(minutes=90), anchor_msg_id=anchor_id
    ).allowed is False

    # 5. Rare unintentional hot-chat lull fallback (fires once after 15m silent hot chat, blocked for 4h after!)
    t_hot = t_milk + timedelta(hours=5)
    rt.governor.on_inbound_message(t_hot)
    for off_s, spk, txt in (
        (0, "user", "你在干嘛呢"),
        (15, "self", "刚洗完澡擦头发"),
        (35, "user", "对了跟你说个事"),
        (50, "self", "啥事呀你说"),
    ):
        store2.add_message(ChatMessage(id=None, speaker=spk, text=txt, at=t_hot + timedelta(seconds=off_s)))
    # 16 minutes silent -> hot_lull fires ONCE!
    trig = await rt.run_organic_triggers(now=t_hot + timedelta(minutes=17))
    assert trig == "hot_lull"
    assert stub_mind.calls[3]["wakeup_kind"] == "hot_lull"

    # Dashboard & health snapshots both expose full outreach_governor telemetry
    snap = rt.health_snapshot()
    assert "outreach_governor" in snap
    assert snap["outreach_governor"]["by_path"]["hot_lull"]["fired"] == 1
    assert snap["outreach_governor"]["by_path"]["afterglow_w2"]["spoke"] == 1

    store.close()
    store2.close()


@pytest.mark.asyncio
async def test_continuation_wait_realworld_arrival_tag_and_deepseek_plain_tags_temp(
    tmp_path: Path,
) -> None:
    """Verify continuation connectors wait 6.5s, real-world interactions tag 【刚刚收到】
    with prominent wakeup notice, and DeepSeek plain_tags uses temperature=1.3."""
    from companion_daemon.mind_v3.interactions import build_interaction_world_event, create_interaction
    from companion_daemon.mind_v3.memory_river import MemoryRiver
    from companion_daemon.mind_v3.mind_core import MindCore
    from companion_daemon.mind_v3.world_engine import WorldEngine

    cfg = _make_config(tmp_path)
    store = MindV3Store(":memory:")
    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=StubMemoryRiver(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=StubWorldEngine(),
        mind=StubMindCore(actions=[]),
        pacing_enabled=False,
    )
    now = datetime(2026, 11, 26, 22, 10, tzinfo=SHANGHAI_TZ)
    for word in ("然后", "而且", "不过", "还有", "但是", "结果"):
        delay = rt._compute_coalesce_delay([ChatMessage(id=None, speaker="user", text=word, at=now)])
        assert delay == pytest.approx(6.5, abs=0.01), f"{word} should trigger 6.5s wait_more"

    # Real-world interaction renders 【刚刚收到】 (NEVER misleading 【已聊过】!)
    we = WorldEngine(cfg, store, llm=None, feeds=None)
    ix = create_interaction(store, kind="instant_delivery", title="桂花乌龙茶", detail="热饮", eta_minutes=0, now=now)
    ev = build_interaction_world_event(ix, counterpart_name="对方", now=now)
    we.add_event(ev)
    rendered = we.render_present_world(now)
    assert "【刚刚收到】" in rendered
    assert "【已聊过】 手机收到配送到达通知" not in rendered

    # DeepSeek plain_tags routes foreground at temperature=1.3 & surfaces notification text at top of wakeup
    class _RecTextLLM:
        def __init__(self, provider: str) -> None:
            self.provider = provider
            self.model = "deepseek-chat" if provider == "deepseek" else "google/gemini-3.5-flash-lite"
            self.temps: list[float] = []
            self.prompts: list[str] = []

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
            self.temps.append(temperature)
            self.prompts.append(user_prompt)
            tel = CallTelemetry(
                recorded_at=now,
                provider=self.provider,
                model=self.model,
                purpose=purpose,
                latency_ms=100,
                prompt_tokens=100,
                cache_hit_tokens=80,
                completion_tokens=20,
                cost_cny=0.001,
            )
            return "<想>哇居然点了桂花乌龙</想>\n<说>\n诶楼下外卖柜弹通知了\n</说>", "", tel

    from dataclasses import replace

    cfg_plain = replace(cfg, mind_output_mode="plain_tags")
    river = MemoryRiver(cfg_plain, store)
    ds_llm = _RecTextLLM("deepseek")
    mind_ds = MindCore(cfg_plain, store, river, ds_llm)  # type: ignore[arg-type]
    await mind_ds.think(
        now=now,
        wakeup_kind="world_interaction",
        world_block=rendered,
        qq_feed_block="",
        query_hint=ev.summary,
    )
    assert ds_llm.temps == [1.3]
    assert f"刚刚手机弹出一条通知：{ev.summary}" in ds_llm.prompts[0]

    or_llm = _RecTextLLM("openrouter")
    mind_or = MindCore(cfg_plain, store, river, or_llm)  # type: ignore[arg-type]
    await mind_or.think(
        now=now,
        wakeup_kind="inbound_qq",
        world_block=rendered,
        qq_feed_block="",
        query_hint="在吗",
    )
    assert or_llm.temps == [0.85]
    store.close()


@pytest.mark.asyncio
async def test_cold_start_privacy_unanswered_bge_block_and_living_lexicon_rotation(
    tmp_path: Path,
) -> None:
    """Verify:
    1. Brand-new DB (0 user messages) keeps causal world_events private instead of cold-ranting on QQ.
    2. Once she sent an unanswered proactive message, BOTH Tier 3 world_event and Tier 2 BGE echo defer.
    3. Living lexicon strictly rejects source='self', accepts feed/user, and rotates volatile voice soil
       with 100% immutable static_prefix.
    """
    from dataclasses import replace

    from companion_daemon.mind_v3.living_lexicon import (
        load_living_lexicon,
        record_living_lexicon_entry,
        sample_volatile_voice_soil,
    )
    from companion_daemon.mind_v3.memory_river import MemoryRiver
    from companion_daemon.mind_v3.mind_core import MindCore
    from companion_daemon.mind_v3.outreach_governor import TIER_AMBIENT_RIPPLE, OutreachGovernor

    cfg = replace(_make_config(tmp_path), mind_output_mode="plain_tags")
    store = MindV3Store(":memory:")
    now = datetime(2026, 11, 27, 7, 15, tzinfo=SHANGHAI_TZ)

    # 1. Cold-start (0 user messages): BOTH causal world_event AND BGE 20y spark stay private!
    stub_mind = StubMindCore(actions=[MindAction(inner_thought="不应被冷启动唤醒", messages=["不该发"])])

    class _AlwaysBgeMemory(StubMemoryRiver):
        async def match_bge_prehistory_resonance(self, query: str, *, threshold: float = 0.65) -> dict[str, Any] | None:
            return {"dedupe_key": "res:bge20y:cold", "spark": "触发20年前史共鸣"}

    class _CausalWorld(StubWorldEngine):
        async def tick(self, *, now: datetime) -> WorldEvent | None:
            ev = WorldEvent(
                event_id="we:cold-1",
                occurred_at=now,
                causal_weight="causal",
                summary="嘉兴老街父母书店被公众号写进小城书店地图。",
                unknown_boundary="还不清楚家里书店周末人多不多。",
            )
            store.add_world_event(ev)
            return ev

    rt = MindV3Runtime(
        cfg,
        store=store,
        memory=_AlwaysBgeMemory(),
        llm=StubLLMClient(),
        feeds=SimpleNamespace(),
        world=_CausalWorld(),
        mind=stub_mind,
        pacing_enabled=False,
    )
    ev = await rt.run_world_tick(now=now)
    assert ev is not None
    assert len(stub_mind.calls) == 0  # Stays in her own life even with BGE spark until user breaks the ice!

    # 2. After an unanswered proactive outreach, Tier 2 BGE echo AND Tier 3 ambient both defer!
    store.add_message(ChatMessage(id=None, speaker="user", text="早安呀", at=now - timedelta(hours=12)))
    store.add_message(ChatMessage(id=None, speaker="self", text="早呀，今早降温了", at=now))
    gov = OutreachGovernor(store)
    gov.record_wakeup_outcome(wakeup_kind="world_event", now=now, spoke_qq=True, tier=TIER_AMBIENT_RIPPLE)

    dec_bge = gov.evaluate_wakeup(
        wakeup_kind="spontaneous_resonance",
        now=now + timedelta(minutes=45),
        is_bge_20y_echo=True,
        has_dominant_tide=False,
    )
    assert dec_bge.allowed is False and "unanswered_wait" in dec_bge.reason

    dec_amb_late = gov.evaluate_wakeup(
        wakeup_kind="world_event",
        now=now + timedelta(hours=5),
    )
    assert dec_amb_late.allowed is False and "unanswered_proactive_wait" in dec_amb_late.reason

    # Counterpart replies -> pressure clears and normal outreach resumes cleanly
    store.add_message(ChatMessage(id=None, speaker="user", text="哈哈确实冷", at=now + timedelta(hours=5, minutes=1)))
    gov.on_inbound_message(now + timedelta(hours=5, minutes=1))
    dec_after_reply = gov.evaluate_wakeup(
        wakeup_kind="world_event",
        now=now + timedelta(hours=6, minutes=10),
    )
    assert dec_after_reply.allowed is True

    # 3. Living lexicon strictly blocks source='self' & rotates volatile soil with immutable static_prefix
    assert record_living_lexicon_entry(store, term="好家伙", vibe="自放大词", source="self", now=now) is False
    assert record_living_lexicon_entry(store, term="已老实", vibe="服软自嘲", source="feed", now=now) is True
    assert record_living_lexicon_entry(store, term="彻底解放", vibe="考完轻松", source="user", now=now) is True
    lex = load_living_lexicon(store, now=now)
    assert [x["term"] for x in lex] == ["已老实", "彻底解放"]

    soil_1 = sample_volatile_voice_soil(store, now_cst=now, wakeup_kind="inbound_qq", current_mood="挺轻松")
    soil_2 = sample_volatile_voice_soil(store, now_cst=now, wakeup_kind="inbound_qq", current_mood="挺轻松")
    assert "已老实" in soil_1 or "彻底解放" in soil_1
    assert soil_1 != soil_2  # Rotates across consecutive turns!

    river = MemoryRiver(cfg, store)
    mind = MindCore(cfg, store, river, StubLLMClient())  # type: ignore[arg-type]
    prefix_before = mind.static_prefix
    p1 = await mind._build_sensory_prompt(
        now_cst=now,
        wakeup_kind="inbound_qq",
        world_block="天气阴",
        qq_feed_block="[07:15] 对方: 哈喽",
        query_hint="哈喽",
    )
    p2 = await mind._build_sensory_prompt(
        now_cst=now + timedelta(minutes=1),
        wakeup_kind="inbound_qq",
        world_block="天气阴",
        qq_feed_block="[07:16] 对方: 吃早饭没",
        query_hint="吃早饭没",
    )
    assert mind.static_prefix == prefix_before  # 100% KV-cache immutable!
    assert "顺耳的活词" in p1
    assert p1 != p2
    empty_store = MindV3Store(":memory:")
    assert sample_volatile_voice_soil(empty_store, now_cst=now, wakeup_kind="inbound_qq") == ""
    empty_store.close()

    # 4. render_notebook filters out concrete anchors already verbatim in the recent QQ window (anti-echo)
    from companion_daemon.mind_v3.mind_core import render_notebook
    from companion_daemon.mind_v3.models import LivingNotebook

    nb_echo = LivingNotebook(
        concrete_anchors=[
            "[11-27 16:02] 抱着大箱子回宿舍差点撞上路边电线杆",
            "[11-27 10:00] 下周三下午文学社有小型读书会",
            "[11-27 17:00] 抱着大箱子回宿舍差点撞上路边电线杆，其实心里一直慌着箱底压着那张教务处签发的退学警告单和家里催债短信",
        ]
    )
    rendered_nb = render_notebook(
        nb_echo,
        recent_qq_texts=["刚才抱着大箱子回宿舍差点撞上路边电线杆"],
    )
    assert "文学社有小型读书会" in rendered_nb
    # Verbatim covered anchor collapses, while distinct longer secret sharing only cover phrase stays intact!
    assert "[11-27 16:02] 抱着大箱子回宿舍差点撞上路边电线杆" not in rendered_nb
    assert "退学警告单" in rendered_nb
    store.close()






