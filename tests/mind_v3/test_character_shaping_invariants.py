"""Non-tautological, anti-lazy architectural invariant tests for Mind v3 Character-Shaping Architecture.

Rigorously verifies EVERY hard principle in `AGENTS.md` and `character_shaping_unified_blueprint.md`
(including negative controls, dense vector stubs, 550+ row stress tests, real WorldEngine renders,
and full `MindV3Runtime.run_organic_triggers()` / `run_world_tick()` end-to-end paths):
1. Equal treatment & solo growth: high-density 14d solo life (90+ ambient + early causal, 0 user msgs),
   first-ever calendar stage transition, mixed 4+2 week, solo counterpart protection, explicit
   `chapter_known_by_user` ToM, `spontaneous_recall` inside consolidation, and bidirectional
   `macro_life_horizon` <-> `evolving_self_chronicle` sync.
2. TTT Semanticization + BGE Dense Schema Updating + 550-Row Starvation Stress + Zero Keyword Hiding:
   real dense cosine >= 0.78 merge for zero-bigram paraphrased views + negative control non-merge,
   550+ newer episodic rows without starving Day-1 repertoire/chapters, ambient+NPC non-leakage,
   zero keyword gate in `render_present_world`, `bookkeep_turns` semantic takeaway persistence.
3. 6D Resonance Negative Control + Affect Negation Guard + Equal-Treatment Private Routing:
   negated affect text ("不委屈了") returns empty dims, unrelated calm query ("中午吃了红烧肉")
   NEVER recalls dramatic self-contained diary, affect ablation activates it, and private memory
   resonance routes to `solitary_reflect` rather than raw QQ broadcast.
4. Berntsen IAM Multi-Cue Recall with REAL `WorldEngine.render_present_world` + No 0s Self-Echo:
   standalone "嗯" stays gated to `[]` (never poisoned by `当前人生阶段`), 3-day-old chat does NOT
   attach to "早安", 5-min reaction "笑死" DOES inherit active topic, birthday/holiday cue extracted,
   cold-start solo `run_world_tick` privately runs `solitary_reflect` without 0s takeaway self-echo.
5. Rimé Shame Secrecy & 1-3 Day Delayed Echo Queue Isolation:
   parses "两天后" (2880m) / "3天后" (4320m) / "后天" (2880m), and proves a 25m `chat_aftermath`
   echo NEVER overwrites or deletes a 48h `self_echo` pending in `solitary_pending_echo`.
6. Two-Tier KV-Safe Prefix + 24h Active Chat Slow-Cycle Lock + Balanced 4-Section Truncation +
   OpenRouter Dual Cache Breakpoint + End-to-End `run_organic_triggers()`.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from companion_daemon.mind_v3 import living_lexicon
from companion_daemon.mind_v3.config import MindV3Config
from companion_daemon.mind_v3.llm_client import build_openrouter_payload
from companion_daemon.mind_v3.memory_river import MemoryRiver, infer_active_affect_dims
from companion_daemon.mind_v3.mind_core import (
    ACTIVE_INNER_THREAD_KV_KEY,
    EVOLVING_CHRONICLE_KV_KEY,
    MAX_EVOLVING_CHRONICLE_CHARS,
    MindCore,
    parse_plain_tag_action,
    render_evolving_chronicle,
)
from companion_daemon.mind_v3.models import (
    SHANGHAI_TZ,
    CallTelemetry,
    ChatMessage,
    EmbodiedState,
    EpisodicMemory,
    WorldEvent,
)
from companion_daemon.mind_v3.runtime import MindV3Runtime
from companion_daemon.mind_v3.store import MindV3Store
from companion_daemon.mind_v3.world_engine import WorldEngine

REPO_ROOT = Path(__file__).resolve().parents[2]
CHAR_YAML = REPO_ROOT / "config" / "character.yaml"


def _cst(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=SHANGHAI_TZ)


def _make_cfg(tmp_path: Path, *, mode: str = "plain_tags") -> MindV3Config:
    return MindV3Config(
        primary_provider="tokenhub",
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=tmp_path / "mind_v3.sqlite",
        prehistory_db_path=tmp_path / "missing_prehistory.sqlite",
        character_yaml_path=CHAR_YAML,
        sticker_vault_dir=tmp_path / "stickers",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:1",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name="林同学",
        mind_output_mode=mode,
        tokenhub_api_key="test-key",
        tokenhub_model="hy4",
    )


class _ScriptedLLM:
    """Deterministic multi-call LLM stub recording every exact system_prompt & user_prompt."""

    def __init__(
        self,
        *,
        json_replies: list[dict[str, Any]] | None = None,
        text_replies: list[str | tuple[str, str]] | None = None,
    ) -> None:
        self.provider = "tokenhub"
        self.model = "hy4"
        self._json_replies = list(json_replies or [])
        self._text_replies = list(text_replies or [])
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "",
        **_kw: Any,
    ) -> tuple[dict[str, Any], CallTelemetry]:
        self.calls.append(
            {"mode": "json", "purpose": purpose, "system_prompt": system_prompt, "user_prompt": user_prompt}
        )
        reply = self._json_replies.pop(0) if self._json_replies else {}
        return reply, CallTelemetry(
            recorded_at=_cst(2026, 12, 1, 12, 0),
            provider="tokenhub",
            model="hy4",
            purpose=purpose,
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=40,
            cost_cny=0.0001,
        )

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "",
        **_kw: Any,
    ) -> tuple[str, str, CallTelemetry]:
        self.calls.append(
            {"mode": "text", "purpose": purpose, "system_prompt": system_prompt, "user_prompt": user_prompt}
        )
        reply_item = self._text_replies.pop(0) if self._text_replies else "<想>安静想想。</想>"
        if isinstance(reply_item, tuple):
            reply, reasoning = reply_item
        else:
            reply, reasoning = reply_item, ""
        return reply, reasoning, CallTelemetry(
            recorded_at=_cst(2026, 12, 1, 12, 0),
            provider="tokenhub",
            model="hy4",
            purpose=purpose,
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=40,
            cost_cny=0.0001,
        )


class _NoopFeeds:
    async def fetch_all(self, *_a: Any, **_kw: Any) -> list[str]:
        return []

    async def poll_fresh_feeds(self, *_a: Any, **_kw: Any) -> list[str]:
        return []

    async def fetch_shanghai_weather(self) -> str:
        return "上海多云 14°C"


class _StubDenseMemoryRiver(MemoryRiver):
    """MemoryRiver with deterministic 4-dim semantic topic embeddings so BGE-M3 dense paths truly run."""

    def __init__(self, cfg: MindV3Config, store: MindV3Store, topic_vectors: dict[str, list[float]]) -> None:
        super().__init__(cfg, store)
        self._topic_vectors = topic_vectors
        self.embed_calls: list[str] = []

    async def embed_text(self, text: str) -> list[float] | None:
        self.embed_calls.append(text)
        for kw, vec in self._topic_vectors.items():
            if kw in text:
                return list(vec)
        return [0.0, 0.0, 0.0, 1.0]


@pytest.mark.asyncio
async def test_equal_treatment_solo_growth_high_density_mixed_week_and_calendar_transition(
    tmp_path: Path,
) -> None:
    """High-density 14d solo growth (90+ ambient + early causal, 0 user msgs), first-ever calendar
    stage transition, mixed 4+2 week, solo counterpart protection, ToM chapter_known_by_user,
    consolidation recall participation, and bidirectional macro_life_horizon <-> Tier-1 sync.
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)

    # Seed prior counterpart threads, idioculture, macro_life_horizon, and an older semantic schema
    t_start = _cst(2026, 12, 1, 9, 0)
    await river.add_semantic_repertoire(
        takeaway="总觉得父母嘴硬报喜不报忧的时候，背后多半藏着不想拖累人的辛苦",
        occurred_at=t_start - timedelta(days=2),
        origin_hint="平时和家里通电话的感觉",
        embed=False,
    )
    store.save_kv(
        "macro_life_horizon",
        {
            "last_updated_at": t_start.isoformat(),
            "last_stage": "大三上学期（日常课业与论文阅读期）",
            "life_arcs": [{"arc": "嘉兴老街书店转型", "stage": "试着做周末旧书市集", "next_inflection": "看寒假客流"}],
            "settled_milestones": ["2026年11月敲定学年论文题目"],
        },
        at=t_start,
    )

    # High-density 14d solo world: 1 early Day-2 causal event + 90 ambient events (~6.5/day!) + 0 user msgs!
    # Under the old `recent_world_events(limit=30)`, `days_elapsed` would be ~4.5d (<7d) and NEVER trigger!
    store.add_world_event(
        WorldEvent(
            event_id="we:day2-early-causal",
            occurred_at=_cst(2026, 12, 2, 18, 30),
            causal_weight="causal",
            summary="爸爸在嘉兴老街书店电话里意外松口，承认年底周转压力大但夸她眼光稳。",
            unknown_boundary="",
        )
    )
    for idx in range(90):
        dt = t_start + timedelta(hours=idx * 3.6)
        store.add_world_event(
            WorldEvent(
                event_id=f"we:amb-dense-{idx}",
                occurred_at=dt,
                causal_weight="ambient",
                summary=f"在华师大校园图书馆和食堂之间平淡走动记录第{idx}条。",
            )
        )
    store.save_kv(
        "solitary_reflections",
        [
            {
                "at": _cst(2026, 12, 3, 22, 15).isoformat(),
                "thought": "原本以为爸爸又要嘴硬说没事，结果他松口夸我稳当，反而一下子把心里那块石头挪开了。",
            }
        ],
        at=_cst(2026, 12, 3, 22, 15),
    )

    llm = _ScriptedLLM(
        json_replies=[
            # Call 1: 14d solo consolidation (0 user msgs)
            {
                "evolving_chronicle": {
                    "post20_chapters": ["2026年12月：嘉兴老街书店账目波折里，爸爸第一次认真采纳了我的建议。"],
                    "active_strivings": ["想在寒假前弄清自己适不适合留沪做文学编辑"],
                    "evolving_traits_and_tastes": ["遇事不再第一反应自责扛包，敢先问清事实再接招"],
                    "key_life_ties": ["父母：从单向报喜不报忧慢慢转向能商量家里实事"],
                },
                "semantic_repertoire_updates": [],
                "stable_portrait": ["绝不该在零聊天时写入"],
                "idioculture": ["绝不该覆盖老梗"],
                "self_narrative": ["原来家人并不是脆弱到不能听实话"],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": ["思考寒假回嘉兴还是留沪找实习"],
                "keep_counterpart_threads": [],  # Must NOT wipe existing counterpart_threads when user_new_count==0!
                "dominant_tide": "",
                "relational_feel": "绝不该在零聊天时改写",
                "chapter_memory": "十二月初家里书店账目波折，爸爸破天荒松口把我当大人商量。",
                "chapter_known_by_user": False,
            },
            # Call 2: WorldEngine.advance_macro_horizon sees Tier-1 active_strivings & post20_chapters!
            {
                "current_base_note": "华师大闵行校区",
                "life_arcs": [{"arc": "编辑实习试探", "stage": "准备投两家文学杂志社", "next_inflection": "寒假前看回复"}],
                "settled_milestones": ["2026年12月与爸爸坦诚商量书店周转"],
                "undercurrents": ["寒假留沪实习与回家帮忙的两难"],
            },
            # Call 3: First-ever calendar transition (on a brand-new store!)
            {
                "evolving_chronicle": {
                    "post20_chapters": ["2027年1月：正式进期末周，连轴背文学史。"],
                    "active_strivings": None,
                    "evolving_traits_and_tastes": None,
                    "key_life_ties": None,
                },
                "semantic_repertoire_updates": [],
                "stable_portrait": [],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": ["期末备考节奏紧凑"],
                "keep_counterpart_threads": [],
                "dominant_tide": None,
                "relational_feel": None,
                "chapter_memory": None,
                "chapter_known_by_user": False,
            },
            # Call 4: Mixed week (4 solo + 2 user = 6 experiences over 8 days!)
            {
                "evolving_chronicle": {
                    "post20_chapters": None,
                    "active_strivings": ["把寒假实习简历改到自己看着顺眼"],
                    "evolving_traits_and_tastes": None,
                    "key_life_ties": None,
                },
                "semantic_repertoire_updates": [],
                "stable_portrait": ["他说话干脆但不敷衍"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": ["准备简历"],
                "keep_counterpart_threads": ["他下周答辩"],
                "dominant_tide": None,
                "relational_feel": None,
                "chapter_memory": "寒假前最后一周一边赶论文一边和他聊实习，心里踏实了些。",
                "chapter_known_by_user": True,
            },
        ]
    )
    mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
    mind.notebook.idioculture = ["高冷橘猫咖啡馆"]
    mind.notebook.counterpart_threads = ["他正在改毕设开题报告"]
    mind.notebook.relational_feel = "初识舒适"
    store.save_notebook(mind.notebook, at=t_start)

    # 1. 14d solo high-density consolidation MUST fire despite 0 user msgs & 90 ambient events!
    ran_solo = await mind.consolidate_long_term_memory(now=_cst(2026, 12, 15, 21, 0), force=False)
    assert ran_solo is True
    consol_prompt = llm.calls[0]["user_prompt"]
    assert "爸爸在嘉兴老街书店电话里意外松口" in consol_prompt  # Early Day-2 causal NOT evicted by 90 ambient!
    assert "嘉兴老街书店转型" in consol_prompt  # Macro life horizon bridged in!
    assert "脑海里一直留着的个人看法/梗" in consol_prompt  # spontaneous_recall participated in consolidation!
    assert "想在寒假前弄清自己适不适合留沪做文学编辑" in mind.evolving_chronicle_block
    # Solo protection: counterpart fields untouched when user_new_count == 0
    assert mind.notebook.idioculture == ["高冷橘猫咖啡馆"]
    assert mind.notebook.counterpart_threads == ["他正在改毕设开题报告"]
    assert mind.notebook.relational_feel == "初识舒适"
    assert not mind.notebook.stable_portrait
    # Private chapter_memory stays known_by={"self"}
    chapters = store.all_active_memories_by_kind(("life_chapter",), limit=20)
    assert len(chapters) == 1 and chapters[0].known_by == {"self"}

    # 2. Bidirectional bridge: WorldEngine.advance_macro_horizon sees Tier-1 active_strivings & post20_chapters!
    we = WorldEngine(cfg, store, llm=llm)  # type: ignore[arg-type]
    await we.advance_macro_horizon(now=_cst(2026, 12, 16, 10, 0), force=True)
    horizon_prompt = llm.calls[1]["user_prompt"]
    assert "想在寒假前弄清自己适不适合留沪做文学编辑" in horizon_prompt
    assert "爸爸第一次认真采纳了我的建议" in horizon_prompt

    # 3. First-ever calendar stage transition on brand-new store (last_bio_stage == "", Dec 18 regular -> Dec 21 exam week!)
    store2 = MindV3Store(tmp_path / "cal_first.sqlite")
    river2 = MemoryRiver(cfg, store2)
    mind2 = MindCore(cfg, store2, river2, llm)  # type: ignore[arg-type]
    store2.add_world_event(
        WorldEvent(
            event_id="we:dec-regular",
            occurred_at=_cst(2026, 12, 18, 15, 0),
            causal_weight="causal",
            summary="整理完大三上学期常规课所有文学史笔记准备迎考。",
        )
    )
    store2.add_world_event(
        WorldEvent(
            event_id="we:dec-exam",
            occurred_at=_cst(2026, 12, 21, 14, 0),
            causal_weight="causal",
            summary="正式进入期末复习周，图书馆三楼座无虚席。",
        )
    )
    ran_cal_first = await mind2.consolidate_long_term_memory(now=_cst(2026, 12, 21, 21, 0), force=False)
    assert ran_cal_first is True
    assert "正式进期末周" in mind2.evolving_chronicle_block
    store2.close()

    # 4. Mixed life week (4 solo + 2 user = 6 experiences over 8 days) triggers without deadlocking
    #    AND `None` preserves previous post20_chapters while updating active_strivings!
    t_mix_base = _cst(2026, 12, 16, 12, 0)
    for k in range(4):
        store.add_world_event(
            WorldEvent(
                event_id=f"we:mix-{k}",
                occurred_at=t_mix_base + timedelta(days=k + 1),
                causal_weight="causal",
                summary=f"独自整理文学编辑简历样稿第{k}版。",
            )
        )
    store.add_message(ChatMessage(id=None, speaker="user", text="你简历改得怎么样了", at=t_mix_base + timedelta(days=2)))
    store.add_message(ChatMessage(id=None, speaker="user", text="下周我答辩完请你吃面", at=t_mix_base + timedelta(days=5)))
    ran_mixed = await mind.consolidate_long_term_memory(now=t_mix_base + timedelta(days=8), force=False)
    assert ran_mixed is True
    # Old post20_chapters preserved when LLM returned None; active_strivings updated!
    assert "爸爸第一次认真采纳了我的建议" in mind.evolving_chronicle_block
    assert "把寒假实习简历改到自己看着顺眼" in mind.evolving_chronicle_block
    # Explicit chapter_known_by_user=True + user_new_count > 0 -> known_by={"self", "user"}
    chapters_after = store.all_active_memories_by_kind(("life_chapter",), limit=20)
    assert len(chapters_after) == 2 and chapters_after[-1].known_by == {"self", "user"}
    store.close()


@pytest.mark.asyncio
async def test_ttt_semantic_repertoire_bge_dense_merge_starvation_550_and_zero_keyword_hiding(
    tmp_path: Path,
) -> None:
    """Real dense vector cosine >= 0.78 merge (zero bigram overlap!) + non-merge negative control,
    550+ row SQLite starvation stress test, ambient+NPC non-leakage, zero keyword hiding in
    `render_present_world`, and `bookkeep_turns` semantic_takeaway persistence.
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    topic_vecs = {
        "荣国府": [0.95, 0.31, 0.0, 0.0],
        "贾府": [0.96, 0.28, 0.0, 0.0],  # cos ≈ 0.999 with 荣国府, ZERO shared CJK bigrams!
        "红楼": [0.94, 0.34, 0.0, 0.0],
        "桂花拿铁": [0.0, 0.0, 1.0, 0.0],  # orthogonal negative control (cos = 0.0)
    }
    river = _StubDenseMemoryRiver(cfg, store, topic_vecs)

    # 1. Real WorldEngine + Runtime tick: ambient event WITH involved_npcs + semantic_takeaway
    #    MUST persist semantic_repertoire, MUST NOT leak into `episodic_world` / `recent_memories_lines`!
    t_day1 = _cst(2026, 12, 1, 12, 15)
    world_llm = _ScriptedLLM(
        json_replies=[
            {
                "location": "华师大丽娃河食堂",
                "current_activity": "和周祺吃完午饭端盘子出来",
                "co_presence": "和室友周祺一起",
                "physical_feel": "刚吃饱暖和",
                "physical_friction": "",
                "event": {
                    "causal_weight": "ambient",
                    "summary": "午饭和周祺在食堂听见隔壁把荣国府当现代大厂绩效复盘，边吃边偷笑。",
                    "unknown_boundary": "",
                    "involved_npcs": ["npc:zhouqi"],
                    "irreversible": False,
                },
                "semantic_takeaway": {
                    "takeaway": "把荣国府当成现代大厂复盘绩效和内卷，越想越滑稽还挺贴切",
                    "origin_hint": "之前在食堂听人扯淡",
                },
            }
        ]
    )
    we = WorldEngine(cfg, store, llm=world_llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    we.save_embodied(EmbodiedState(asleep=False, awake_hours=4.0, updated_at=t_day1 - timedelta(hours=2)))
    mind = MindCore(cfg, store, river, _ScriptedLLM())  # type: ignore[arg-type]
    rt = MindV3Runtime(cfg, store=store, memory=river, llm=world_llm, feeds=_NoopFeeds(), world=we, mind=mind, pacing_enabled=False)  # type: ignore[arg-type]

    ev = await rt.run_world_tick(now=t_day1)
    assert ev is not None and ev.causal_weight == "ambient" and ev.involved_npcs == ("npc:zhouqi",)
    # Ambient + NPC MUST NOT leak into `episodic_world` or `recent_memories_lines`!
    assert store.all_active_memories_by_kind(("episodic_world",), limit=20) == []
    assert river.recent_memories_lines(t_day1 + timedelta(minutes=10), hours=48.0) == []

    # 2. Zero keyword hiding & zero broadcast-urging tags in `render_present_world`:
    #    Earlier same-day causal event MUST NOT be evicted by 2 later ambient events!
    store.add_world_event(
        WorldEvent(
            event_id="we:morning-causal",
            occurred_at=t_day1 - timedelta(hours=2),
            causal_weight="causal",
            summary="早上导师邮件退回论文初稿要求重改二级提纲。",
            unknown_boundary="不确定周四前能不能改完。",
        )
    )
    store.add_world_event(
        WorldEvent(
            event_id="we:afternoon-amb-2",
            occurred_at=t_day1 + timedelta(minutes=30),
            causal_weight="ambient",
            summary="回宿舍路上顺手在便利店买了瓶无糖乌龙茶。",
        )
    )
    compact_no_kw = we.render_present_world(
        t_day1 + timedelta(minutes=45), compact_inbound=True, query_hint="刚买了杯热奶茶"
    )
    # Earlier causal event survived despite 2 later ambient events!
    assert "导师邮件退回论文初稿" in compact_no_kw
    # Ambient daily background stays honestly known (NO memory hiding on "吃了没" or any query!)
    # AND rendered calmly without `【私下发生·尚未向林同学提过】` broadcast-urging tag!
    assert "今日日常足迹" in compact_no_kw
    assert "荣国府" in compact_no_kw
    bg_line = [ln for ln in compact_no_kw.splitlines() if "今日日常足迹" in ln][0]
    assert "尚未向" not in bg_line

    # 3. 550+ row SQLite starvation stress test: bury Day-1 semantic_repertoire AND Day-1 life_chapter
    #    under 550 newer episodic rows (exceeding LIMIT 500)!
    await river.add_episodic(
        kind="life_chapter",
        text="十二月初定下大三学年论文方向，开始认真泡图书馆。",
        occurred_at=t_day1,
        known_by={"self"},
        embed=False,
    )
    await river.add_semantic_repertoire(
        takeaway="冬天手冷的时候捧一杯桂花拿铁最让人踏实",
        occurred_at=t_day1 + timedelta(hours=1),
        origin_hint="路过校门口咖啡店",
        embed=True,
    )
    for i in range(550):
        await river.add_episodic(
            kind="episodic_chat",
            text=f"日常闲聊噪声记录第{i}条今天吃了面条。",
            occurred_at=t_day1 + timedelta(days=1, minutes=i * 20),
            known_by={"self", "user"},
            embed=False,
        )

    t_day40 = t_day1 + timedelta(days=40)
    # Day-1 life_chapter still survives past 550 newer rows!
    ch_lines = river.recent_chapters(t_day40, limit=6)
    assert any("大三学年论文方向" in c for c in ch_lines)

    # Day-1 semantic_repertoire still recalled via BGE dense vector past 550 newer rows!
    recalled = await river.spontaneous_recall("最近在重看红楼梦里的大观园人际关系", now=t_day40)
    sem_hits = [r for r in recalled if "个人看法/梗" in r and "荣国府" in r]
    assert len(sem_hits) == 1
    assert "模糊印象：之前在食堂听人扯淡" in sem_hits[0]
    assert "平时直接当自己想法随口聊" not in sem_hits[0]  # SOP tail removed!
    assert "较久远模糊印象" not in sem_hits[0]  # Semantic repertoire never [:48]-truncated!

    # 4. Real BGE dense cosine (>=0.78) TTT Schema Updating with ZERO shared CJK bigrams
    #    (even when old schema is buried past 550 episodic rows!) + negative control untouched!
    await river.add_semantic_repertoire(
        takeaway="贾府那套人情算计像极了职场KPI内斗，看着热闹其实处处提防",
        occurred_at=t_day40,
        origin_hint="",  # Should inherit old origin_hint via dense match!
        embed=True,
    )
    active_sems = store.all_active_memories_by_kind(("semantic_repertoire",), limit=50)
    assert len(active_sems) == 2  # Old 荣国府 superseded by 贾府; orthogonal 桂花拿铁 untouched!
    texts = [m.text for m in active_sems]
    assert any("贾府那套人情算计" in t and "之前在食堂听人扯淡" in t for t in texts)
    assert any("桂花拿铁" in t for t in texts)
    assert all("荣国府" not in t for t in texts)

    # 5. Intentional stance-flip TTT Schema Updating via explicit `replaces_keyword` (even when BGE cosine
    #    between opposing stances is only ~0.65 < 0.74!) AND `[语料沉淀]` 3-part pipe parsing!
    await river.add_semantic_repertoire(
        takeaway="总觉得自己社交电量极低，只要跟不太熟的人凑一块聊天就会莫名紧绷耗电",
        occurred_at=t_day1 + timedelta(hours=2),
        origin_hint="大二社团聚餐体感",
        embed=False,
    )
    act_rep, ok_rep = parse_plain_tag_action(
        "<想>今晚跟不太熟的同学慢慢吃面居然没觉得累。</想>\n"
        "[语料沉淀] 跟不用端着演戏的人慢慢聊天其实没那么耗电｜夜宵面馆｜社交电量",
        "",
    )
    assert ok_rep and act_rep.raw["semantic_takeaway"]["replaces"] == "社交电量"
    await river.add_semantic_repertoire(
        takeaway=act_rep.raw["semantic_takeaway"]["takeaway"],
        occurred_at=t_day40,
        origin_hint=act_rep.raw["semantic_takeaway"]["origin_hint"],
        replaces_keyword=act_rep.raw["semantic_takeaway"]["replaces"],
        embed=False,
    )
    sems_after_flip = [m.text for m in store.all_active_memories_by_kind(("semantic_repertoire",), limit=50)]
    assert any("不用端着演戏的人" in t for t in sems_after_flip)
    assert all("社交电量极低" not in t for t in sems_after_flip)

    # 6. Bookkeeper `bookkeep_turns` persists `semantic_takeaway` cleanly
    bk_llm = _ScriptedLLM(
        json_replies=[
            {
                "notebook_update": {},
                "life_intention": None,
                "aftermath_seconds": None,
                "semantic_takeaway": {
                    "takeaway": "挑老书店就看老板肯不肯让你站着翻半小时不催人",
                    "origin_hint": "聊旧书店逛法时冒出的想法",
                },
            }
        ]
    )
    mind_bk = MindCore(cfg, store, river, bk_llm)  # type: ignore[arg-type]
    await mind_bk.bookkeep_turns(
        [
            {
                "at": t_day40.isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "你怎么挑独立书店的",
                "inner_thought": "其实最怕店员一直盯着我看书",
                "self_messages": ["我就看老板让不让我站着白翻半小时"],
            }
        ]
    )
    assert "挑老书店" in " ".join(m.text for m in store.all_active_memories_by_kind(("semantic_repertoire",), limit=20))
    # Verify bookkeeper prompt also saw existing semantic repertoire for fusion awareness!
    assert "贾府那套人情算计" in bk_llm.calls[0]["user_prompt"]
    store.close()


@pytest.mark.asyncio
async def test_6d_resonance_negative_control_affect_ablation_negation_and_private_organic_routing(
    tmp_path: Path,
) -> None:
    """Tests affect negation guard, Step 2b negative control ('中午吃了红烧肉' MUST return []),
    affect ablation, equal-treatment `detect_organic_resonance`, and private-memory routing to
    `solitary_reflect` (0 QQ messages!).
    """
    # 1. Negation guard in `infer_active_affect_dims` using REAL `_AFFECT_DIM_TEXT_MARKERS` words
    assert infer_active_affect_dims("刚睡醒不委屈了，没那么紧张，也不再难过和烦躁") == ()
    assert infer_active_affect_dims("虽然不委屈，但还是有点烦躁") == ("anger",)
    assert "hurt" in infer_active_affect_dims("心里有点发闷委屈", "")
    assert {"sadness", "anxiety"}.issubset(set(infer_active_affect_dims("心里有点难过又紧绷紧张", "")))

    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    now = _cst(2026, 12, 10, 20, 0)

    # 3 ultra-dramatic private self-reflections packed with intrinsic 6D tokens ("起初/后来/吃亏/憋闷/惦记/既...又")
    # PLUS 1 lower-score plain private memory matching a distinct live topic (tests non-starvation past ranked_u[:2]!)
    for d_i in range(3):
        await river.add_episodic(
            kind="episodic_self",
            text=f"起初以为自己不在意社团甩锅#{d_i}，后来吃了闷亏才发现心里一直委屈憋闷，既怕显得小气又惦记着没翻篇。",
            occurred_at=now - timedelta(days=5 + d_i),
            known_by={"self"},
            embed=False,
        )
    await river.add_episodic(
        kind="episodic_self",
        text="在嘉兴老街书店阁楼整理旧诗集时顺手翻到一张老船票，心里一直有点掂量以后回去怎么办。",
        occurred_at=now - timedelta(days=4),
        known_by={"self"},
        embed=False,
    )

    # 2. Negative control: completely unrelated calm query + empty affect dims MUST NOT fire Step 2b!
    unrelated = await river.spontaneous_recall(
        "中午在食堂吃了红烧肉和青菜味道不错",
        now=now,
        active_affect_dims=(),
        top_k_prehistory=0,
    )
    assert unrelated == []

    # 2b. Non-starvation check: 3 higher-score non-live-cue dramatic diaries MUST NOT starve a legitimate
    #     lower-score live-cue hit on "嘉兴老街书店阁楼"!
    non_starved = await river.spontaneous_recall(
        "最近整理嘉兴老街书店阁楼的老物件",
        now=now,
        active_affect_dims=(),
        top_k_prehistory=0,
        top_k_episodic=0,
        top_k_semantic=0,
    )
    assert any("老船票" in r for r in non_starved)
    assert all("社团甩锅" not in r for r in non_starved)

    # 3. Affect ablation: SAME unrelated query WITH active hurt affect DOES resonate with private memory!
    with_affect = await river.spontaneous_recall(
        "中午在食堂吃了红烧肉和青菜味道不错",
        now=now,
        active_affect_dims=("hurt",),
        top_k_prehistory=0,
    )
    assert any("社团甩锅" in r for r in with_affect)

    # 4. Equal-treatment `detect_organic_resonance` scans private `semantic_repertoire` / `episodic_self`
    #    AND `run_organic_triggers` routes `private_memory` to `solitary_reflect` (ZERO QQ messages!).
    await river.add_semantic_repertoire(
        takeaway="逛旧书店淘古籍线装本时最怕碰到纸页受潮发脆",
        occurred_at=now - timedelta(days=6),
        origin_hint="在嘉兴老街翻箱子",
        embed=False,
    )
    spark = river.detect_organic_resonance(
        "[豆瓣] 冬季逛旧书店淘古籍线装本防潮保存指南",
        now=now,
        allow_6d_ccrt=False,
    )
    assert spark is not None and spark["source"] == "private_memory"

    sol_llm = _ScriptedLLM(text_replies=["<想>刷到古籍防潮正好想起家里老街那批旧书，回头提醒下爸爸。</想>"])
    we = WorldEngine(cfg, store, llm=sol_llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    we.save_embodied(EmbodiedState(asleep=False, awake_hours=6.0, updated_at=now))
    we.set_passive_feed(["[豆瓣] 冬季逛旧书店淘古籍线装本防潮保存指南"])
    mind = MindCore(cfg, store, river, sol_llm)  # type: ignore[arg-type]
    rt = MindV3Runtime(cfg, store=store, memory=river, llm=sol_llm, feeds=_NoopFeeds(), world=we, mind=mind, pacing_enabled=False)  # type: ignore[arg-type]
    # Add a prior user msg so cold-start doesn't mask routing behavior
    store.add_message(ChatMessage(id=None, speaker="user", text="嗨", at=now - timedelta(hours=3)))
    trig = await rt.run_organic_triggers(now=now)
    assert trig == "solitary_reflection"
    assert sol_llm.calls[-1]["purpose"] == "mind_v3_solitary_reflection"
    assert len([m for m in store.recent_messages(limit=10) if m.speaker == "self"]) == 0
    store.close()


@pytest.mark.asyncio
async def test_multicue_recall_with_real_world_block_low_info_gate_15m_window_and_no_0s_self_echo(
    tmp_path: Path,
) -> None:
    """Feeds REAL `WorldEngine.render_present_world` output into `_build_sensory_prompt` &
    `_build_multicue_recall_query`, plus proves cold-start solo `solitary_reflect` runs WITHOUT
    0-second `semantic_takeaway` self-echo.
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = _StubDenseMemoryRiver(cfg, store, {"红楼梦": [1.0, 0.0, 0.0, 0.0], "国庆": [0.0, 1.0, 0.0, 0.0]})
    we = WorldEngine(cfg, store, feeds=_NoopFeeds())  # type: ignore[arg-type]
    mind = MindCore(cfg, store, river, _ScriptedLLM())  # type: ignore[arg-type]

    t_day1 = _cst(2026, 9, 20, 14, 0)
    await river.add_semantic_repertoire(
        takeaway="红楼梦的大观园账本拿现代公司治理来看全是荒诞商战梗",
        occurred_at=t_day1,
        origin_hint="文学史课上走神想到的",
        embed=True,
    )

    # 1. REAL world_block (contains `当前人生阶段：21 岁｜...` on line 2!) + standalone "嗯":
    #    MUST stay gated by `_LOW_INFO_RE` -> 0 BGE calls, empty recall!
    t_oct1 = _cst(2026, 10, 1, 10, 0)  # National Day holiday cue in real world_block!
    we.save_embodied(EmbodiedState(asleep=False, awake_hours=2.0, updated_at=t_oct1))
    real_world = we.render_present_world(t_oct1, compact_inbound=True, query_hint="嗯")
    assert "当前人生阶段：" in real_world
    assert "- 当前正值国庆长假" in real_world

    river.embed_calls.clear()
    q_filler = mind._build_multicue_recall_query(
        query_hint="嗯",
        recent_qq_texts=[],
        world_block=real_world,
        is_inbound=True,
        recent_qq_messages=[],
        now_cst=t_oct1,
    )
    assert q_filler == "嗯"
    assert "当前人生阶段" not in q_filler
    res_filler = await river.spontaneous_recall(q_filler, now=t_oct1)
    assert res_filler == [] and river.embed_calls == []

    # 2. Stale 3-day-old chat MUST NOT contaminate today's "早安"!
    stale_msg = ChatMessage(
        id=1,
        speaker="user",
        text="红楼梦大观园那个商战梗你记得吗",
        at=t_oct1 - timedelta(days=3),
    )
    q_stale = mind._build_multicue_recall_query(
        query_hint="早安",
        recent_qq_texts=[stale_msg.text],
        world_block=real_world,
        is_inbound=True,
        recent_qq_messages=[stale_msg],
        now_cst=t_oct1,
    )
    assert "红楼梦" not in q_stale and "当前人生阶段" not in q_stale

    # 3. Fresh <=15m substantive chat + brief reaction "笑死" -> DOES inherit topic AND extracts
    #    real holiday cue (`今天是国庆节`, NOT blocked by `当前人生阶段`!), AND multi-bubble burst doesn't duplicate!
    fresh_msg = ChatMessage(
        id=2,
        speaker="user",
        text="红楼梦大观园那个商战梗越想越好笑",
        at=t_oct1 - timedelta(minutes=4),
    )
    store.add_message(fresh_msg)
    sensory = await mind._build_sensory_prompt(
        now_cst=t_oct1,
        wakeup_kind="inbound_qq",
        world_block=real_world,
        qq_feed_block="",
        query_hint="笑死",
    )
    assert "荒诞商战梗" in sensory
    q_holiday = mind._build_multicue_recall_query(
        query_hint="笑死",
        recent_qq_texts=[fresh_msg.text],
        world_block=real_world,
        is_inbound=True,
        recent_qq_messages=[fresh_msg],
        now_cst=t_oct1,
    )
    assert "当前正值国庆长假" in q_holiday and "当前人生阶段" not in q_holiday

    # Multi-bubble burst: lines already inside `query_hint` must NOT be duplicated!
    burst_b1 = ChatMessage(id=3, speaker="user", text="刚刚看完红楼梦片段", at=t_oct1 - timedelta(seconds=20))
    q_burst = mind._build_multicue_recall_query(
        query_hint="刚刚看完红楼梦片段\n觉得大观园写得真绝",
        recent_qq_texts=[burst_b1.text],
        world_block=real_world,
        is_inbound=True,
        recent_qq_messages=[burst_b1],
        now_cst=t_oct1,
    )
    assert q_burst.count("刚刚看完红楼梦片段") == 1

    # 3b. Self-spoken recent `recalled` dedup + origin whisper + factual cadence mirror:
    #     Once she ALREADY told the Red Chamber joke 2m ago (without mentioning the origin),
    #     the next turn MUST NOT re-flash the whole joke body, ONLY whisper the faint origin!
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="红楼梦的大观园账本拿现代公司治理来看全是荒诞商战梗，你最近也在重看吗？",
            at=t_oct1 + timedelta(minutes=1),
        )
    )
    sensory_followup = await mind._build_sensory_prompt(
        now_cst=t_oct1 + timedelta(minutes=3),
        wakeup_kind="inbound_qq",
        world_block=real_world,
        qq_feed_block="",
        query_hint="哈哈你自己想出来的还是哪听的",
    )
    assert "[脑海里一直留着的个人看法/梗]" not in sensory_followup
    assert "文学史课上走神想到的" in sensory_followup

    # Natural follow-up questions must NOT trip a hard legacy question-regex brake!
    assert "顺手反问" not in (mind._measure_self_repetition_cue(now=t_oct1 + timedelta(minutes=3)) or "")
    store.add_message(ChatMessage(id=None, speaker="user", text="对啊重看呢", at=t_oct1 + timedelta(minutes=4)))
    store.add_message(ChatMessage(id=None, speaker="self", text="哈哈挺有意思的，你看到第几回了？", at=t_oct1 + timedelta(minutes=5)))
    mirror_q2 = mind._measure_self_repetition_cue(now=t_oct1 + timedelta(minutes=6)) or ""
    assert mirror_q2 == ""

    # 4. Cold-start solo `run_world_tick` torture test:
    #    - Uses REAL dense vectors to prove third-person `world_sem` does NOT prematurely supersede the
    #      old Day-10 schema before first-person `solitary_reflect` sees it (and zero 0s self-echo!).
    #    - Even when cold-start `solitary_reflect` emits `[主潮]` + `[想找他]` + `[挂念]`, ALL QQ paths
    #      (`solitary_spillover`, 23:30 `circadian_winddown`, passive-feed `lingering_thought`, 24h silence)
    #      stay 100% locked at ZERO QQ messages!
    store_cold = MindV3Store(tmp_path / "cold_echo.sqlite")
    river_cold = _StubDenseMemoryRiver(
        cfg,
        store_cold,
        {
            "独处": [0.97, 0.24, 0.0, 0.0],
            "合拍": [0.96, 0.28, 0.0, 0.0],  # cos ≈ 0.999 with 独处!
            "充电": [0.95, 0.31, 0.0, 0.0],
        },
    )
    t_cold = _cst(2026, 12, 5, 16, 0)
    # Seed an OLD Day-10 schema on the same dense topic
    await river_cold.add_semantic_repertoire(
        takeaway="总以为独处久了才充电，真遇上合拍的人好像也没那么耗电",
        occurred_at=t_cold - timedelta(days=10),
        origin_hint="大二期末的体会",
        embed=True,
    )
    cold_llm = _ScriptedLLM(
        json_replies=[
            {
                "location": "华师大草坪长椅",
                "current_activity": "和学姐苏汀聊完天坐着吹风",
                "co_presence": "刚和苏汀告别",
                "physical_feel": "松快",
                "physical_friction": "",
                "event": {
                    "causal_weight": "causal",
                    "summary": "和学姐苏汀聊了一下午独处与社交耗电，顺带聊起嘉兴书店房租续签的压力。",
                    "unknown_boundary": "",
                    "involved_npcs": ["npc:suting"],
                    "irreversible": False,
                },
                "semantic_takeaway": {
                    "takeaway": "独处充电之外其实合拍深聊也能把电充回来，今天刚冒出来的鲜热新念头",
                    "origin_hint": "刚和苏汀聊完",
                },
            }
        ],
        text_replies=[
            "<想>原来合拍的人聊天真的不耗电，反倒比一个人硬撑松快；不过嘉兴书店房租续签还是有点压心口。</想>\n"
            "[主潮] 心里压着嘉兴书店房租续签这根弦，略微发闷\n"
            "[挂念] 惦记着嘉兴老街书店年底房租续签能不能谈妥\n"
            "[想找他] 好想随口跟林同学吐槽一下书店房租的事\n"
            "[语料沉淀] 真正耗电的不是社交本身而是端着迎合，合拍的慢聊反而像充电｜和苏汀聊天后的领悟",
            "<想>刷到老街书店房租新闻又顺手想了下家里，继续自己安静消化。</想>\n"
            "[想找他] 又想跟他提一句房租的事",
        ],
    )
    we_cold = WorldEngine(cfg, store_cold, llm=cold_llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    we_cold.save_embodied(EmbodiedState(asleep=False, awake_hours=6.0, updated_at=t_cold - timedelta(hours=2)))
    mind_cold = MindCore(cfg, store_cold, river_cold, cold_llm)  # type: ignore[arg-type]
    rt_cold = MindV3Runtime(
        cfg,
        store=store_cold,
        memory=river_cold,
        llm=cold_llm,
        feeds=_NoopFeeds(),
        world=we_cold,
        mind=mind_cold,
        pacing_enabled=False,
    )  # type: ignore[arg-type]

    ev_cold = await rt_cold.run_world_tick(now=t_cold)
    assert ev_cold is not None
    # Cold-start DID run private `solitary_reflect` AND persisted `dominant_tide` + `lingering_thoughts`
    # while keeping QQ 100% silent (private `dominant_tide` MUST NOT breach cold-start spillover lock!)
    sol_calls = [c for c in cold_llm.calls if c["purpose"] == "mind_v3_solitary_reflection"]
    assert len(sol_calls) == 1
    assert store_cold.recent_messages(limit=10) == []
    assert store_cold.load_notebook().dominant_tide  # Private dominant_tide WAS written!
    assert store_cold.load_notebook().lingering_thoughts  # Private lingering thought WAS written!
    # Old Day-10 schema STILL recalled into solitary_reflect (NOT prematurely superseded by world_sem!),
    # and 0-second-old brand-new `world_sem` NOT self-echoed!
    assert "总以为独处久了才充电" in sol_calls[0]["user_prompt"]
    assert "今天刚冒出来的鲜热新念头" not in sol_calls[0]["user_prompt"]
    # And the `[语料沉淀]` tag from solitary_reflect fused & superseded the old schema cleanly!
    final_sems = store_cold.all_active_memories_by_kind(("semantic_repertoire",), limit=20)
    assert len(final_sems) == 1 and "真正耗电的不是社交本身" in final_sems[0].text

    # Subsequent cold-start triggers EVEN WITH active private `dominant_tide` & `lingering_thoughts`:
    # A) Passive feed hitting her private `[挂念]` MUST route to private `solitary_reflection`, NEVER QQ!
    t_feed = t_cold + timedelta(hours=2)
    we_cold.set_passive_feed(["[财经] 嘉兴老街书店年底房租续签与客流变化观察"])
    trig_cold_feed = await rt_cold.run_organic_triggers(now=t_feed)
    assert trig_cold_feed == "solitary_reflection"
    assert store_cold.recent_messages(limit=10) == []

    # B) Late-night 23:30 `circadian_winddown` EVEN WITH active private `dominant_tide` MUST NOT send QQ!
    t_night = _cst(2026, 12, 5, 23, 30)
    we_cold.save_embodied(EmbodiedState(asleep=False, awake_hours=16.5, updated_at=t_night))
    trig_cold_night = await rt_cold.run_organic_triggers(now=t_night)
    assert trig_cold_night != "circadian_winddown"
    assert store_cold.recent_messages(limit=10) == []

    # C) 24h prolonged silence EVEN WITH active private `dominant_tide` + `lingering_thoughts` -> 0 QQ!
    t_sil = t_cold + timedelta(hours=24)
    we_cold.save_embodied(EmbodiedState(asleep=False, awake_hours=6.0, updated_at=t_sil))
    trig_cold_sil = await rt_cold.run_organic_triggers(now=t_sil)
    assert trig_cold_sil not in {"spontaneous_resonance", "quiet_rumination"}
    assert store_cold.recent_messages(limit=10) == []

    store.close()
    store_cold.close()


@pytest.mark.asyncio
async def test_rime_shame_secrecy_multi_day_delayed_echo_and_queue_isolation(tmp_path: Path) -> None:
    """Rimé SSE 1-3 day delayed digestion/sharing parser + per-source echo queue isolation."""
    # 1. Verify multi-day Chinese/Arabic delay parsing (up to 3 days = 4320 min, NOT clamped at 720m!)
    act_2d, ok_2d = parse_plain_tag_action(
        "<想>课堂念错典故太丢脸了，今天绝对不想提，等过两天缓过来再当笑话讲。</想>\n"
        "[还没放下] 两天后｜等丢脸劲儿过去再看要不要自嘲提一下",
        "",
    )
    assert ok_2d and act_2d.raw.get("solitary_revisit_minutes") == 2880

    act_3d, _ = parse_plain_tag_action("<想>先憋三天。</想>\n[还没放下] 3天后｜缓一缓", "")
    assert act_3d.raw.get("solitary_revisit_minutes") == 4320

    act_ht, _ = parse_plain_tag_action("<想>后天再说。</想>\n[还没放下] 后天｜回味下", "")
    assert act_ht.raw.get("solitary_revisit_minutes") == 2880

    act_2h, _ = parse_plain_tag_action("<想>过两小时再想。</想>\n[还没放下] 2小时｜先冷静下", "")
    assert act_2h.raw.get("solitary_revisit_minutes") == 120

    act_mw, _ = parse_plain_tag_action("<想>明晚再琢磨。</想>\n[还没放下] 明晚｜缓一晚", "")
    assert act_mw.raw.get("solitary_revisit_minutes") == 1440

    act_clock, _ = parse_plain_tag_action("<想>睡前再想。</想>\n[还没放下] 今晚10点睡前｜再回味下", "")
    assert act_clock.raw.get("solitary_revisit_minutes") == 180  # Clock hour "10点" NOT misparsed as 10m!

    # 2. End-to-end queue isolation: 48h `self_echo` MUST survive an intervening 25m `chat_aftermath`
    #    and fire cleanly 48 hours later via `run_organic_triggers()`!
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    t0 = _cst(2026, 12, 10, 15, 0)
    llm = _ScriptedLLM(
        text_replies=[
            "<想>刚才讨论课把典故出处念错了，脸烫得不行，今天不想跟任何人提。</想>\n"
            "[还没放下] 两天后｜等窘迫劲儿过去再回味一下课堂念错典故那事",
            "<想>刚才聊完天心里暖了点，先洗把脸休息会儿。</想>",
            "<想>隔了两天回头看课堂念错典故其实挺好笑的，没当时那么尴尬了。</想>",
        ]
    )
    we = WorldEngine(cfg, store, llm=llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    we.save_embodied(EmbodiedState(asleep=False, awake_hours=6.0, updated_at=t0))
    mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
    rt = MindV3Runtime(cfg, store=store, memory=river, llm=llm, feeds=_NoopFeeds(), world=we, mind=mind, pacing_enabled=False)  # type: ignore[arg-type]

    # Step A: Private shame reflection schedules 48h `self_echo`
    ref1 = await rt.run_solitary_reflection(now=t0, force=True, reason_hint="讨论课念错典故有点发虚")
    assert ref1 is not None and ref1["revisit_minutes"] == 2880

    # Step B: 30m later, an inbound chat aftermath schedules a 25m `chat_aftermath` echo
    rt.schedule_solitary_echo(
        source="chat_aftermath",
        due_at=t0 + timedelta(minutes=55),
        note="刚才那段聊天放下手机后的余味：聊得挺开心",
        token="chat_aftermath:1",
        now=t0 + timedelta(minutes=30),
    )

    # Step C: At +60m, `chat_aftermath` fires and clears ONLY itself; 48h `self_echo` stays intact!
    trig_after = await rt.run_organic_triggers(now=t0 + timedelta(minutes=60))
    assert trig_after == "solitary_reflection"
    remaining = rt._load_pending_solitary_echoes()
    assert len(remaining) == 1 and remaining[0]["source"] == "self_echo"

    # Step D: At +48h + 5m, `run_organic_triggers()` fires the surviving 48h delayed `self_echo`!
    t_48h = t0 + timedelta(hours=48, minutes=5)
    we.save_embodied(EmbodiedState(asleep=False, awake_hours=6.0, updated_at=t_48h))
    trig_48h = await rt.run_organic_triggers(now=t_48h)
    assert trig_48h == "solitary_reflection"
    assert "课堂念错典故" in llm.calls[-1]["user_prompt"]
    assert rt._load_pending_solitary_echoes() == []

    # 3. Legacy single-dict `solitary_pending_echo` compatibility + sleep-overdue multi-day Rimé survival:
    #    A 48h `self_echo` that came due at 02:00 while asleep (6h overdue at 08:00) MUST survive an 08:00 `chat_aftermath`!
    t_sched_old = _cst(2026, 12, 13, 2, 0)
    t_due_sleep = t_sched_old + timedelta(hours=48)  # 2026-12-15 02:00 (asleep!)
    t_morning_chat = t_due_sleep + timedelta(hours=6)  # 2026-12-15 08:00
    store.save_kv(
        "solitary_pending_echo",
        {
            "source": "self_echo",
            "due_at": t_due_sleep.isoformat(),
            "note": "睡过头的48小时延迟回味",
            "token": "self_echo:legacy",
            "scheduled_at": t_sched_old.isoformat(),
        },
        at=t_sched_old,
    )
    loaded_legacy = rt._load_pending_solitary_echoes()
    assert len(loaded_legacy) == 1 and loaded_legacy[0]["token"] == "self_echo:legacy"
    rt.schedule_solitary_echo(
        source="chat_aftermath",
        due_at=t_morning_chat + timedelta(minutes=25),
        note="早安聊天余味",
        token="chat_aftermath:morning",
        now=t_morning_chat,
    )
    kept_sources = {it["source"] for it in rt._load_pending_solitary_echoes()}
    assert kept_sources == {"self_echo", "chat_aftermath"}
    store.close()


@pytest.mark.asyncio
async def test_two_tier_prefix_slow_cycle_guard_balanced_truncation_openrouter_cache_and_e2e_triggers(
    tmp_path: Path,
) -> None:
    """Verifies:
    1. Dead `VOICE_RHYTHM_POOL` removed.
    2. Oversized 4-section Tier 1 <= 950 chars, ZERO section starvation (all 4 headers + items present),
       ZERO orphaned headers!
    3. 24h active chat MUST NOT recompile Tier 1 (KV Cache + TESSERA protection!).
    4. Real multi-turn `mind.think()` + `mind.solitary_reflect()` send strictly byte-identical
       `system_prompt` starting with immutable Tier-0 `static_prefix`.
    5. OpenRouter payload splits Tier 0 and Tier 1 into 2 independent ephemeral cache breakpoints.
    6. Cold-start `circadian_winddown` stays private (0 QQ calls) in `run_organic_triggers()`.
    """
    assert not hasattr(living_lexicon, "VOICE_RHYTHM_POOL")

    # 1. Balanced 4-section truncation with ZERO starvation & ZERO orphaned headers
    oversized = {
        "post20_chapters": [f"2026年{m}月：" + ("这是一段很长很长的阶段总结记录" * 5) for m in range(1, 8)],
        "active_strivings": [f"奔头{i}：" + ("正在认真推进的自我实验方向" * 5) for i in range(1, 5)],
        "evolving_traits_and_tastes": [f"变化{i}：" + ("被经历雕刻出的品味和习惯" * 5) for i in range(1, 8)],
        "key_life_ties": [f"关系{i}：" + ("身边重要人的近阶段关系底色" * 5) for i in range(1, 6)],
    }
    rendered = render_evolving_chronicle(oversized)
    assert rendered.startswith("【二十岁之后的续写与当下成长")
    assert len(rendered) <= MAX_EVOLVING_CHRONICLE_CHARS
    expected_headers = (
        "近期走过的人生阶段章节：",
        "此刻往前走的个人奔头与小实验：",
        "近来被真实经历雕刻出的新看法、品味与习惯：",
        "身边重要人的近阶段真实关系底色：",
    )
    lines = rendered.splitlines()
    for hdr in expected_headers:
        assert hdr in lines, f"Section starved out: {hdr}"
        hdr_idx = lines.index(hdr)
        assert hdr_idx + 1 < len(lines) and lines[hdr_idx + 1].startswith("- "), (
            f"Orphaned header without item: {hdr}"
        )
    assert not lines[-1].endswith("：")

    # 2. 24h active chat MUST NOT rewrite Tier 1 even if LLM tries to return a new chronicle!
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    t_init = _cst(2026, 12, 1, 10, 0)
    initial_ec = {
        "post20_chapters": ["2026年12月：初始阶段章节记录。"],
        "active_strivings": ["练好短评写作手感"],
        "evolving_traits_and_tastes": ["看书慢下来做批注"],
        "key_life_ties": ["父母：书店经营安稳"],
        "updated_at": t_init.isoformat(),
        "bio_stage": "大三上学期",
    }
    store.save_kv(EVOLVING_CHRONICLE_KV_KEY, initial_ec, at=t_init)

    llm = _ScriptedLLM(
        json_replies=[
            {
                # Adversarial LLM attempts to overwrite Tier 1 after only 36h of active chat!
                "evolving_chronicle": {
                    "post20_chapters": ["2026年12月：不该被24小时高频聊天改写！"],
                    "active_strivings": ["不该覆盖"],
                    "evolving_traits_and_tastes": ["不该覆盖"],
                    "key_life_ties": ["不该覆盖"],
                },
                "semantic_repertoire_updates": [],
                "stable_portrait": ["他回复很有耐心"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
                "dominant_tide": None,
                "relational_feel": None,
                "chapter_memory": None,
                "chapter_known_by_user": False,
            }
        ],
        text_replies=[
            "<想>随便回一句。</想>\n<说>哈哈今天风挺大的</说>",
            "<想>再接一句。</想>\n<说>刚从图书馆出来</说>",
            "<想>独处走神两秒。</想>",
        ],
    )
    mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
    t0_bytes = mind.static_prefix
    t01_before = mind.effective_system_prompt
    assert t01_before.startswith(t0_bytes)

    # Seed 16 messages (8 user + 8 self) over 36h -> triggers active_chat_cycle regular consolidation
    for i in range(8):
        store.add_message(ChatMessage(id=None, speaker="user", text=f"聊天的第{i}句话题", at=t_init + timedelta(hours=i * 4)))
        store.add_message(ChatMessage(id=None, speaker="self", text=f"回复的第{i}句内容", at=t_init + timedelta(hours=i * 4 + 1)))

    ran_24h = await mind.consolidate_long_term_memory(now=t_init + timedelta(hours=36), force=False)
    assert ran_24h is True
    assert "他回复很有耐心" in mind.notebook.stable_portrait  # Regular consolidation succeeded
    assert "evolving_chronicle` 必须填 null" in llm.calls[0]["user_prompt"]
    assert mind.effective_system_prompt == t01_before  # Tier 1 strictly untouched (KV cache preserved!)
    assert "不该被24小时高频聊天改写" not in mind.evolving_chronicle_block

    # 3. Real multi-turn `think()` x2 + `solitary_reflect()` send 100% byte-identical system_prompt!
    t_turn = t_init + timedelta(hours=37)
    await mind.think(
        now=t_turn,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="今天风大吗",
    )
    await mind.think(
        now=t_turn + timedelta(minutes=3),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="刚从哪回来",
    )
    await mind.solitary_reflect(now=t_turn + timedelta(hours=1), world_block="", reason_hint="吹风发呆")
    text_sys_prompts = [c["system_prompt"] for c in llm.calls if c["mode"] == "text"]
    assert len(text_sys_prompts) == 3
    assert text_sys_prompts[0] == text_sys_prompts[1] == text_sys_prompts[2] == t01_before
    assert mind.static_prefix == t0_bytes

    # 4. OpenRouter payload splits Tier 0 and Tier 1 into 2 independent ephemeral cache breakpoints!
    or_payload = build_openrouter_payload(
        model="google/gemini-3.5-flash-lite",
        system_prompt=mind.effective_system_prompt,
        user_prompt="你好",
        temperature=0.7,
        enable_prompt_cache=True,
    )
    sys_blocks = or_payload["messages"][0]["content"]
    assert isinstance(sys_blocks, list) and len(sys_blocks) == 2
    assert sys_blocks[0]["text"] == t0_bytes
    assert sys_blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "【二十岁之后的续写与当下成长" in sys_blocks[1]["text"]
    assert sys_blocks[1]["cache_control"] == {"type": "ephemeral"}

    # 5. Brand-new empty DB under continuous daily active chat MUST NOT deadlock first Tier-1 compile!
    #    Day 0 -> Day 1.5 (locked) -> Day 4.0 (locked) -> Day 7.5 (FIRST Tier-1 compile SUCCEEDS and sees
    #    Day-1 causal world event!) -> Day 9.0 (re-locked for another 7d!)
    store_life = MindV3Store(tmp_path / "daily_chat_tier1_lifecycle.sqlite")
    river_life = MemoryRiver(cfg, store_life)
    t_d0 = _cst(2026, 10, 10, 10, 0)  # Mid-semester (zero calendar stage transition for 70+ days!)
    store_life.add_world_event(
        WorldEvent(
            event_id="we:d1-causal-essay",
            occurred_at=t_d0 + timedelta(days=1),
            causal_weight="causal",
            summary="导师在课堂上当众肯定了我的红楼梦批注读书报告。",
        )
    )
    life_llm = _ScriptedLLM(
        json_replies=[
            # Day 1.5: adversarial attempt to write Tier 1 early (must be blocked!)
            {
                "evolving_chronicle": {"post20_chapters": ["Day1.5不该写入"]},
                "stable_portrait": ["Day1.5画像"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
            # Day 4.0: adversarial attempt to write Tier 1 early (must still be blocked!)
            {
                "evolving_chronicle": {"post20_chapters": ["Day4.0不该写入"]},
                "stable_portrait": ["Day4.0画像"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
            # Day 7.5: FIRST Tier-1 compile MUST SUCCEED!
            {
                "evolving_chronicle": {
                    "post20_chapters": ["2026年10月：红楼梦读书报告被导师当众肯定，写作更有底气。"],
                    "active_strivings": ["把专题短评写得更有个人棱角"],
                    "evolving_traits_and_tastes": ["越来越习惯边读经典边写批注"],
                    "key_life_ties": ["林同学：日常聊得来，节奏舒服"],
                },
                "stable_portrait": ["Day7.5画像"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
            # Day 9.0: Only 1.5d after Day 7.5 compile -> Tier 1 MUST RE-LOCK!
            {
                "evolving_chronicle": {"post20_chapters": ["Day9.0不该覆写"]},
                "stable_portrait": ["Day9.0画像"],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
        ]
    )
    mind_life = MindCore(cfg, store_life, river_life, life_llm)  # type: ignore[arg-type]

    def _seed_burst(start_dt: datetime, tag: str) -> None:
        for j in range(8):
            store_life.add_message(ChatMessage(id=None, speaker="user", text=f"{tag}用户消息{j}", at=start_dt + timedelta(hours=j * 2)))
            store_life.add_message(ChatMessage(id=None, speaker="self", text=f"{tag}回复消息{j}", at=start_dt + timedelta(hours=j * 2 + 1)))

    _seed_burst(t_d0, "d1")
    assert await mind_life.consolidate_long_term_memory(now=t_d0 + timedelta(days=1, hours=12), force=False) is True
    assert mind_life.evolving_chronicle_block == ""

    _seed_burst(t_d0 + timedelta(days=2), "d3")
    assert await mind_life.consolidate_long_term_memory(now=t_d0 + timedelta(days=4), force=False) is True
    assert mind_life.evolving_chronicle_block == ""

    _seed_burst(t_d0 + timedelta(days=5), "d6")
    assert await mind_life.consolidate_long_term_memory(now=t_d0 + timedelta(days=7, hours=12), force=False) is True
    assert "红楼梦读书报告被导师当众肯定" in mind_life.evolving_chronicle_block
    # Widened Tier-1 lookback saw Day-1's causal event even though Day-4 consolidation ran only 3.5d earlier!
    assert "导师在课堂上当众肯定了我的红楼梦批注读书报告" in life_llm.calls[2]["user_prompt"]
    t1_after_d75 = mind_life.effective_system_prompt

    _seed_burst(t_d0 + timedelta(days=8), "d8")
    assert await mind_life.consolidate_long_term_memory(now=t_d0 + timedelta(days=9), force=False) is True
    assert mind_life.effective_system_prompt == t1_after_d75
    assert "Day9.0不该覆写" not in mind_life.evolving_chronicle_block
    store_life.close()

    # 6. Cold-start `circadian_winddown` stays private (0 QQ calls) inside `run_organic_triggers()`!
    store_w = MindV3Store(tmp_path / "cold_winddown.sqlite")
    river_w = MemoryRiver(cfg, store_w)
    wind_llm = _ScriptedLLM(text_replies=["<想>不该发晚安</想>\n<说>晚安</说>"])
    we_w = WorldEngine(cfg, store_w, llm=wind_llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    t_late = _cst(2026, 12, 5, 23, 30)
    we_w.save_embodied(EmbodiedState(asleep=False, awake_hours=16.5, updated_at=t_late))
    mind_w = MindCore(cfg, store_w, river_w, wind_llm)  # type: ignore[arg-type]
    rt_w = MindV3Runtime(cfg, store=store_w, memory=river_w, llm=wind_llm, feeds=_NoopFeeds(), world=we_w, mind=mind_w, pacing_enabled=False)  # type: ignore[arg-type]
    trig_w = await rt_w.run_organic_triggers(now=t_late)
    assert trig_w is None
    assert len(wind_llm.calls) == 0

    store.close()
    store_w.close()


@pytest.mark.asyncio
async def test_deep_conversation_infrastructure_bandwidth_thread_chain_shared_reality_and_no_length_choking(
    tmp_path: Path,
) -> None:
    """Anti-lazy invariant suite for universal deep/extended human conversation upgrades:
    1. Dynamic prehistory recall bandwidth (short casual <=220 chars vs substantive/deep-chain 460 chars
       preserving the emotional climax in the second half of a 420-char 20y autobiographical memory!).
    2. 45-minute cross-flush `active_inner_thread` working memory surviving `_pending_inner_thoughts`
       clearing, deduping cleanly before flush, expiring after >45m, and resetting on sleep homeostasis.
    3. Session-chain continuity (`step_gap <= 25m`, `total_age <= 60m`) preserving earliest topic anchor
       across a 34-minute slow reflective conversation while strictly rejecting >25m disconnected gaps.
    4. Shared Reality `known_by={"self", "user"}` vs private `{"self"}` ToM across spoken/silent/private_only
       `bookkeep_turns` + solo consolidation guard + recent-self dedup on Shared Reality prefix.
    5. Removal of `3泡>=85字` length-choking mirror so high-involvement deep turns are NEVER compressed.
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    topic_vecs = {
        "老街书店": [0.98, 0.20, 0.0, 0.0],
        "房租": [0.96, 0.28, 0.0, 0.0],
        "阁楼": [0.97, 0.24, 0.0, 0.0],
    }
    river = _StubDenseMemoryRiver(cfg, store, topic_vecs)

    # 1. Dynamic prehistory recall bandwidth (casual <=220 chars vs deep water 460 chars,
    #    specifically placing the climax PAST the old 360-char hard clamp in `format_with_fading`!)
    long_prehistory_text = (
        "高中那几年嘉兴老街书店的生意已经明显淡下来了，临街一排老铺子陆陆续续换成了奶茶店、炸串摊和抓娃娃机，"
        "平时下完雨青石板上冷冷清清的，偶尔才有几个老街坊撑着伞路过进来聊两句。爸妈嘴上总说熟客还在、勉强够交水电房租和进货钱，"
        "店里那盏暖黄色吊灯每天还是照常开到晚上九点半，我也一直以为家里只是挣得比以前少点、日子还能安安稳稳往下过。"
        "放学回家我帮着理书架、擦柜台，妈妈总是笑呵呵催我上楼复习别操心店里的事，连过年前盘点库存都不肯让我搭手。"
        "冬天下湿冷小雨时老街游客稀稀拉拉的，隔壁几个铺面一年换了两三任老板，我爸却坚持把玻璃窗擦得干干净净，说老街坊路过看见灯亮着心里踏实。"
        "直到高二那年除夕晚上停电前，我端着热茶推开二楼阁楼库房门，看见爸爸一个人裹着旧棉袄蹲在纸箱堆旁边核对旧账本，"
        "冻得手指关节发红，听见我脚步声那一刻却慌忙把账本合上，笑着跟我说今年生意其实还行、让我回屋看春晚，后来我去上海读大学每次打电话都先听他声音累不累。"
    )
    assert 380 <= len(long_prehistory_text) <= 455
    assert long_prehistory_text.index("听他声音累不累") > 360
    river.prehistory.append(
        EpisodicMemory(
            mem_id="pre:bookstore-nyeve",
            kind="prehistory",
            text=long_prehistory_text,
            occurred_at=_cst(2022, 1, 31, 22, 30),
            known_by={"self"},
            embedding=[0.98, 0.20, 0.0, 0.0],
        )
    )

    llm = _ScriptedLLM(
        text_replies=[
            "<想>其实最压心口的是上个月听说老街书店房租涨了三成，但刚才才刚聊起个头，先只顺嘴提一句家里事多，看他是不是真愿意听</想>\n"
            "<说>\n嗯，最近家里书店那边确实有点事缠着\n</说>"
        ]
    )
    mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
    t0 = _cst(2026, 12, 12, 21, 0)

    # Control A: short casual inbound (9 chars < 24, calm mood, 0 prior turns) -> clipped <=220 chars!
    sensory_casual = await mind._build_sensory_prompt(
        now_cst=t0,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="老街书店今天开门吗",
    )
    assert "高中那几年嘉兴老街书店" in sensory_casual
    assert "蹲在纸箱堆旁边核对旧账本" not in sensory_casual

    # Case B: substantive deep inbound (>=24 chars) -> expands to 460 chars preserving full second-half climax!
    sensory_deep = await mind._build_sensory_prompt(
        now_cst=t0 + timedelta(minutes=2),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="你从小在嘉兴老街书店长大，家里书店这些年是不是一直扛着不少外人不知道的难处",
    )
    assert "蹲在纸箱堆旁边核对旧账本" in sensory_deep
    assert "听他声音累不累" in sensory_deep

    # 2. 45-minute cross-flush `active_inner_thread` working memory + negative controls + real runtime E2E
    t_chat = _cst(2026, 12, 13, 21, 0)
    action1, _ = await mind.think(
        now=t_chat,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="感觉你这几天好像有点累，家里没事吧",
    )
    assert "房租涨了三成" in action1.inner_thought
    # Single-slot `active_inner_thread` persisted synchronously -> appears ONLY ONCE!
    sensory_before_flush = await mind._build_sensory_prompt(
        now_cst=t_chat + timedelta(seconds=30),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="方便说说吗",
    )
    assert sensory_before_flush.count("房租涨了三成") == 1

    # Bookkeeper flush with empty `notebook_update={}` keeps the single-slot working memory intact!
    sensory_after_flush = await mind._build_sensory_prompt(
        now_cst=t_chat + timedelta(minutes=8),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="怎么了，是家里书店客流还是房租的事？不方便也没关系",
    )
    assert "近四十五分钟聊天里自己心里还没说完的私下念头" in sensory_after_flush
    assert "房租涨了三成" in sensory_after_flush

    # P0-1 & P1-2 Negative Controls (strictly non-tautological!):
    # (a) `parse_ok == False` raw meta-CoT reasoning on CONVERSATIONAL wakeups (`afterglow_w1` AND
    #     `inbound_qq` where BOTH Pass 1 and retry fail!) MUST NEVER enter `active_inner_thread`!
    # (b) Pass-1 `web_search_query` stub MUST NEVER enter `active_inner_thread`!
    # (c) Silent non-chat `circadian_wake` / `world_event` MUST NEVER pollute or evict `active_inner_thread`!
    neg_llm = _ScriptedLLM(
        text_replies=[
            ("", "根据系统提示词和输出格式要求，这里应该不写<说>块只输出内心活动"),  # afterglow_w1 parse_ok=False!
            ("", "根据系统提示词格式分析，本轮需要决定是否回复"),  # inbound_qq Pass 1 parse_ok=False!
            ("", "重试仍然只输出了系统提示词元思考而没有合法标签"),  # inbound_qq retry parse_ok2=False!
            "<想>先联网查一下嘉兴这周天气再回</想>\n[联网查] 嘉兴天气",  # Pass-1 web search stub!
            "<想>刚睡醒先去洗漱喝口热水，不发QQ</想>",  # Silent circadian_wake!
            "<想>今天图书馆三楼人好多，先去四楼找座</想>",  # Silent world_event!
        ]
    )
    mind_neg = MindCore(cfg, store, river, neg_llm)  # type: ignore[arg-type]
    await mind_neg.think(
        now=t_chat + timedelta(minutes=10),
        wakeup_kind="afterglow_w1",
        world_block="",
        qq_feed_block="",
        query_hint="刚才聊完还有点回味",
    )
    await mind_neg.think(
        now=t_chat + timedelta(minutes=10, seconds=30),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="怎么不说话了",
    )
    await mind_neg.think(
        now=t_chat + timedelta(minutes=11),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="嘉兴这周下雨吗",
    )
    await mind_neg.think(
        now=t_chat + timedelta(minutes=12),
        wakeup_kind="circadian_wake",
        world_block="",
        qq_feed_block="",
        query_hint="刚醒",
    )
    await mind_neg.think(
        now=t_chat + timedelta(minutes=13),
        wakeup_kind="world_event",
        world_block="",
        qq_feed_block="",
        query_hint="图书馆找座",
    )
    thread_after_neg = store.load_kv(ACTIVE_INNER_THREAD_KV_KEY)
    assert isinstance(thread_after_neg, list) and len(thread_after_neg) == 1
    assert "房租涨了三成" in thread_after_neg[0]["thought"]
    assert all(
        "输出格式" not in it["thought"] and "元思考" not in it["thought"] and "洗漱" not in it["thought"]
        for it in thread_after_neg
    )

    # Unlinked solitary reflection does NOT render standalone section, so single-slot thread renders cleanly once!
    dup_thought = "刚才读完那篇旧书店报道心里有点发酸，先记在心里"
    store.save_kv(
        "solitary_reflections",
        [{"at": (t_chat + timedelta(minutes=14)).isoformat(), "thought": dup_thought}],
        at=t_chat + timedelta(minutes=14),
    )
    mind.record_inner_thought_thread(dup_thought, now=t_chat + timedelta(minutes=14))
    sensory_sol_dedup = await mind._build_sensory_prompt(
        now_cst=t_chat + timedelta(minutes=16),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="你在看啥",
    )
    assert sensory_sol_dedup.count("读完那篇旧书店报道") == 1

    # Expiry past 45 minutes: MUST NOT appear at +46m!
    sensory_expired = await mind._build_sensory_prompt(
        now_cst=t_chat + timedelta(minutes=14 + 46),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="还在吗",
    )
    assert "读完那篇旧书店报道" not in sensory_expired

    # Sleep homeostasis MUST explicitly clear `active_inner_thread` even within 45m!
    mind.record_inner_thought_thread("睡前还在惦记明天要不要给家里打个视频电话", now=t_chat + timedelta(minutes=50))
    assert store.load_kv(ACTIVE_INNER_THREAD_KV_KEY)
    mind.apply_sleep_homeostasis(now=t_chat + timedelta(minutes=60), slept_well=True)
    assert store.load_kv(ACTIVE_INNER_THREAD_KV_KEY) == []
    sensory_post_sleep = await mind._build_sensory_prompt(
        now_cst=t_chat + timedelta(minutes=65),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="早安醒了吗",
    )
    assert "明天要不要给家里打个视频电话" not in sensory_post_sleep

    # End-to-end MindV3Runtime path: `handle_inbound_burst` -> `flush_bookkeeper_now` wipes
    # `_pending_inner_thoughts`, yet Turn 2 `handle_inbound_burst` 8m later STILL sees Turn 1's `<想>`!
    class _StubQQ:
        def render_sensory_feed(self, _now: datetime, *, is_inbound: bool = False) -> str:
            return ""

        async def deliver_action(self, action: Any, *, now: datetime, **_kw: Any) -> list[str]:
            for txt in action.messages:
                store_rt.add_message(ChatMessage(id=None, speaker="self", text=txt, at=now))
            return ["text"] if action.messages else []

    store_rt = MindV3Store(tmp_path / "rt_inner_thread.sqlite")
    river_rt = MemoryRiver(cfg, store_rt)
    rt_llm = _ScriptedLLM(
        text_replies=[
            "<想>其实我最在意的是下个月实习答复还没下来，先含糊提一句最近有点忙，看他会不会细问</想>\n"
            "<说>\n最近事情确实有点挤在一块\n</说>",
            "<想>他真的细问了，那顺口说说实习的事吧</想>\n<说>\n其实在等一家出版社的实习回复呢\n</说>",
        ],
        json_replies=[{"notebook_update": {}}],
    )
    we_rt = WorldEngine(cfg, store_rt, llm=rt_llm, feeds=_NoopFeeds())  # type: ignore[arg-type]
    t_rt = _cst(2026, 12, 13, 22, 0)
    we_rt.save_embodied(EmbodiedState(asleep=False, awake_hours=12.0, updated_at=t_rt))
    mind_rt = MindCore(cfg, store_rt, river_rt, rt_llm)  # type: ignore[arg-type]
    rt_e2e = MindV3Runtime(
        cfg,
        store=store_rt,
        memory=river_rt,
        llm=rt_llm,
        feeds=_NoopFeeds(),
        world=we_rt,
        mind=mind_rt,
        qq=_StubQQ(),  # type: ignore[arg-type]
        pacing_enabled=False,
    )  # type: ignore[arg-type]
    m1 = ChatMessage(id=None, speaker="user", text="你这两天是不是挺忙的", at=t_rt)
    m1.id = store_rt.add_message(m1)
    await rt_e2e.handle_inbound_burst([m1], now=t_rt)
    flushed = await rt_e2e.flush_bookkeeper_now()
    assert flushed is True
    assert bool(store_rt.load_kv(ACTIVE_INNER_THREAD_KV_KEY))  # Empty `notebook_update={}` keeps working memory!
    t_rt2 = t_rt + timedelta(minutes=8)
    m2 = ChatMessage(id=None, speaker="user", text="是学业还是实习的事呀，方便说说吗", at=t_rt2)
    m2.id = store_rt.add_message(m2)
    await rt_e2e.handle_inbound_burst([m2], now=t_rt2)
    t2_prompt = [c for c in rt_llm.calls if c["mode"] == "text"][-1]["user_prompt"]
    assert "下个月实习答复还没下来" in t2_prompt
    store_rt.close()

    # 3. Session-chain continuity (16-row multi-bubble + voice bridge over 38m, real persisted ordering)
    #    vs >25m disconnected gap (0 BGE embed calls!) vs >60m total-age cutoff!
    t_slow = _cst(2026, 12, 14, 22, 38)
    slow_msgs = [
        ChatMessage(id=1, speaker="user", text="你上次说嘉兴老街书店年底房租可能要大涨，心里是不是一直悬着", at=t_slow - timedelta(minutes=38)),
        ChatMessage(id=2, speaker="self", text="嗯，我爸嘴上硬撑着说能续下来", at=t_slow - timedelta(minutes=36)),
        ChatMessage(id=3, speaker="self", text="其实听语气我能感觉出他发虚", at=t_slow - timedelta(minutes=35)),
        ChatMessage(id=4, speaker="self", text="每次挂了电话心里都堵得慌", at=t_slow - timedelta(minutes=34)),
        ChatMessage(id=5, speaker="user", text="你妈平时不是管账的吗，她也没跟你透底？", at=t_slow - timedelta(minutes=27)),
        ChatMessage(id=6, speaker="self", text="她更不肯在电话里说难处，每次问都只说账上够用", at=t_slow - timedelta(minutes=24)),
        ChatMessage(id=7, speaker="self", text="还总反过来催我在学校别省着吃", at=t_slow - timedelta(minutes=23)),
        ChatMessage(id=8, speaker="user", text="哎，长辈报喜不报忧确实让人干着急", at=t_slow - timedelta(minutes=18), modality="voice"),
        ChatMessage(id=9, speaker="self", text="对，最难受的就是明知道不对劲又插不上手", at=t_slow - timedelta(minutes=15)),
        ChatMessage(id=10, speaker="self", text="寒假想早点回去帮忙理理库房", at=t_slow - timedelta(minutes=14)),
        ChatMessage(id=11, speaker="self", text="哪怕少跑几趟外边也比干坐着强", at=t_slow - timedelta(minutes=13)),
        ChatMessage(id=12, speaker="user", text="那你这周有再跟家里通电话吗", at=t_slow - timedelta(minutes=9)),
        ChatMessage(id=13, speaker="self", text="昨晚打了一通，还是老样子打太极", at=t_slow - timedelta(minutes=6)),
        ChatMessage(id=14, speaker="self", text="我就顺嘴问了句隔壁铺子续约没", at=t_slow - timedelta(minutes=5)),
        ChatMessage(id=15, speaker="self", text="他那边沉默了两秒才岔开话题", at=t_slow - timedelta(minutes=4)),
    ]
    # Real runtime ordering: persist all 15 prior rows PLUS the just-arrived `"那后来呢？"` (16th row!)
    for m in slow_msgs:
        store.add_message(ChatMessage(id=None, speaker=m.speaker, text=m.text, at=m.at, modality=m.modality))
    store.add_message(ChatMessage(id=None, speaker="user", text="那后来呢？", at=t_slow))

    q_slow = mind._build_multicue_recall_query(
        query_hint="那后来呢？",
        recent_qq_texts=[m.text for m in slow_msgs],
        world_block="",
        is_inbound=True,
        recent_qq_messages=slow_msgs,
        now_cst=t_slow,
    )
    # Earliest topic anchor (38m ago, 15 rows back!) AND latest turn (4m ago) BOTH preserved across voice bridge!
    assert "嘉兴老街书店年底房租" in q_slow
    assert "沉默了两秒才岔开话题" in q_slow

    # Case C of dynamic prehistory bandwidth under real 16-row multi-bubble persistence:
    # short 5-char follow-up ("那后来呢？") STILL retrieves T-38m topic AND unlocks 460-char prehistory!
    sensory_chain_followup = await mind._build_sensory_prompt(
        now_cst=t_slow,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="那后来呢？",
    )
    assert "蹲在纸箱堆旁边核对旧账本" in sensory_chain_followup
    assert "听他声音累不累" in sensory_chain_followup

    # >60m total-age cutoff even when chained in 15m steps!
    chain_70m = [
        ChatMessage(id=1, speaker="user", text="七十分钟前聊到极光摄影器材参数", at=t_slow - timedelta(minutes=70)),
        ChatMessage(id=2, speaker="self", text="五十五分钟前聊到普通校园午饭安排", at=t_slow - timedelta(minutes=55)),
        ChatMessage(id=3, speaker="user", text="四十分钟前聊到下午图书馆占座情况", at=t_slow - timedelta(minutes=40)),
        ChatMessage(id=4, speaker="self", text="二十五分钟前聊到傍晚操场散步吹风", at=t_slow - timedelta(minutes=25)),
        ChatMessage(id=5, speaker="user", text="十分钟前聊到回宿舍冲杯热桂花茶", at=t_slow - timedelta(minutes=10)),
    ]
    q_60m = mind._build_multicue_recall_query(
        query_hint="那后来呢？",
        recent_qq_texts=[m.text for m in chain_70m],
        world_block="",
        is_inbound=True,
        recent_qq_messages=chain_70m,
        now_cst=t_slow,
    )
    assert "极光摄影" not in q_60m
    assert "普通校园午饭" in q_60m

    # Negative Control: >25m disconnected gap (single message 30m ago, no bridge) MUST break chain AND make 0 BGE calls!
    disconnected = [
        ChatMessage(id=10, speaker="user", text="你上次说嘉兴老街书店年底房租可能要大涨", at=t_slow - timedelta(minutes=30))
    ]
    q_disc = mind._build_multicue_recall_query(
        query_hint="嗯",
        recent_qq_texts=[disconnected[0].text],
        world_block="",
        is_inbound=True,
        recent_qq_messages=disconnected,
        now_cst=t_slow,
    )
    assert q_disc == "嗯" and "嘉兴老街书店" not in q_disc
    river.embed_calls.clear()
    assert await river.spontaneous_recall(q_disc, now=t_slow) == []
    assert river.embed_calls == []

    # 4. Fail-closed Shared Reality `known_by={"self", "user"}` vs private `{"self"}` ToM across ALL paths
    store_sr = MindV3Store(tmp_path / "shared_reality.sqlite")
    river_sr = MemoryRiver(cfg, store_sr)
    bk_sr_llm = _ScriptedLLM(
        json_replies=[
            # Call 1: Spoken 2-way deep chat + explicit boolean `shared_with_user: True` -> `{"self", "user"}`!
            {
                "notebook_update": {},
                "semantic_takeaway": {
                    "takeaway": "小城老街书店留着的不光是卖书生意，更像街坊互相认得出彼此的一盏灯",
                    "origin_hint": "深夜聊起小城实体店时一起捋出来的想法",
                    "shared_with_user": True,
                },
            },
            # Call 2: Mixed batch `[proactive spoken world_event, SILENT inbound]` + `shared_with_user: True`
            #         -> per-turn `any_spoken_inbound == False`, MUST fail closed to `{"self"}`!
            {
                "notebook_update": {},
                "semantic_takeaway": {
                    "takeaway": "有时候别人随口一句大实话反而会照出自己一直没敢面对的胆怯",
                    "origin_hint": "心里暗自琢磨的",
                    "shared_with_user": True,
                },
            },
            # Call 3: Spoken inbound turn where LLM OMITS `shared_with_user` -> fail closed to `{"self"}`!
            {
                "notebook_update": {},
                "semantic_takeaway": {
                    "takeaway": "我其实特别怕被人当面说我家书店撑不了几年",
                    "origin_hint": "聊天时藏在心里没说出口的念头",
                },
            },
            # Call 4: Spoken inbound turn with string `"true"` (non-bool!) -> fail closed to `{"self"}`!
            {
                "notebook_update": {},
                "semantic_takeaway": {
                    "takeaway": "人累过头的时候反而会对亲近的人发脾气",
                    "origin_hint": "心里默默反思的",
                    "shared_with_user": "true",
                },
            },
            # Call 5: Solo consolidation (0 user msgs) where adversarial LLM sets `shared_with_user: True` -> gated to `{"self"}`!
            {
                "evolving_chronicle": None,
                "semantic_repertoire_updates": [
                    {
                        "takeaway": "下雨天在图书馆顶楼听雨声比戴降噪耳机更能让人静下心看书",
                        "origin_hint": "独自在图书馆待了一下午",
                        "replaces": "",
                        "shared_with_user": True,
                    }
                ],
                "stable_portrait": [],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
            # Call 6: Genuine two-way consolidation (`user_new_count > 0` & `self_new_count > 0`) + `shared_with_user: True` -> `{"self", "user"}`!
            {
                "evolving_chronicle": None,
                "semantic_repertoire_updates": [
                    {
                        "takeaway": "好电影的结尾留白比直白煽情更让人惦记很久",
                        "origin_hint": "一起聊电影结尾时对上的共鸣",
                        "replaces": "",
                        "shared_with_user": True,
                    }
                ],
                "stable_portrait": [],
                "idioculture": [],
                "self_narrative": [],
                "keep_lingering_thoughts": [],
                "keep_undercurrents": [],
                "keep_counterpart_threads": [],
            },
        ]
    )
    mind_sr = MindCore(cfg, store_sr, river_sr, bk_sr_llm)  # type: ignore[arg-type]
    t_sr = _cst(2026, 12, 15, 22, 0)

    await mind_sr.bookkeep_turns(
        [
            {
                "at": t_sr.isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "照你这么说，老街书店确实更像街坊的落脚点",
                "inner_thought": "聊着聊着好像把我自己以前模糊的感觉说清了",
                "self_messages": ["对，它留着的不光是卖书生意，更像街坊互相认得出彼此的一盏灯"],
            }
        ]
    )
    await mind_sr.bookkeep_turns(
        [
            {
                "at": (t_sr + timedelta(minutes=4)).isoformat(),
                "wakeup_kind": "world_event",
                "user_text": "",
                "inner_thought": "随口分享个校门口趣事",
                "self_messages": ["今天校门口橘猫又躺报刊亭上了"],
            },
            {
                "at": (t_sr + timedelta(minutes=5)).isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "早点睡吧别多想",
                "inner_thought": "其实别人随口一句大实话反而照出我一直没敢面对的胆怯",
                "self_messages": [],
            },
        ]
    )
    await mind_sr.bookkeep_turns(
        [
            {
                "at": (t_sr + timedelta(minutes=10)).isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "书店以后打算怎么办",
                "inner_thought": "我其实特别怕被人当面说我家书店撑不了几年，先含糊带过",
                "self_messages": ["先看看寒假回去再说吧"],
            }
        ]
    )
    await mind_sr.bookkeep_turns(
        [
            {
                "at": (t_sr + timedelta(minutes=15)).isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "别太累着自己",
                "inner_thought": "人累过头的时候反而会对亲近的人发脾气",
                "self_messages": ["没事儿，早点休息"],
            }
        ]
    )
    store_sr.add_world_event(
        WorldEvent(
            event_id="we:rain-lib",
            occurred_at=t_sr + timedelta(days=1),
            causal_weight="causal",
            summary="下雨天独自在图书馆顶楼看了一下午书。",
        )
    )
    await mind_sr.consolidate_long_term_memory(now=t_sr + timedelta(days=2), force=True)

    # Now add genuine two-way chat messages and run consolidation Call 6
    store_sr.add_message(ChatMessage(id=None, speaker="user", text="你觉得好电影结尾是不是都挺克制的", at=t_sr + timedelta(days=3)))
    store_sr.add_message(ChatMessage(id=None, speaker="self", text="对，留白比直白煽情更让人惦记很久", at=t_sr + timedelta(days=3, minutes=2)))
    await mind_sr.consolidate_long_term_memory(now=t_sr + timedelta(days=4), force=True)

    sems_sr = store_sr.all_active_memories_by_kind(("semantic_repertoire",), limit=20)
    by_snippet = {
        "一盏灯": next(m for m in sems_sr if "一盏灯" in m.text),
        "胆怯": next(m for m in sems_sr if "胆怯" in m.text),
        "撑不了几年": next(m for m in sems_sr if "撑不了几年" in m.text),
        "发脾气": next(m for m in sems_sr if "发脾气" in m.text),
        "图书馆顶楼": next(m for m in sems_sr if "图书馆顶楼" in m.text),
        "结尾留白": next(m for m in sems_sr if "结尾留白" in m.text),
    }
    assert by_snippet["一盏灯"].known_by == {"self", "user"}
    assert river_sr.format_with_fading(by_snippet["一盏灯"], t_sr).startswith("[之前聊着聊着一起想明白的看法/梗]")
    assert by_snippet["胆怯"].known_by == {"self"}
    assert river_sr.format_with_fading(by_snippet["胆怯"], t_sr).startswith("[脑海里一直留着的个人看法/梗]")
    assert by_snippet["撑不了几年"].known_by == {"self"}  # Omitted key -> fail-closed!
    assert by_snippet["发脾气"].known_by == {"self"}  # String "true" -> fail-closed!
    assert by_snippet["图书馆顶楼"].known_by == {"self"}  # Solo consolidation gated!
    assert by_snippet["结尾留白"].known_by == {"self", "user"}  # Genuine 2-way consolidation opt-in!

    # Recent-self dedup ALSO works on Shared Reality `[之前聊着聊着一起想明白的看法/梗]` prefix!
    store_sr.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="小城老街书店留着的不光是卖书生意，更像街坊互相认得出彼此的一盏灯",
            at=t_sr + timedelta(minutes=1),
        )
    )
    sensory_sr_dedup = await mind_sr._build_sensory_prompt(
        now_cst=t_sr + timedelta(minutes=3),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="小城老街书店那盏灯这比喻真好",
    )
    assert "[之前聊着聊着一起想明白的看法/梗]" not in sensory_sr_dedup
    assert "深夜聊起小城实体店时一起捋出来的想法" not in sensory_sr_dedup
    # Once scrolled/reset past sleep, the shared view + origin immediately recovers!
    store_sr.save_kv("last_sleep_reset_at", (t_sr + timedelta(minutes=2)).isoformat(), at=t_sr + timedelta(minutes=2))
    sensory_sr_recovered = await mind_sr._build_sensory_prompt(
        now_cst=t_sr + timedelta(minutes=3),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="小城老街书店那盏灯这比喻真好",
    )
    assert "深夜聊起小城实体店时一起捋出来的想法" in sensory_sr_recovered

    # 5. Removal of `3泡>=85字` length-choking mirror: 2 consecutive deep 3-bubble turns (no trailing ?)
    #    MUST NOT trigger any length-compression cue!
    store_len = MindV3Store(tmp_path / "no_length_choke.sqlite")
    river_len = MemoryRiver(cfg, store_len)
    mind_len = MindCore(cfg, store_len, river_len, _ScriptedLLM())  # type: ignore[arg-type]
    t_len = _cst(2026, 12, 16, 22, 0)
    # Turn 1: 3 substantive bubbles, ~110 chars total, no trailing question
    store_len.add_message(ChatMessage(id=None, speaker="user", text="说说你对那部片子结尾的看法", at=t_len))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="头一回瞧那场车站告别，我还困惑导演干嘛非要把机位架得那么远", at=t_len + timedelta(minutes=1)))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="隔半年二刷才明白，要是硬切近景逼主角嚎啕大哭，整部戏的余韵反倒散了", at=t_len + timedelta(minutes=1, seconds=10)))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="如今想起绿皮车缓缓驶离月台的空镜，比任何撕心裂肺的对白都戳心窝", at=t_len + timedelta(minutes=1, seconds=20)))
    # Turn 2: 3 substantive bubbles, ~115 chars total, no trailing question, distinct wording/openers
    store_len.add_message(ChatMessage(id=None, speaker="user", text="确实，很多好作品都舍得留白", at=t_len + timedelta(minutes=4)))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="对呀，汪曾祺笔下的小城吃食与寻常人情，也极少把悲欢直接摊开在纸面上", at=t_len + timedelta(minutes=5)))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="经常只轻描淡写提一句霜降天冷或者老铺盘出，翻过两页读者自己突然发愣", at=t_len + timedelta(minutes=5, seconds=10)))
    store_len.add_message(ChatMessage(id=None, speaker="self", text="这种收着劲的叙事手法比大段煽情狠得多，读完心里能晃悠整整好几天", at=t_len + timedelta(minutes=5, seconds=20)))
    rep_after_deep = mind_len._measure_self_repetition_cue(now=t_len + timedelta(minutes=6)) or ""
    assert "三条较长的气泡" not in rep_after_deep
    assert "随手一两句带过" not in rep_after_deep
    assert rep_after_deep == ""

    store.close()
    store_sr.close()
    store_len.close()


@pytest.mark.asyncio
async def test_live_eval_fixes_prehistory_dedup_cross_turn_20y_suppression_and_silence_confirmation(
    tmp_path: Path,
) -> None:
    """Anti-lazy regression tests for the 3 concrete issues caught in live deep-chat evals:
    1. Overlapping prehistory chunks (`short slice` + `full slice` of Story A + distinct Story B)
       deduplicate cleanly, preferring the fuller slice of Story A so Slot 2 goes to Story B!
    2. Cross-turn 20y autobiographical block suppression: once she already cited multiple concrete
       details from a 20y memory across recent multi-bubble turns (<=30m, up to 16 msgs back),
       the same 20y block stops re-flashing neon on the next turn (while 1 generic word still recalls!).
    3. Explicit `[不回]` silence tag (0 retries) vs accidental early EOS after `</想>` on `inbound_qq`
       triggering 1 non-coercive `confirm_silence` call (can either rescue `<说>` OR confirm `[不回]`).
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    topic_vecs = {
        "老街书店": [0.98, 0.20, 0.0, 0.0],
        "跳舞": [0.97, 0.24, 0.0, 0.0],
        "算账": [0.96, 0.28, 0.0, 0.0],
    }
    river = _StubDenseMemoryRiver(cfg, store, topic_vecs)

    # 1. Prehistory near-duplicate chunk dedup: short slice vs full slice of Story A + distinct Story B
    story_a_short = (
        "沈岚开始固定一周抽一晚去跟朋友学跳舞。知栀起初只觉得家里晚饭少了个人，问父亲母亲是不是又去帮书店朋友的忙。"
        "父亲说她去跳舞了，知栀笑了一声，说她跳两下就会嫌累。那晚母亲回来得比平常晚，鞋底沾着灰，手里还拿着一瓶没喝完的水。"
    )
    story_a_full = (
        story_a_short
        + "回房间后，知栀听见母亲在客厅找那瓶水，塑料瓶滚到桌脚。她记得那天父亲也没问母亲几点回来，只把电视声音调低了一点。"
        "这个细节没有让她立刻改变看法，却在后来离家读大学时反复浮上心头。"
    )
    story_b = (
        "台风天水漫过嘉兴老街书店门槛那晚，爸爸踩着拖鞋在积水里一箱箱往阁楼搬辞书，"
        "吴伯伯第二天一早撑伞过来帮忙，顺手拿一张牛皮纸书签教七岁的我辨认旧书版权页，"
        "后来柜台抽屉里还一直留着那张发黄的书签，旁边压着当年手抄的进货单和几张零钱收据，"
        "每次冬天阴雨连绵客人少的时候，我就会把那沓发潮的旧纸翻出来晒在暖气片旁边，"
        "看着上面密密麻麻的小字，总觉得这间老店藏着好多外人一眼看不见的日子和温度。"
    )
    # Give short Story A slightly higher cosine (`0.985`) than full Story A (`0.978`, delta=0.007 <= 0.02!)
    # to prove in-place upgrade beats the cliff-edge rounding bug WITHOUT reversing distinct docs!
    river.prehistory.extend(
        [
            EpisodicMemory(
                mem_id="pre:dance-short",
                kind="prehistory",
                text=story_a_short,
                occurred_at=_cst(2021, 5, 10, 21, 0),
                known_by={"self"},
                embedding=[0.985, 0.172, 0.0, 0.0],
            ),
            EpisodicMemory(
                mem_id="pre:dance-full",
                kind="prehistory",
                text=story_a_full,
                occurred_at=_cst(2021, 5, 10, 21, 0),
                known_by={"self"},
                embedding=[0.978, 0.208, 0.0, 0.0],
            ),
            EpisodicMemory(
                mem_id="pre:typhoon-bookmark",
                kind="prehistory",
                text=story_b,
                occurred_at=_cst(2016, 8, 12, 19, 0),
                known_by={"self"},
                embedding=[0.96, 0.28, 0.0, 0.0],
            ),
        ]
    )
    t0 = _cst(2026, 12, 21, 21, 0)
    recalled_pre = await river.spontaneous_recall(
        "聊起老街书店和家里人学跳舞那些旧事",
        now=t0,
        top_k_prehistory=2,
        top_k_episodic=0,
        top_k_semantic=0,
        prehistory_max_chars=460,
    )
    pre_hits = [r for r in recalled_pre if r.startswith("[过往记忆·")]
    assert len(pre_hits) == 2
    # Slot 1 upgraded in-place to FULL Story A despite short slice scoring slightly higher!
    assert any("电视声音调低了一点" in r for r in pre_hits)
    assert any("牛皮纸书签" in r for r in pre_hits)
    assert sum(1 for r in pre_hits if "学跳舞" in r) == 1

    # 2. Cross-turn 20y block suppression via `recent_self_union_bi` (strictly testing the union path:
    #    each individual conversational bubble has <35% overlap with 200+ char Story B AND sits >8 rows
    #    back past `recent_self_pool[-8:]`, so ONLY `recent_self_union_bi` over `[-16:]` can catch it!)
    mind = MindCore(cfg, store, river, _ScriptedLLM())  # type: ignore[arg-type]
    # Control A: Opening user turn + 1 generic word ("书店") spoken recently -> Story B MUST still recall!
    store.add_message(ChatMessage(id=None, speaker="user", text="你家书店平时忙不忙", at=t0 - timedelta(minutes=11)))
    store.add_message(ChatMessage(id=None, speaker="self", text="我家书店在嘉兴老街那边", at=t0 - timedelta(minutes=10)))
    sensory_before = await mind._build_sensory_prompt(
        now_cst=t0,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="你小时候在老街书店碰到过什么印象深的事吗",
    )
    assert "牛皮纸书签" in sensory_before

    # Case B: Mixed conversational bubbles (each <35% overlap with Story B, pushed past `[-8:]`!)
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="真的挺难，记得台风天水漫过书店门槛那晚我爸在积水里搬辞书，那时候我就懂了经营哪有外人想得轻巧",
            at=t0 + timedelta(minutes=1),
        )
    )
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="不过吴伯伯当年拿牛皮纸书签教我看旧书版权页，抽屉里现在还压着发黄的进货单，这些事根本没法只按赚钱算",
            at=t0 + timedelta(minutes=1, seconds=10),
        )
    )
    for k in range(9):
        store.add_message(
            ChatMessage(
                id=None,
                speaker="user" if k % 2 == 0 else "self",
                text=f"继续顺着聊别的经营和客流细节第{k}句",
                at=t0 + timedelta(minutes=2 + k),
            )
        )
    sensory_after = await mind._build_sensory_prompt(
        now_cst=t0 + timedelta(minutes=12),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="老街书店那些旧事确实挺不容易的",
    )
    assert "牛皮纸书签" not in sensory_after
    # Uncited Story A (`学跳舞`) STILL recalls cleanly (no over-suppression!)
    assert "电视声音调低了一点" in sensory_after

    # 3. `[不回]` explicit silence vs negation `[不回] 否` vs `[沉默]` bubble preservation vs confirm_silence
    act_exp, ok_exp = parse_plain_tag_action("<想>懒得再硬接了，先收着吧</想>\n[不回]", "")
    assert ok_exp is True and act_exp.messages == [] and act_exp.raw.get("explicit_silence") is True
    # `[不回] 否` / `[不回] false` MUST NOT set `explicit_silence`!
    act_neg, _ = parse_plain_tag_action("<想>还是要回的</想>\n[不回] 否", "")
    assert not act_neg.raw.get("explicit_silence")
    # Colloquial `[沉默] 真实台词` inside `<说>` MUST NOT be eaten!
    act_colloq, ok_colloq = parse_plain_tag_action("<想>真接不上</想>\n<说>\n[沉默] 你这话说得我接不上\n</说>", "")
    assert ok_colloq is True and act_colloq.messages == ["[沉默] 你这话说得我接不上"]
    assert not act_colloq.raw.get("explicit_silence")
    # Misplaced `[不回]` inside `<说>` safely routed out of QQ bubbles
    act_mis, ok_mis = parse_plain_tag_action("<想>不回</想>\n<说>\n[不回]\n</说>", "")
    assert ok_mis is True and act_mis.messages == [] and act_mis.raw.get("explicit_silence") is True

    # Case 3A: Explicit `[不回]` on `inbound_qq` -> ZERO retry (1 LLM call)!
    llm_exp = _ScriptedLLM(text_replies=["<想>这句敷衍滑得太快了，懒得硬凑</想>\n[不回]"])
    mind_exp = MindCore(cfg, store, river, llm_exp)  # type: ignore[arg-type]
    a_exp, _ = await mind_exp.think(
        now=t0 + timedelta(minutes=15),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="嗯嗯对嘛，对了明天吃啥",
    )
    assert a_exp.messages == [] and len(llm_exp.calls) == 1

    # Case 3B1: Accidental early EOS after `</想>` (neither `<说>` nor `[不回]`) -> 1 confirmation call rescues `<说>`
    #           AND preserves original `inner_thought` when confirmation omits `<想>`!
    llm_rescue = _ScriptedLLM(
        text_replies=[
            "<想>跟他说个大概吧，别讲太细</想>",
            "<说>\n最近家里书店续租确实有点让人发愁\n</说>",
        ]
    )
    mind_rescue = MindCore(cfg, store, river, llm_rescue)  # type: ignore[arg-type]
    a_res, _ = await mind_rescue.think(
        now=t0 + timedelta(minutes=16),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="是家里遇到什么难处了吗",
    )
    assert len(llm_rescue.calls) == 2
    assert llm_rescue.calls[1]["purpose"] == "mind_v3_inbound_qq_confirm_silence"
    assert a_res.messages == ["最近家里书店续租确实有点让人发愁"]
    assert "跟他说个大概吧" in a_res.inner_thought

    # Case 3B2: Confirmation call can freely choose `[不回]` (non-coercive silence!)
    llm_stay_silent = _ScriptedLLM(
        text_replies=[
            "<想>这会儿接不动，算了</想>",
            "[不回]",
        ]
    )
    mind_silent = MindCore(cfg, store, river, llm_stay_silent)  # type: ignore[arg-type]
    a_sil, _ = await mind_silent.think(
        now=t0 + timedelta(minutes=17),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="行吧",
    )
    assert len(llm_stay_silent.calls) == 2
    assert a_sil.messages == [] and a_sil.raw.get("explicit_silence") is True

    # Negative Control: Non-inbound `living_checkin` with bare `<想>...</想>` makes ONLY 1 call (no confirm retry!)
    llm_non_in = _ScriptedLLM(text_replies=["<想>继续安安静静看书</想>"])
    mind_non_in = MindCore(cfg, store, river, llm_non_in)  # type: ignore[arg-type]
    a_non, _ = await mind_non_in.think(
        now=t0 + timedelta(minutes=18),
        wakeup_kind="living_checkin",
        world_block="",
        qq_feed_block="",
        query_hint="独处看书",
    )
    assert len(llm_non_in.calls) == 1 and a_non.messages == []
    store.close()


@pytest.mark.asyncio
async def test_context_hygiene_single_point_projection_compact_world_and_clean_arc_clipping(
    tmp_path: Path,
) -> None:
    """Anti-lazy invariant suite for context-hygiene optimization:
    1. Single-point projection: an event already in `undercurrents` or `world_block` is NOT echoed
       again via `concrete_anchors`, while distinct dated anchors remain intact.
    2. Compact inbound world hygiene: default static appearance & untouched co-present NPC bio are
       omitted on `compact_inbound=True`, while custom appearance, queried NPCs, or NPCs with
       `open_notes` ARE rendered cleanly.
    3. Causal-arc recall cap & clause clipping: `spontaneous_recall` Step 1 emits at most 1 strong
       `[20年过往共鸣]` (`score_bp >= 1400`) without mid-word truncation (never `"白水挂"`).
    4. `active_inner_thread` voiced vs unspoken filtering: a thought already spoken verbatim in
       recent `<说>` is suppressed from echoing into Turn 2's prompt, while unspoken hesitation stays.
    """
    cfg = _make_cfg(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    we = WorldEngine(cfg, store, feeds=_NoopFeeds())  # type: ignore[arg-type]
    mind = MindCore(cfg, store, river, _ScriptedLLM())  # type: ignore[arg-type]
    t0 = _cst(2026, 12, 19, 21, 10)

    # 1 & 2. Single-point projection + compact world hygiene
    we.save_embodied(
        EmbodiedState(
            location="华东师大宿舍",
            current_activity="泡了杯热大麦茶靠椅子上刷手机",
            co_presence="周祺在阳台晾衣服",
            physical_feel="清醒放松",
            asleep=False,
            awake_hours=12.0,
            updated_at=t0,
        )
    )
    store.add_world_event(
        WorldEvent(
            event_id="we:rent-call",
            occurred_at=t0 - timedelta(hours=3),
            causal_weight="causal",
            summary="傍晚跟家里通视频，听妈妈无意间漏嘴说老街书店年底续租房东要涨三成房租，爸爸打圆场说没事。",
        )
    )
    mind.notebook.undercurrents = [
        "家里嘉兴老街书店年底续租可能要涨三成房租，爸妈报喜不报忧，心里发沉"
    ]
    mind.notebook.concrete_anchors = [
        "[12-19·私下未提] 傍晚跟家里视频，妈妈漏嘴说老街书店年底续租可能涨三成房租",
        # P0-1 & P1-1 Adversarial negative controls (MUST ALL SURVIVE despite sharing proper nouns/dates/locations!):
        "[12-19] 约好周五下午三点在华东师大宿舍楼下拿顺丰快递",
        "[12-21] 2026-12-25 截止提交现代文学期末论文提纲",
        "[12-20] 下周三要帮嘉兴老街书店寄一箱二手绝版散文集回去",
        "[12-20] 嘉兴老街书店明天停水",
        "[12-22] 周二下午两点半要去图书馆三楼还那本借来的散文集",
    ]
    store.save_notebook(mind.notebook, at=t0)

    wb_compact = we.render_present_world(t0, compact_inbound=True, query_hint="今天降温好冷")
    # Default static clothing/hair copy & untouched co-present NPC bio omitted on compact_inbound!
    assert "穿干净舒服的日常卫衣" not in wb_compact
    assert "此刻体感：清醒放松" in wb_compact
    assert "大一报到在贩卖机前拼冰可乐" not in wb_compact
    assert "周祺在阳台晾衣服" in wb_compact  # Co-presence scene stays intact!

    # Custom outfit & explicitly queried NPC & unqueried co-present NPC WITH `open_notes` STILL render!
    we.save_embodied(
        EmbodiedState(
            location="华东师大宿舍",
            current_activity="刚出门逛展回来",
            co_presence="周祺在阳台晾衣服",
            appearance="换了条杏色长裙、刚吹完头发",
            physical_feel="轻松",
            asleep=False,
            awake_hours=12.0,
            updated_at=t0,
        )
    )
    wb_custom = we.render_present_world(t0, compact_inbound=True, query_hint="周祺今天忙啥呢")
    assert "换了条杏色长裙" in wb_custom
    assert "周祺（大学同寝室友" in wb_custom

    zhouqi = next(n for n in store.all_npcs() if n.name == "周祺")
    zhouqi.open_notes.append("周四下午要一起去校门口拿团购蛋糕")
    store.upsert_npc(zhouqi)
    wb_npc_note = we.render_present_world(t0, compact_inbound=True, query_hint="今晚吃点啥")
    assert "周祺（大学同寝室友" in wb_npc_note and "团购蛋糕" in wb_npc_note

    # Single-point projection inside `_build_sensory_prompt`:
    # - With private-tagged `world_block` bullet present -> duplicate `·私下未提]` rent anchor suppressed!
    # - ALL 5 distinct anchors (including terse 10-char "嘉兴老街书店明天停水") PRESERVED!
    sensory = await mind._build_sensory_prompt(
        now_cst=t0,
        wakeup_kind="inbound_qq",
        world_block=wb_compact,
        qq_feed_block="",
        query_hint="我觉得现在小城开实体书店纯属自我感动",
    )
    assert "[12-19·私下未提] 傍晚跟家里视频" not in sensory
    assert "华东师大宿舍楼下拿顺丰快递" in sensory
    assert "2026-12-25 截止提交现代文学期末论文提纲" in sensory
    assert "下周三要帮嘉兴老街书店寄一箱二手绝版散文集回去" in sensory
    assert "嘉兴老街书店明天停水" in sensory
    assert "周二下午两点半要去图书馆三楼还那本借来的散文集" in sensory

    # When `world_block` is empty (only untagged `undercurrents` exists), the `·私下未提]` anchor MUST stay
    # so the explicit epistemic privacy marker is never silently lost!
    sensory_no_wb = await mind._build_sensory_prompt(
        now_cst=t0,
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="今天降温好冷",
    )
    assert "[12-19·私下未提] 傍晚跟家里视频" in sensory_no_wb

    # 3. Non-vacuous Causal-Arc cap (`>=2` strong arcs >=1400 -> strictly 1 emitted!) & FULL Sentence-2
    #    aftermath preserved (zero 140-char Sentence-2 amputation!), PLUS balanced quote clipping on prehistory!
    strong_multi_q = "家里老街书店账本手头紧报喜不报忧，又跟许桥冷战晾着怕主动贴上去"
    strong_recalled = await river.spontaneous_recall(
        strong_multi_q,
        now=t0,
        active_affect_dims=("hurt", "anxiety"),
        top_k_prehistory=0,
        top_k_episodic=0,
        top_k_semantic=0,
    )
    arc_lines = [ln for ln in strong_recalled if ln.startswith("[20年过往共鸣")]
    assert len(arc_lines) == 1  # Strictly capped at 1 strong arc even when >=2 arcs cross 1400!
    assert len(arc_lines[0]) > 140  # Preserves Sentence-2 psychological dilemma (not chopped at Sentence 1!)
    assert "啃白水挂面心疼半天。" in arc_lines[0] and not arc_lines[0].endswith("啃白水挂")

    # Prehistory balanced-quote clipping (Wave-4 Scar guard): clipping mid-quote MUST close `“`, no 50% collapse!
    quoted_pre = EpisodicMemory(
        mem_id="pre:quoted-clip",
        kind="prehistory",
        text=(
            "那天在文学社筹备校园旧书市集的时候大家意见闹得很僵，从场地布置吵到定价方式，折腾到天黑还没定案。"
            "散场后宿舍楼下刮着冷风，我一路低头没说话，走到楼梯口时周祺拉住我袖子说：“我其实不是想替你拍板，只是看你一个人把所有表格和搬书的活全往自己肩上扛着，心里替你着急才多说了两句重话，你别往心里去行不行。”"
            "听完那句我一下子愣在原地。"
        ),
        occurred_at=_cst(2025, 10, 12, 21, 0),
        known_by={"self"},
    )
    # Prehistory TRUE mid-quote clipping (`“` at idx 84, `”` at idx 147, cap=130 strictly inside!):
    # MUST close `“`, NEVER collapse to half-budget, and NEVER produce `。…”` double-punctuation!
    clipped_pre = river.format_with_fading(quoted_pre, t0, prehistory_max_chars=130)
    assert clipped_pre.count("“") >= 1 and clipped_pre.count("“") == clipped_pre.count("”")
    assert "。…" not in clipped_pre and clipped_pre.endswith("…”")
    assert len(clipped_pre) >= 100  # Never collapses to half-budget!

    # 4. `active_inner_thread`: voiced open-chat thought suppressed, while cover-story unspoken secrets
    #    (where spoken bubble is a literal substring of `<想>`!) stay 100% PRESERVED!
    t_v = _cst(2026, 12, 20, 22, 0)
    voiced_thought = "《一一》厉害在把日常边角缝隙留着不急着替人把话说圆，正好顺着聊两句"
    cover_secret = "其实房租涨了三成，先只说最近家里有点事，看他会不会细问"
    mind.record_inner_thought_thread(voiced_thought, now=t_v)
    mind.record_inner_thought_thread(cover_secret, now=t_v + timedelta(minutes=1))
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="《一一》厉害在把日常边角缝隙留着，不急着替人把话说圆",
            at=t_v + timedelta(seconds=10),
        )
    )
    store.add_message(
        ChatMessage(
            id=None,
            speaker="self",
            text="最近家里有点事",
            at=t_v + timedelta(minutes=1, seconds=10),
        )
    )
    sensory_v = await mind._build_sensory_prompt(
        now_cst=t_v + timedelta(minutes=5),
        wakeup_kind="inbound_qq",
        world_block="",
        qq_feed_block="",
        query_hint="怎么了，发生啥了",
    )
    assert "其实房租涨了三成" in sensory_v
    assert "正好顺着聊两句" not in sensory_v
    store.close()
