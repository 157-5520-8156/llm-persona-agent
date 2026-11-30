"""Mind v3 — End-to-End Wiring, napcat_cli Engine Router, & Critic Plumbing Tests."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from companion_daemon.mind_v3.app import create_mind_v3_app
from companion_daemon.mind_v3.config import MindV3Config, REPO_ROOT
from companion_daemon.mind_v3.critic_audit import audit_plumbing_health, build_raw_life_slice
from companion_daemon.mind_v3.models import (
    SHANGHAI_TZ,
    CallTelemetry,
    ChatMessage,
    EmbodiedTransitionProposal,
    MindAction,
    WorldEvent,
    now_shanghai,
)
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
        self.recalled: list[str] = []

    async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(content)
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"m_{len(self.sent)}"}}

    async def send_poke(self, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def set_msg_emoji_like(self, message_id: str, emoji_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def delete_msg(self, message_id: str) -> dict[str, Any]:
        self.recalled.append(message_id)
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
        counterpart_name="对方",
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
                    "new_concrete_anchor": "对方明天下午三点有大四开题答辩",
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

        # Verify Ring 1 humanized directional prospective cue at next day 14:10 (BEFORE 15:00 — zero atomic minutes!)
        t1 = datetime(2026, 11, 26, 14, 10, tzinfo=SHANGHAI_TZ)
        cues = rt.memory.prospective_countdown_cues(t1)
        assert any("还没开始" in c and "50 分钟" not in c for c in cues), f"missing directional cue: {cues}"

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

        life_slice = build_raw_life_slice(rt.store, hours=48.0, now=t1)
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


@pytest.mark.asyncio
async def test_closed_living_loop_agency_world_memory_digest_and_shared_tom(
    tmp_path: Path,
) -> None:
    """Verify all 10 reconnected wires end-to-end without hardcoded lockouts:
    1. MindCore `life_intention` drives embodied state & WorldEngine next step (agency)
    2. Self-chosen sleep via `life_intention` puts her asleep cleanly (no 2AM knockout needed)
    3. `run_world_tick()` persists `causal` WorldEvent into MemoryRiver (known_by={"self"})
    4. `causal` event IMMEDIATELY wakes MindCore with `wakeup_kind="world_event"` to digest
    5. Before sharing, ToM catches undisclosed private event; after sharing on QQ,
       `shared_with_user=True` AND `known_by` gains `"user"` automatically
    6. `correct_fact` dict supersedes old episodic memory
    7. Quoted QQ reply renders original message snippet instead of opaque numeric ID
    """
    cfg = _make_config(tmp_path)
    fake_llm = _FakeLLM(
        [
            # Call 1 (inbound): she decides on her own to go to Yuyuan Road bookstore + corrects old fact
            {
                "inner_thought": "屋里待久了闷，正好去愚园路逛书店顺便买杯热美式",
                "messages": ["好嘞记住了周日下午", "我先换外套出门去愚园路逛书店"],
                "life_intention": "换外套出门去愚园路逛旧书店喝热美式",
                "notebook_update": {
                    "current_mood": "想出门透透气，挺期待逛书店",
                    "correct_fact": {
                        "old_keyword": "周六去太古里",
                        "new_text": "对方太古里逛书店改到周日下午了",
                    },
                },
            },
            # Call 2 (world_engine_step): WorldEngine honors her life_intention and produces a causal event
            {
                "embodied_update": {
                    "location": "愚园路独立书店",
                    "current_activity": "捧着热美式翻看二手诗集",
                    "physical_friction": "",
                    "physical_feel": "吹了点风挺清醒",
                    "co_presence": "店里有三四个安静看书的客人",
                    "asleep": False,
                },
                "event": {
                    "causal_weight": "causal",
                    "summary": "在愚园路书店偶遇苏汀学姐，两人喝咖啡聊起毕业季实习投简历的压力，苏汀提到月底可能要去北京复试。",
                    "unknown_boundary": "苏汀复试最终结果和具体哪天出发尚未确定。",
                    "involved_npcs": ["苏汀"],
                    "irreversible": False,
                },
                "npc_updates": [],
            },
            # Call 3 (immediate world_event digest wakeup): she digests meeting 苏汀 silently (no QQ spam)
            {
                "inner_thought": "偶遇苏汀听她聊北京复试心里有点感慨，先把诗集结账慢慢走回去吧",
                "messages": [],
                "life_intention": "在愚园路慢慢散步回学校",
                "notebook_update": {
                    "current_mood": "偶遇苏汀聊起毕业季，心里有点感慨但还算踏实",
                },
            },
            # Call 4 (inbound QQ): she shares the bookstore encounter with user -> auto-closes shared_with_user & known_by!
            {
                "inner_thought": "刚聊起下午去哪了，顺口跟他说一下在愚园路书店偶遇苏汀的事",
                "messages": ["刚在愚园路书店偶遇苏汀学姐啦", "听她说月底可能要去北京复试，聊完还有点感慨"],
                "life_intention": "有点困了准备洗漱睡觉",
                "notebook_update": {},
            },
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
        t0 = datetime(2026, 11, 26, 14, 0, tzinfo=SHANGHAI_TZ)
        # Seed old memory to test `correct_fact` dict supersession
        await rt.memory.add_episodic(
            kind="episodic_chat",
            text="对方打算周六去太古里逛书店",
            occurred_at=datetime(2026, 11, 25, 19, 0, tzinfo=SHANGHAI_TZ),
            known_by={"self", "user"},
            embed=False,
        )

        # Turn 1: user message with quote reference
        m0 = ChatMessage(
            id=None,
            speaker="self",
            text="太古里那边书店改哪天去了呀",
            at=datetime(2026, 11, 26, 13, 55, tzinfo=SHANGHAI_TZ),
            platform_msg_id="s-orig-1",
        )
        rt.store.add_message(m0)
        m1 = ChatMessage(
            id=None,
            speaker="user",
            text="周日下午去，你下午准备干嘛",
            at=t0,
            platform_msg_id="u-10",
            reply_to_msg_id="s-orig-1",
        )
        a1 = await rt.handle_inbound_burst([m1], now=t0)
        assert a1.life_intention == "换外套出门去愚园路逛旧书店喝热美式"
        # Reply quote resolved to real snippet instead of opaque #s-orig-1!
        assert "回复「太古里那边书店改哪天去了呀」" in fake_llm.calls[0]["user_prompt"]
        # Agency applied immediately to embodied state & pending_life_intention!
        assert "愚园路" in rt.world.load_embodied().current_activity
        assert "愚园路" in rt.world.get_pending_intention()
        # `correct_fact` dict superseded old Saturday fact!
        active_texts = [m.text for m in rt.store.all_active_memories()]
        assert not any("周六去太古里" in t for t in active_texts)
        assert any("周日下午" in t for t in active_texts)

        # Step 2: run_world_tick() passes pending_life_intention to WorldEngine, persists causal event to MemoryRiver,
        # and digests it inner-first via `solitary_reflect` (zero raw broadcaster QQ wakeup)!
        t1 = datetime(2026, 11, 26, 15, 30, tzinfo=SHANGHAI_TZ)
        ev = await rt.run_world_tick(now=t1)
        assert ev is not None and ev.causal_weight == "causal"
        assert "角色自主决定的当前行动意图" in fake_llm.calls[1]["user_prompt"]
        assert "换外套出门去愚园路逛旧书店喝热美式" in fake_llm.calls[1]["user_prompt"]
        assert fake_llm.calls[2]["purpose"] == "mind_v3_solitary_reflection"
        assert "苏汀" in rt.mind.notebook.current_mood
        # Before she tells user, MemoryRiver has episodic_world with known_by={"self"} -> ToM detects leak!
        assert rt.memory.detect_prior_knowledge_mismatch("听说你在愚园路书店偶遇苏汀学姐聊北京复试了？") is not None
        # World event not yet shared
        assert rt.store.recent_world_events(limit=5)[-1].shared_with_user is False

        # Step 3: Turn 2 — she mentions it on QQ AND decides on her own to go to sleep!
        t2 = datetime(2026, 11, 26, 23, 10, tzinfo=SHANGHAI_TZ)
        m2 = ChatMessage(
            id=None,
            speaker="user",
            text="晚上回来啦？下午逛书店怎么样",
            at=t2,
            platform_msg_id="u-11",
        )
        await rt.handle_inbound_burst([m2], now=t2)
        # Cognitive boundary closed automatically!
        assert rt.store.recent_world_events(limit=5)[-1].shared_with_user is True
        assert rt.memory.detect_prior_knowledge_mismatch("听说你在愚园路书店偶遇苏汀学姐聊北京复试了？") is None
        # Structured sleep transition normalizes public venue back to residence and sets asleep=True!
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="洗漱睡觉"),
            now=t2,
        )
        emb_bed = rt.world.load_embodied()
        assert emb_bed.asleep is True
        assert emb_bed.location_kind == "residence"
        assert "宿舍" in emb_bed.location
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_open_causal_fate_arc_survives_ambient_eviction_and_resolves(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(tmp_path / "arc.sqlite")
    from companion_daemon.mind_v3.world_engine import WorldEngine

    t0 = datetime(2026, 11, 25, 15, 0, tzinfo=SHANGHAI_TZ)
    store.add_world_event(
        WorldEvent(
            event_id="ev-bookstore-arc",
            occurred_at=t0,
            causal_weight="causal",
            summary="妈妈沈岚来电说老街书店房租要涨一倍，吴伯伯也摔伤住院了。",
            unknown_boundary="书店最终能不能保住、吴伯伯伤势如何尚未明确。",
            involved_npcs=("沈岚",),
            irreversible=True,
        )
    )
    # Flood 12 ambient events that completely evict ev-bookstore-arc from recent_world_events(limit=8)
    for i in range(1, 13):
        store.add_world_event(
            WorldEvent(
                event_id=f"ev-amb-{i}",
                occurred_at=t0 + timedelta(hours=i),
                causal_weight="ambient",
                summary=f"校园日常环境声响第{i}条。",
            )
        )

    fake_llm = _FakeLLM(
        [
            {
                "embodied_update": {
                    "location": "华东师大宿舍",
                    "current_activity": "拿着手机听妈妈发来的语音，长出一口气",
                    "asleep": False,
                },
                "event": {
                    "causal_weight": "causal",
                    "summary": "妈妈沈岚发来语音说吴伯伯检查只是轻微骨裂已回家静养，房东那边也松口只涨三成、书店暂时保住了。",
                    "unknown_boundary": "",
                    "involved_npcs": ["沈岚"],
                    "irreversible": False,
                },
                "resolved_event_ids": ["ev-bookstore-arc"],
            }
        ]
    )
    we = WorldEngine(cfg, store, llm=fake_llm)
    now_later = t0 + timedelta(hours=36)
    # 1. Even after 12 ambient events, the open fate arc MUST still appear in BOTH Mind view and WorldEngine step prompt!
    rendered = we.render_present_world(now_later)
    assert "老街书店房租要涨一倍" in rendered
    assert "前几天尚未尘埃落定的事" in rendered
    step_prompt = we._build_world_step_user_prompt(now_later, just_woke_up=False, slept_hours=None)
    assert "ev-bookstore-arc" in step_prompt

    # 2. When WorldEngine resolves the arc via resolved_event_ids, old boundary clears cleanly!
    ev = await we.tick(now=now_later)
    assert ev is not None
    assert "轻微骨裂" in ev.summary
    assert store.open_causal_events() == []
    store.close()


@pytest.mark.asyncio
async def test_photo_generator_enforces_handheld_physics_alternates_refs_and_skips_rear_pov(
    tmp_path: Path,
) -> None:
    from companion_daemon.image_generation import GeneratedImage
    from companion_daemon.mind_v3.media_plugin import MediaPlugin

    calls: list[dict[str, Any]] = []

    class _RecordingGen:
        async def generate(
            self,
            prompt: str,
            *,
            output_path: Path,
            size: str = "1024x1536",
            quality: str = "medium",
            reference_images: Any = (),
        ) -> GeneratedImage:
            refs = tuple(reference_images)
            calls.append(
                {
                    "prompt": prompt,
                    "size": size,
                    "ref_names": [p.name for p in refs],
                }
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            return GeneratedImage(path=output_path, prompt=prompt, content_type="image/png")

    cfg = _make_config(tmp_path)
    store = MindV3Store(tmp_path / "photos.sqlite")
    mp = MediaPlugin(cfg, store, image_generator=_RecordingGen(), photo_dir=tmp_path / "out")  # type: ignore[arg-type]
    try:
        # 1. Rear-camera POV scene (coffee & desk) -> MUST pass 0 portrait references!
        await mp.render_living_photo("随手拍眼前桌上的热美式和摊开的笔记本", appearance="灰卫衣", weather="阴天")
        assert calls[-1]["ref_names"] == []
        assert "NO face or portrait" in calls[-1]["prompt"]

        # 2. Consecutive selfies -> STRICT handheld physics (no ghost 3rd-person camera!) AND alternating primary ref 05 vs 04
        await mp.render_living_photo(
            "凑超近怼脸自拍，整个脸几乎占满镜头，鼓着嘴吐槽冷死了",
            appearance="米色开衫",
            weather="上海阴，8°C",
        )
        await mp.render_living_photo(
            "举远一点手持自拍，带出背后图书馆窗外的雨",
            appearance="米色开衫",
            weather="上海阴，8°C",
        )
        assert "floating third-person camera" in calls[1]["prompt"]
        assert "COMPLETELY IGNORE and DO NOT copy" in calls[1]["prompt"]
        assert calls[1]["ref_names"][0] != calls[2]["ref_names"][0]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_addressee_isolation_and_outbound_unshared_tom_tagging(tmp_path: Path) -> None:
    """Prevent P0 addressee hijack (answering roommate Zhou Qi in QQ messages) and tag all unshared life events."""
    cfg = _make_config(tmp_path)
    fake_llm = _FakeLLM(
        [
            # Call 1: living_checkin while roommate Zhou Qi asks about Friday noodles -> stays silent on QQ!
            {
                "inner_thought": "周祺周五下午没课正好一起去，当面答应她就行，没必要给对方发消息",
                "messages": [],
                "life_intention": "当面答应周祺周五一起去陈嘉禾那家黄鱼面馆",
                "notebook_update": {
                    "current_mood": "吃饱暖乎乎的",
                    "relational_feel": None,
                    "new_concrete_anchor": "跟周祺说好了周五一起去陈嘉禾那家黄鱼面馆",
                },
            },
            # Call 2: later inbound chat where she actually shares the Friday noodle plan -> clears `·私下未提`!
            {
                "inner_thought": "刚好聊起周末安排，把高中损友陈嘉禾约吃黄鱼面的事自然带一句",
                "messages": ["我高中一个损友陈嘉禾约周五去吃黄鱼面，室友周祺也要一起"],
                "notebook_update": {},
            },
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
        t0 = datetime(2026, 11, 25, 21, 17, tzinfo=SHANGHAI_TZ)
        rt.world.add_event(
            WorldEvent(
                event_id="ev-zhouqi-canteen",
                occurred_at=t0,
                causal_weight="ambient",
                summary="在食堂二楼吃砂锅，周祺问起周五那顿面，说她周五下午没课，可以一起去。",
                involved_npcs=("周祺",),
                shared_with_user=False,
            )
        )
        t1 = datetime(2026, 11, 25, 21, 47, tzinfo=SHANGHAI_TZ)
        a1 = await rt.run_living_checkin(now=t1, wakeup_kind="living_checkin")
        assert a1 is not None and a1.messages == []
        # Verify system & user prompts carry strict addressee isolation + explicit unshared ToM tag + ZERO hardcoded user identity!
        sys_p = rt.mind.static_prefix
        usr_p = fake_llm.calls[0]["user_prompt"]
        assert "只能发给手机另一头【对方】的 QQ 私聊窗口" in sys_p
        assert "绝不填对室友/朋友的感受" in sys_p
        assert "【私下发生·尚未向对方提过】" in usr_p
        assert "与对方的 QQ 私聊窗口：暂无历史记录" in usr_p
        assert "绝不要错把对身边人说的话发进 QQ" in usr_p
        assert ("远在" + "成都") not in sys_p and ("远在" + "成都") not in usr_p
        assert ("丁" + "奥轩") not in sys_p and ("丁" + "奥轩") not in usr_p
        assert ("丁" + "奥轩") not in rt.mind.notebook.relational_feel
        # Unshared notebook anchor is tagged `·私下未提`
        assert any("·私下未提] 跟周祺说好了周五一起去陈嘉禾那家黄鱼面馆" in x for x in rt.mind.notebook.concrete_anchors)

        # Once she actually tells Geoff on QQ, BOTH WorldEvent and notebook anchor clear the private tag!
        t2 = datetime(2026, 11, 25, 22, 10, tzinfo=SHANGHAI_TZ)
        await rt.handle_inbound_burst(
            [
                ChatMessage(
                    id=None,
                    speaker="user",
                    text="你这周五晚上有什么安排呀",
                    at=t2,
                    platform_msg_id="u-fri-1",
                )
            ],
            now=t2,
        )
        assert rt.store.recent_world_events(limit=5)[-1].shared_with_user is True
        assert all("·私下未提]" not in x for x in rt.mind.notebook.concrete_anchors)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_wave1_organic_triggers_replace_hourly_polling_with_zero_noise_and_6d_resonance(
    tmp_path: Path,
) -> None:
    """Verify blind hourly polling is replaced by 0ms organic triggers:
    - Quiet unrelated feed -> 0 LLM calls!
    - Fresh feed item echoing shared idioculture -> triggers `spontaneous_resonance` ONCE (deduped!)
    - Prospective countdown entering pre-window -> triggers `prospective_reminder` ONCE
    - Prolonged >=18h silence + lingering thought -> triggers 6D CCRT rumination
    - Late-night drowsiness -> triggers `circadian_winddown` ONCE
    """
    cfg = _make_config(tmp_path)
    fake_llm = _FakeLLM(
        [
            {"inner_thought": "刷到这个猫猫咖啡馆视频笑死，顺手甩一句", "messages": ["刚刷到个超级像咱俩吐槽过那家店的猫"], "notebook_update": {}},
            {"inner_thought": "答辩快到了，顺口祝个顺利", "messages": ["快到答辩点了，别紧张"], "notebook_update": {}},
            {"inner_thought": "太晚了眼皮打架，先洗漱睡了", "messages": [], "life_intention": "洗漱睡觉", "notebook_update": {}},
            {"inner_thought": "安静了快一天心里还悬着那件事", "messages": [], "notebook_update": {}},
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
        assert rt.health_snapshot()["scheduler"]["hourly_polling_disabled"] is True
        t0 = datetime(2026, 11, 26, 14, 0, tzinfo=SHANGHAI_TZ)
        # 1. Mundane unrelated passive feed (including generic "活动" RSS headline with lingering周祺 thought!) -> 0 LLM calls!
        rt.mind.notebook.lingering_thoughts.append("等群里把吃面的日子定下来，顺便想想要不要问问周祺去不去")
        rt.store.save_notebook(rt.mind.notebook, at=t0)
        game_rss = "[机核] 「游戏制作人大师课」线下活动开启，《博德之门1&2》《这是我的战争》《守望先锋》主创齐聚！"
        assert (
            rt.memory.detect_organic_resonance(
                game_rss,
                now=t0,
                lingering_thoughts=rt.mind.notebook.lingering_thoughts,
                allow_6d_ccrt=True,
            )
            is None
        )
        rt.world.set_passive_feed(["[新闻] 某地高速公路例行养护公告", game_rss])
        assert await rt.run_organic_triggers(now=t0) is None
        assert len(fake_llm.calls) == 0

        # 2. Fresh passive feed echoing shared idioculture -> triggers `spontaneous_resonance` ONCE & dedupes!
        rt.mind.notebook.idioculture.append("吐槽过愚园路那家高冷橘猫咖啡馆")
        rt.store.save_notebook(rt.mind.notebook, at=t0)
        rt.world.set_passive_feed(["[B站热门] 探店上海愚园路高冷橘猫咖啡馆老板爆笑日常"])
        kind1 = await rt.run_organic_triggers(now=t0 + timedelta(minutes=5))
        assert kind1 == "spontaneous_resonance"
        assert fake_llm.calls[-1]["purpose"] == "mind_v3_spontaneous_resonance"
        assert "触动我的瞬间" in fake_llm.calls[-1]["user_prompt"]
        # Re-running immediately with same feed -> deduped (0 extra calls!)
        assert await rt.run_organic_triggers(now=t0 + timedelta(minutes=10)) is None
        assert len(fake_llm.calls) == 1

        # 3. Prospective countdown pre-window (45m before defense) -> `prospective_reminder` ONCE!
        defense_at = datetime(2026, 11, 26, 15, 0, tzinfo=SHANGHAI_TZ)
        await rt.memory.add_episodic(
            kind="counterpart_fact",
            text="对方下午三点大四开题答辩",
            occurred_at=t0 - timedelta(days=1),
            known_by={"self", "user"},
            prospective_at=defense_at,
            embed=False,
        )
        kind2 = await rt.run_organic_triggers(now=datetime(2026, 11, 26, 14, 15, tzinfo=SHANGHAI_TZ))
        assert kind2 == "prospective_reminder"
        assert fake_llm.calls[-1]["purpose"] == "mind_v3_prospective_reminder"
        assert await rt.run_organic_triggers(now=datetime(2026, 11, 26, 14, 25, tzinfo=SHANGHAI_TZ)) is None

        # 4. Late-night drowsiness -> `circadian_winddown` ONCE & structured sleep transition
        emb = rt.world.load_embodied()
        emb.awake_hours = 16.0
        emb.asleep = False
        rt.world.save_embodied(emb)
        t_winddown = datetime(2026, 11, 26, 23, 30, tzinfo=SHANGHAI_TZ)
        kind3 = await rt.run_organic_triggers(now=t_winddown)
        assert kind3 == "circadian_winddown"
        assert rt.world.get_pending_intention() == "洗漱睡觉"
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="洗漱睡觉"),
            now=t_winddown,
        )
        assert rt.world.load_embodied().asleep is True

        # 5. Prolonged >=18h silence + lingering thought -> 6D CCRT rumination (when awake)
        emb2 = rt.world.load_embodied()
        emb2.asleep = False
        emb2.awake_hours = 4.0
        rt.world.save_embodied(emb2)
        rt.mind.notebook.lingering_thoughts.append("总觉得自己没把话说透，心里有点委屈又拉不下脸先问")
        rt.store.save_notebook(rt.mind.notebook, at=datetime(2026, 11, 27, 12, 0, tzinfo=SHANGHAI_TZ))
        kind4 = await rt.run_organic_triggers(now=datetime(2026, 11, 27, 14, 0, tzinfo=SHANGHAI_TZ))
        assert kind4 == "spontaneous_resonance"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_wave1_dynamic_wait_mid_burst_preemption_and_self_aftermath_recall(
    tmp_path: Path,
) -> None:
    """Verify dynamic wait-for-more debounce, mid-burst preemption, yield floor, and 25-110s aftermath recall."""
    from dataclasses import replace

    cfg = replace(_make_config(tmp_path), ingress_coalesce_seconds=1.4, ingress_wait_more_seconds=4.5)
    fake_llm = _FakeLLM(
        [
            # Call 1: MindCore yields floor via wait_for_more=True
            {
                "inner_thought": "对方刚说‘诶跟你说个事’，明显还在打下一句，我先安静等他说完",
                "messages": [],
                "wait_for_more": True,
                "notebook_update": {},
            },
            # Call 2: Impulsive reply with aftermath_seconds=40
            {
                "inner_thought": "有点上头脱口而出太冲了，过会儿看看要不要撤回",
                "messages": ["行那你以后都别管我算了"],
                "aftermath_seconds": 40,
                "notebook_update": {},
            },
            # Call 3: self_aftermath wake 45s later -> decides to recall inside QQ 120s window!
            {
                "inner_thought": "嘶刚才那句说太重了，趁两分钟还没过赶紧撤回换种说法",
                "messages": ["算了刚那句当我没说，就是有点烦"],
                "recall_own_last": True,
                "notebook_update": {},
            },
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
        t0 = datetime(2026, 11, 26, 20, 0, tzinfo=SHANGHAI_TZ)
        # 1. Adaptive coalesce delay: cliffhangers & captionless image wait 4.5s; normal message waits 1.4s
        m_lead = ChatMessage(id=None, speaker="user", text="诶跟你说个事", at=t0, platform_msg_id="u-lead")
        m_img = ChatMessage(id=None, speaker="user", text="[发来一张图片]", at=t0, modality="image", platform_msg_id="u-img")
        m_full = ChatMessage(id=None, speaker="user", text="今天晚饭吃了牛肉面很好吃", at=t0, platform_msg_id="u-full")
        assert rt._compute_coalesce_delay([m_lead]) == pytest.approx(4.5)
        assert rt._compute_coalesce_delay([m_img]) == pytest.approx(4.5)
        assert rt._compute_coalesce_delay([m_full]) == pytest.approx(1.4)

        # 2. Explicit wait_for_more yields floor silently
        a1 = await rt.handle_inbound_burst([m_lead], now=t0)
        assert a1.wait_for_more is True
        assert reply_target.sent == []

        # 3. Mid-burst preemption: stop remaining bubbles the instant should_preempt() turns True!
        preempt_after_first = {"flag": False}

        class _PreemptingTarget(_FakeReplyTarget):
            async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
                res = await super().reply(content=content, **kwargs)
                preempt_after_first["flag"] = True
                return res

        pt = _PreemptingTarget()
        rt.qq._reply_target_factory = lambda: pt
        delivered = await rt.qq.deliver_action(
            MindAction(
                messages=["第一条气泡", "第二条过时气泡", "第三条过时气泡"],
                micro_followup="过时补句",
            ),
            now=t0 + timedelta(seconds=10),
            should_preempt=lambda: preempt_after_first["flag"],
        )
        assert pt.sent == ["第一条气泡"]
        assert len(delivered) == 1
        assert rt.store.pending_wakes() == []  # stale micro_followup dropped cleanly!

        # 4. Self-expression aftermath (25-110s recall window): fires if silent, recalls via delete_msg!
        rt.qq._reply_target_factory = lambda: reply_target
        t1 = datetime(2026, 11, 26, 20, 5, tzinfo=SHANGHAI_TZ)
        m_arg = ChatMessage(id=None, speaker="user", text="你别老瞎操心了行不行", at=t1, platform_msg_id="u-arg")
        a2 = await rt.handle_inbound_burst([m_arg], now=t1)
        assert a2.aftermath_seconds == 40
        assert reply_target.sent == ["行那你以后都别管我算了"]
        pending = rt.store.pending_wakes()
        assert len(pending) == 1 and pending[0].kind == "aftermath"

        # 45s later, user still hasn't replied -> aftermath wakes MindCore & recalls last message!
        fired = await rt.process_due_wakes(now=t1 + timedelta(seconds=45))
        assert fired == 1
        assert fake_llm.calls[-1]["purpose"] == "mind_v3_self_aftermath"
        assert reply_target.recalled == ["m_1"]
        assert reply_target.sent[-1] == "算了刚那句当我没说，就是有点烦"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_wave2_biographical_clock_macro_horizon_consolidation_and_bedtime_sleep_fix(
    tmp_path: Path,
) -> None:
    """Verify Wave 2 long-horizon living upgrades:
    1. Canonical biographical clock advances cleanly across semesters, winter vacation, and graduation.
    2. Bedtime sleep fix: falling asleep at 22:58 does NOT falsely wake at 23:10!
    3. Slow-cycle macro horizon updates on stage transition and renders inside present world.
    4. Weekly/monthly consolidation distills durable `stable_portrait` & persists to MemoryRiver for 6D recall.
    """
    from companion_daemon.mind_v3.world_engine import compute_biographical_stage

    # 1. Canonical biographical clock (born 2005-04-12, ECNU enrolled Sep 2024)
    b_nov = compute_biographical_stage(datetime(2026, 11, 25, 20, 0, tzinfo=SHANGHAI_TZ))
    b_exam = compute_biographical_stage(datetime(2026, 12, 24, 15, 0, tzinfo=SHANGHAI_TZ))
    b_win = compute_biographical_stage(datetime(2027, 1, 20, 11, 0, tzinfo=SHANGHAI_TZ))
    b_spr = compute_biographical_stage(datetime(2027, 2, 25, 10, 0, tzinfo=SHANGHAI_TZ))
    b_grad = compute_biographical_stage(datetime(2028, 8, 10, 10, 0, tzinfo=SHANGHAI_TZ))
    assert b_nov["age"] == 21 and "大三上学期" in b_nov["life_stage"]
    assert "期末" in b_exam["life_stage"]
    assert "寒假" in b_win["life_stage"] and "嘉兴" in b_win["life_stage"]
    assert "大三下学期" in b_spr["life_stage"]
    assert b_grad["age"] == 23 and "毕业后" in b_grad["life_stage"]

    cfg = _make_config(tmp_path)
    fake_llm = _FakeLLM(
        [
            # Call 1: advance_macro_horizon (entering winter vacation in Jiaxing)
            {
                "current_base_note": "浙江嘉兴老街家里与父母小书店（寒假返乡）",
                "life_arcs": [
                    {
                        "arc": "寒假返乡与老街书店",
                        "stage": "大三上期末已考完，拎箱坐高铁回嘉兴帮爸妈盘点年节新书",
                        "next_inflection": "春节前后走亲访友，二月下旬返沪准备大三下学期",
                    }
                ],
                "settled_milestones": ["2027-01 考完大三上期末考试，返乡回嘉兴过寒假"],
            },
            # Call 2: consolidate_long_term_memory
            {
                "stable_portrait": [
                    "对方叫阿泽，在杭州做前端开发，不吃香菜，熬夜过一点易偏头痛",
                    "平时最爱喝桂花拿铁，聊熟后喜欢一起开玩笑畅想未来",
                ],
                "idioculture": ["合开一家叫‘半夜不睡’的书店咖啡馆"],
                "self_narrative": ["熟起来以后愿意主动惦记对方的作息和小习惯"],
                "relational_feel": "聊了两个月已经很熟络自然，彼此熟悉口味和作息边界",
            },
        ]
    )
    rt = MindV3Runtime(
        config=cfg,
        llm=fake_llm,
        reply_target_factory=lambda: _FakeReplyTarget(),
        pacing_enabled=False,
    )
    try:
        # 2. Bedtime sleep fix: sleeping at 22:58 stays asleep at 23:10 (never false-wakes!)
        t_bed = datetime(2026, 11, 25, 22, 58, tzinfo=SHANGHAI_TZ)
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="洗漱睡觉"),
            now=t_bed,
        )
        assert rt.world.load_embodied().asleep is True
        ev_2310 = await rt.world.tick(now=datetime(2026, 11, 25, 23, 10, tzinfo=SHANGHAI_TZ))
        assert ev_2310 is None
        assert rt.world.load_embodied().asleep is True

        # 3. Macro life horizon updates cleanly and renders in present world
        t_jan = datetime(2027, 1, 15, 11, 0, tzinfo=SHANGHAI_TZ)
        horizon = await rt.world.advance_macro_horizon(now=t_jan, force=True)
        assert "嘉兴" in horizon["current_base_note"]
        assert len(horizon["life_arcs"]) == 1
        rendered = rt.world.render_present_world(t_jan)
        assert "寒假" in rendered
        assert "近期跨周/跨月人生主线与已落定节点" not in rendered
        assert "2027-01 考完大三上期末考试" in rt.mind.effective_system_prompt

        # 4. Weekly/monthly consolidation distills durable portrait ONLY into notebook (no consolidated_portrait dup)
        for i in range(6):
            rt.store.add_message(
                ChatMessage(
                    id=None,
                    speaker="user" if i % 2 == 0 else "self",
                    text="我在杭州做前端，死活不吃香菜，熬夜容易偏头痛" if i == 0 else f"日常聊天第{i}句",
                    at=datetime(2026, 11, 26, 10 + i, 0, tzinfo=SHANGHAI_TZ),
                    platform_msg_id=f"c-{i}",
                )
            )
        consolidated = await rt.mind.consolidate_long_term_memory(now=t_jan, force=False)
        assert consolidated is True
        assert any("不吃香菜" in p for p in rt.mind.notebook.stable_portrait)
        assert any("半夜不睡" in x for x in rt.mind.notebook.idioculture)
        assert not any(
            m.kind == "consolidated_portrait"
            for m in rt.store.all_active_memories()
        )
    finally:
        await rt.aclose()


def test_deepseek_lowthink_douban_draftjs_excerpt_and_undercurrents(tmp_path: Path) -> None:
    """Verify Brain-in-a-Vat minimal upgrades:
    1. DeepSeek `lowthink` attaches thinking/reasoning_effort + 700 token headroom; disabled keeps payload lean.
    2. Douban book review RSS cleanly unwraps Draft.js `blocks[].text` into pure Chinese prose.
    3. `LivingNotebook.undercurrents` persists, caps at 4, and renders cleanly.
    """
    from companion_daemon.mind_v3.external_feeds import _extract_clean_excerpt, parse_rss_or_atom
    from companion_daemon.mind_v3.llm_client import build_deepseek_payload
    from companion_daemon.mind_v3.mind_core import MAX_UNDERCURRENTS, render_notebook
    from companion_daemon.mind_v3.models import LivingNotebook

    # 1. DeepSeek lowthink payload
    p_off = build_deepseek_payload(
        model="deepseek-chat", system_prompt="sys", user_prompt="hi", temperature=0.7, max_tokens=900
    )
    assert "thinking" not in p_off and p_off["max_tokens"] == 900
    p_low = build_deepseek_payload(
        model="deepseek-chat",
        system_prompt="sys",
        user_prompt="hi",
        temperature=0.95,
        max_tokens=1500,
        reasoning_effort="low",
    )
    assert p_low["thinking"] == {"type": "enabled"}
    assert p_low["reasoning_effort"] == "low"
    assert p_low["max_tokens"] == 2200

    # 2. Douban Draft.js book review prose extraction (zero raw JSON leak!)
    draft_raw = (
        '评论: 中国菜市场 {"entityMap": {"0": {"type": "IMAGE"}}, '
        '"blocks": [{"text": "这本书把菜市场写成田野标本，却少了真正买菜人的烟火气。"}]}'
    )
    clean_ex = _extract_clean_excerpt(draft_raw, limit=180)
    assert "entityMap" not in clean_ex
    assert "烟火气" in clean_ex
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><item>
      <title>评《中国菜市场》</title>
      <pubDate>Wed, 25 Nov 2026 10:00:00 +0800</pubDate>
      <guid>db-rev-1</guid>
      <description><![CDATA[{draft_raw}]]></description>
    </item></channel></rss>"""
    items = parse_rss_or_atom(rss_xml.encode("utf-8"), source_label="豆瓣书评")
    assert len(items) == 1 and "烟火气" in items[0].excerpt and "entityMap" not in items[0].excerpt

    # 3. LivingNotebook.undercurrents serialization + rendering + cap
    nb = LivingNotebook(
        undercurrents=[f"长期心事第{i}条" for i in range(6)],
    )
    rt_nb = LivingNotebook.from_dict(nb.to_dict())
    assert len(rt_nb.undercurrents) == 6
    rendered = render_notebook(rt_nb)
    assert "沉在水下的长期心事与观点暗流" in rendered
    assert "长期心事第5条" in rendered
    assert "长期心事第0条" not in rendered  # capped at MAX_UNDERCURRENTS=4 on render
    assert MAX_UNDERCURRENTS == 4


@pytest.mark.asyncio
async def test_nine_layer_soil_bge_resonance_macro_undercurrents_and_anti_spam(tmp_path: Path) -> None:
    """Verify the 3 minimal 9-layer soil levers + 4 hygiene guards:
    1. High-nutrition cultural feeds (Douban/Zhihu) sort ahead of Bilibili & AI-slop titles are filtered out.
    2. Macro horizon seeds `undercurrents` into LivingNotebook and topic-overlap dedupe keeps orthogonal threads alive.
    3. Local BGE 20y resonance triggers at cos >= 0.65 (rejects <0.65) with 48h dedupe.
    4. Unanswered 2-message self streak suppresses ambient resonance spam.
    """
    import httpx
    from companion_daemon.mind_v3.external_feeds import ExternalFeedsClient
    from companion_daemon.mind_v3.models import EpisodicMemory

    now = datetime(2026, 11, 28, 15, 0, tzinfo=SHANGHAI_TZ)

    # 1. Feed priority & AI-slop filtering
    def feed_handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "api.bilibili.com" in u:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {"bvid": "BV1", "title": "153分钟超长大合集！【末日来临，我从吃丧尸开始成神！】【AI全民制作人】", "pubdate": int(now.timestamp()), "owner": {"name": "a"}},
                            {"bvid": "BV2", "title": "上海老洋房里的独立书店漫游", "pubdate": int(now.timestamp()), "owner": {"name": "b"}},
                        ]
                    },
                },
            )
        if "douban.com/feed/review/book" in u:
            xml = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><item>
              <title>评《中国菜市场》</title><pubDate>Sat, 28 Nov 2026 10:00:00 +0800</pubDate>
              <guid>d1</guid><description>一篇很有锋芒的书评正文</description></item></channel></rss>"""
            return httpx.Response(200, content=xml.encode("utf-8"))
        if "zhihu.com/api/4/news/latest" in u:
            return httpx.Response(200, json={"stories": [{"id": 999, "title": "洋葱头圆顶为什么流行"}]})
        if "zhihu.com/api/4/news/999" in u:
            return httpx.Response(200, json={"body": "<p>洋葱头圆顶其实是伊朗建筑文化影响的产物。</p>"})
        return httpx.Response(503, text="skip")

    cfg = _make_config(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(feed_handler)) as hc:
        fc = ExternalFeedsClient(cfg, http_client=hc)
        items = await fc.poll_fresh_feeds(now=now, asleep=False)
    assert any("豆瓣书评" in x for x in items)
    assert any("知乎日报" in x for x in items)
    assert not any("吃丧尸" in x for x in items)
    # High-nutrition prose feeds come strictly BEFORE Bilibili
    bili_idx = next(i for i, x in enumerate(items) if "B站热门" in x)
    douban_idx = next(i for i, x in enumerate(items) if "豆瓣书评" in x)
    zhihu_idx = next(i for i, x in enumerate(items) if "知乎日报" in x)
    assert douban_idx < bili_idx and zhihu_idx < bili_idx

    # 2. Macro horizon undercurrents + undercurrent topic dedupe + BGE 20y resonance + anti-spam
    fake_llm = _FakeLLM(
        [
            # Call 1: advance_macro_horizon -> seeds 2 orthogonal undercurrents
            {
                "current_base_note": "华东师大宿舍（上海）",
                "life_arcs": [{"arc": "大三学业", "stage": "赶论文与看实习", "next_inflection": "交稿"}],
                "settled_milestones": [],
                "undercurrents": [
                    "怕自己读中文系只有文艺感悟拿不出硬本事",
                    "挂念嘉兴老街父母书店秋冬淡季生意不好",
                ],
            },
            # Call 2: WorldEngine tick -> ambient cafeteria scene that hits BGE 20y memory (cos=1.0)
            {
                "embodied_update": {
                    "location": "华东师大河西食堂",
                    "current_activity": "端盘子找座位",
                    "physical_friction": "",
                    "appearance": "针织开衫",
                    "physical_feel": "清醒",
                    "co_presence": "食堂人挺多",
                    "asleep": False,
                },
                "event": {
                    "causal_weight": "ambient",
                    "summary": "食堂隔壁桌男生站椅子上模仿老师被阿姨当场制止，全场笑翻",
                    "unknown_boundary": "",
                    "involved_npcs": [],
                    "irreversible": False,
                },
                "npc_updates": [],
            },
            # Call 3: MindCore spontaneous_resonance wakeup triggered by BGE 20y echo!
            {
                "inner_thought": "一下想起高中校庆那个无线麦事故",
                "messages": ["刚在食堂看个男生模仿老师被阿姨秒杀", "突然想起我高中校庆无线麦忘关静音"],
                "notebook_update": {
                    # Similar thesis undercurrent should replace the old thesis one, NOT evict the bookstore one!
                    "update_undercurrent": "怕自己读中文系写论文只有文艺感悟、拿不出硬本事",
                },
            },
            # Call 4: Second ambient WorldEngine tick (with >=2 unanswered self messages -> should suppress!)
            {
                "embodied_update": {
                    "location": "华东师大图书馆",
                    "current_activity": "翻书",
                    "physical_friction": "",
                    "appearance": "针织开衫",
                    "physical_feel": "清醒",
                    "co_presence": "独处",
                    "asleep": False,
                },
                "event": {
                    "causal_weight": "ambient",
                    "summary": "图书馆里翻到一本旧书夹着褪色书签",
                    "unknown_boundary": "",
                    "involved_npcs": [],
                    "irreversible": False,
                },
                "npc_updates": [],
            },
        ]
    )
    rt = MindV3Runtime(config=cfg, llm=fake_llm, reply_target_factory=lambda: _FakeReplyTarget(), pacing_enabled=False)
    try:
        # Inject 2 synthetic prehistory vectors + deterministic embedder
        rt.memory.prehistory = [
            EpisodicMemory(
                mem_id="pre:mic-blunder",
                kind="prehistory",
                text="高中校庆有男生忘关无线麦，全场大音箱公放吐槽主任像膨胀河豚",
                occurred_at=datetime(2022, 10, 1, 10, 0, tzinfo=SHANGHAI_TZ),
                known_by={"self"},
                embedding=[1.0, 0.0, 0.0],
            ),
            EpisodicMemory(
                mem_id="pre:old-bookmark",
                kind="prehistory",
                text="在嘉兴老街父母书店翻到一本泛黄旧书签",
                occurred_at=datetime(2019, 5, 1, 10, 0, tzinfo=SHANGHAI_TZ),
                known_by={"self"},
                embedding=[0.0, 1.0, 0.0],
            ),
        ]

        async def _fake_embed(text: str) -> list[float] | None:
            if "模仿老师" in text:
                return [1.0, 0.0, 0.0]  # cos=1.0 -> hits pre:mic-blunder!
            if "旧书" in text:
                return [0.0, 1.0, 0.0]  # cos=1.0 -> hits pre:old-bookmark!
            return [0.0, 0.0, 1.0]  # cos=0.0 -> no hit!

        rt.memory.embed_text = _fake_embed  # type: ignore[method-assign]

        # Macro horizon stays strictly in Tier-1 `macro_life_horizon` (including `undercurrents`) and NEVER dual-writes into `nb.undercurrents`
        await rt.world.advance_macro_horizon(now=now, force=True)
        assert rt.store.load_notebook().undercurrents == []
        assert "大三学业" in rt.mind.effective_system_prompt
        assert "父母书店" in rt.mind.effective_system_prompt
        assert "文艺感悟" in rt.mind.effective_system_prompt
        # Seed notebook undercurrents directly to verify MindCore topic-overlap dedupe keeps orthogonal threads alive
        rt.mind.notebook.undercurrents = [
            "怕自己读中文系只有文艺感悟拿不出硬本事",
            "挂念嘉兴老街父母书店秋冬淡季生意不好",
        ]
        rt.store.save_notebook(rt.mind.notebook, at=now)

        # Threshold check: unrelated text returns None
        assert await rt.memory.match_bge_prehistory_resonance("今天天气不错去食堂吃了个饭", threshold=0.65) is None

        # Counterpart has already broken the ice earlier -> BGE 20y echo is eligible to fire once
        rt.store.add_message(
            ChatMessage(id=None, speaker="user", text="最近学校忙不忙呀", at=now - timedelta(hours=10))
        )

        # Tick 1: ambient event triggers BGE 20y resonance -> MindCore wakes & sends 2 bubbles
        ev1 = await rt.run_world_tick(now=now)
        assert ev1 is not None
        assert any("无线麦" in m.text for m in rt.store.recent_messages(5))
        # Dedupe kept the orthogonal family bookstore undercurrent alive!
        nb_after = rt.store.load_notebook()
        assert any("父母书店" in u for u in nb_after.undercurrents)
        assert sum(1 for u in nb_after.undercurrents if "文艺感悟" in u) == 1

        # Tick 2 (2 hours later): she now has 2 unanswered self messages -> ambient BGE wakeup is suppressed!
        calls_before = len(fake_llm.calls)
        ev2 = await rt.run_world_tick(now=now + timedelta(hours=2))
        assert ev2 is not None
        assert len(fake_llm.calls) == calls_before + 1  # ONLY WorldEngine ran; MindCore did NOT spam!
    finally:
        await rt.aclose()
