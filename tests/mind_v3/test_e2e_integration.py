"""Mind v3 — End-to-End Wiring, napcat_cli Engine Router, & Critic Plumbing Tests."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from companion_daemon.mind_v3.app import create_mind_v3_app
from companion_daemon.mind_v3.config import MindV3Config, REPO_ROOT
from companion_daemon.mind_v3.critic_audit import audit_plumbing_health, build_raw_life_slice
from companion_daemon.mind_v3.models import SHANGHAI_TZ, CallTelemetry, ChatMessage, WorldEvent, now_shanghai
from companion_daemon.mind_v3.runtime import MindV3Runtime
from companion_daemon.mind_v3.store import MindV3Store


class _FakeLLM:
    provider = "deepseek"
    model = "deepseek-chat"

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float = 0.9,
        image_data_urls: list[str] | None = None,
        max_tokens: int = 1200,
    ) -> tuple[dict[str, Any], CallTelemetry]:
        self.calls.append(
            {
                "purpose": purpose,
                "user_prompt": user_prompt,
                "image_count": len(image_data_urls or []),
            }
        )
        payload = self._responses.pop(0) if self._responses else {"inner_thought": "", "messages": []}
        tel = CallTelemetry(
            recorded_at=now_shanghai(),
            provider=self.provider,
            model=self.model,
            purpose=purpose,
            latency_ms=420,
            prompt_tokens=6000,
            cache_hit_tokens=5200,
            completion_tokens=160,
            cost_cny=0.005,
        )
        return payload, tel

    async def aclose(self) -> None:
        return None


class _FakeReplyTarget:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(content)
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"m_{len(self.sent)}"}}

    async def send_poke(self, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def set_msg_emoji_like(self, message_id: str, emoji_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def delete_msg(self, message_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def send_image(self, image: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"img_{len(self.sent)}"}}

    async def send_face(self, face_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"face_{len(self.sent)}"}}

    async def send_voice(self, audio_bytes: bytes) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"voice_{len(self.sent)}"}}


def _make_config(tmp_path: Path) -> MindV3Config:
    return MindV3Config(
        primary_provider="deepseek",
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="test-key",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=tmp_path / "mind_v3.sqlite",
        prehistory_db_path=REPO_ROOT / "data" / "companion.epoch2.sqlite",
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=tmp_path / "stickers",
        bge_base_url="http://127.0.0.1:1/v1",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token="secret-token",
        target_user_id="123456",
        counterpart_name="丁奥轩",
        ingress_coalesce_seconds=0.05,
    )


@pytest.mark.asyncio
async def test_e2e_runtime_full_ring_wiring_and_critic_audit(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    fake_llm = _FakeLLM(
        [
            {
                "inner_thought": "他刚提到明天下午三点答辩，记在心里别忘了。",
                "messages": ["好嘞记住了", "明天下午三点开题答辩加油呀"],
                "notebook_update": {
                    "current_mood": "刚从图书馆回来有点困，但替他打气挺精神",
                    "new_concrete_anchor": "丁奥轩明天下午三点有大四开题答辩",
                    "world_lead_from_user": "静安寺附近新开的一家旧书咖啡馆",
                    "external_unknown_check": "回头问问周祺论文进度怎么样了",
                },
            }
        ]
    )
    reply_target = _FakeReplyTarget()
    rt = MindV3Runtime(
        config=cfg,
        llm=fake_llm,
        reply_target_factory=lambda: reply_target,
        pacing_enabled=False,
    )
    try:
        t0 = datetime(2026, 11, 25, 19, 30, tzinfo=SHANGHAI_TZ)
        rt.world.add_event(
            WorldEvent(
                event_id="ev-1",
                occurred_at=datetime(2026, 11, 25, 17, 10, tzinfo=SHANGHAI_TZ),
                causal_weight="causal",
                summary="周祺在宿舍因为晚归门禁的事脸色不太好，把包往桌上一放没怎么说话。",
                unknown_boundary="具体是不是导师那边催稿还是别的事，周祺没说，此刻并不知情。",
                involved_npcs=["周祺"],
            )
        )
        msg = ChatMessage(
            id=None,
            speaker="user",
            text="我明天下午三点大四开题答辩，静安寺那家旧书咖啡馆改天去",
            at=t0,
            platform_msg_id="u-1",
        )
        action = await rt.handle_inbound_burst([msg], now=t0)
        assert action.messages == ["好嘞记住了", "明天下午三点开题答辩加油呀"]
        assert reply_target.sent == ["好嘞记住了", "明天下午三点开题答辩加油呀"]

        # Verify Ring 1 -> Ring 2 bidirectional leads & unknown check wired properly
        assert any("旧书咖啡馆" in x for x in rt.world.get_user_leads())
        assert any("论文进度" in x for x in rt.world.get_pending_world_checks()) or any(
            "论文进度" in n for npc in rt.store.all_npcs() for n in npc.open_notes
        )

        # Verify Ring 1 exact prospective countdown at next day 14:10 (50 minutes BEFORE 15:00!)
        t1 = datetime(2026, 11, 26, 14, 10, tzinfo=SHANGHAI_TZ)
        cues = rt.memory.prospective_countdown_cues(t1)
        assert any("还没开始" in c and "50 分钟" in c for c in cues), f"missing countdown cue: {cues}"

        # Verify zero-cost critic plumbing audit + 48h slice rendering
        rt.store.record_usage(
            CallTelemetry(
                recorded_at=now_shanghai(),
                provider="deepseek",
                model="deepseek-chat",
                purpose="mind_v3_inbound_qq",
                latency_ms=2100,
                prompt_tokens=7200,
                cache_hit_tokens=6200,
                completion_tokens=180,
                cost_cny=0.006,
            ),
        )
        health = audit_plumbing_health(rt.store, hours=24.0)
        assert health["status"] == "ok"
        assert health["npcs_count"] >= 4
        assert health["projected_monthly_cny_100turns"] <= 35.0

        life_slice = build_raw_life_slice(rt.store, hours=48.0)
        assert "周祺" in life_slice or "答辩" in life_slice
    finally:
        await rt.aclose()


def test_napcat_cli_routes_to_mind_v3_when_env_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIRL_AGENT_MIND_ENGINE", "v3")
    monkeypatch.setenv("MIND_V3_DB_PATH", str(tmp_path / "router_v3.sqlite"))
    monkeypatch.setenv("MIND_V3_PROVIDER", "deepseek")

    from companion_daemon.napcat_cli import create_app

    app = create_app(adapter="napcat")
    assert hasattr(app.state, "mind_v3_runtime")
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["engine"] == "mind_v3"
        assert body["provider"] == "deepseek"
        assert body["writable"] is True
        assert body["scheduler"]["running"] is True

        snap = client.get("/mind-v3/snapshot")
        assert snap.status_code == 200
        assert "notebook" in snap.json()


def test_create_mind_v3_app_rejects_bad_token(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    app = create_mind_v3_app(config=cfg, start_scheduler=False)
    with TestClient(app) as client:
        r = client.post("/onebot/event", json={"post_type": "meta_event"})
        assert r.status_code == 401
        ok = client.post(
            "/onebot/event",
            headers={"Authorization": "Bearer secret-token"},
            json={"post_type": "meta_event"},
        )
        assert ok.status_code == 200
        assert ok.json() == {"status": "ok"}


def test_store_update_message_text(tmp_path: Path) -> None:
    store = MindV3Store(tmp_path / "voice.sqlite")
    try:
        mid = store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="[发来一段语音]",
                at=datetime(2026, 11, 25, 20, 0, tzinfo=SHANGHAI_TZ),
                modality="voice",
                platform_msg_id="v-1",
            )
        )
        assert store.update_message_text(mid, "我刚下晚自习") is True
        msgs = store.recent_messages(5)
        assert msgs[-1].text == "我刚下晚自习"
    finally:
        store.close()


def test_playtest_regressions_json_sticker_thought_dedupe_and_world_progression(
    tmp_path: Path,
) -> None:
    from companion_daemon.mind_v3.llm_client import UnifiedLLMClient
    from companion_daemon.mind_v3.media_plugin import MediaPlugin
    from companion_daemon.mind_v3.mind_core import _is_near_duplicate_thought, _LEADING_STAMP_RE
    from companion_daemon.mind_v3.world_engine import WorldEngine

    # 1. Trailing-comma + newline JSON parsing resilience
    parsed = UnifiedLLMClient._parse_json('{"messages": ["没事\n早点睡",], "inner_thought": "ok",}')
    assert "parse_error" not in parsed
    assert len(parsed["messages"]) == 1

    # 2. Fuzzy Chinese sticker resolution ("瘫会儿" / "摊会儿猫" / "委屈猫")
    from dataclasses import replace

    cfg = _make_config(tmp_path)
    cfg_real_vault = replace(cfg, sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault")
    store = MindV3Store(tmp_path / "reg.sqlite")
    try:
        mp = MediaPlugin(cfg_real_vault, store)
        for q in ("瘫会儿", "摊会儿猫", "委屈猫"):
            assert mp.resolve_sticker_entry(q) is not None, f"failed resolving {q}"

        # 3. Near-duplicate lingering thought detection & double-stamp stripping
        assert _is_near_duplicate_thought(
            "绝版旧书到底哪本我自己还没想清 得翻翻笔记",
            "绝版旧书到底是哪本 得翻翻自己笔记想起来才能告诉他",
        )
        assert _LEADING_STAMP_RE.sub("", "[11-26 19:35] 周日下午去太古里") == "周日下午去太古里"

        # 4. WorldEngine elapsed-time progression prompt cue
        we = WorldEngine(cfg, store)
        prompt = we._build_world_step_user_prompt(
            datetime(2026, 11, 26, 14, 30, tzinfo=SHANGHAI_TZ),
            just_woke_up=False,
            slept_hours=None,
            elapsed_hours=5.8,
            prev_location="华东师大宿舍",
            prev_activity="把课本往包里塞",
        )
        assert "距离上次世界步进已过去约 5.8 小时" in prompt
        assert "切忌" in prompt or "切勿" in prompt
    finally:
        store.close()
