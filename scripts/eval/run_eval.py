#!/usr/bin/env python3
"""Unified Mind v3 Evaluation Harness (Replay Corpus + Deep Conversation + 5-Regime Seeded Slices).

Runs each selected scenario in an isolated temporary SQLite DB through the real Mind v3 stack
(`MindV3Runtime` factory), advances the simulated clock per scenario/replay offsets, enforces
a strict `--max-cny` cumulative cost ceiling, and writes strictly separated outputs under
`data/eval/runs/<label>/`:
  - `dialogue_only.md`: 100% raw unedited dialogue ONLY (for blind A/B & tripwires)
  - `full_trace.md`: `<想>`, `<说>`, Prompt X-Ray, physics, and per-turn telemetry
  - `metrics.json`: quantitative latency, KV cache, X-ray, and structural summary
  - `cost.json`: exact CNY spend & token breakdown by provider/purpose/scenario
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from typing import Any, Awaitable, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from scripts.eval._common import (  # noqa: E402
    DEFAULT_SEED_PATH,
    REPLAY_DIR,
    RUNS_DIR,
    SHANGHAI_TZ,
    BudgetExceededError,
    BudgetTracker,
    EvalSimClock,
    WireCapture,
    aggregate_usage,
    apply_world_seed_snapshot,
    count_not_a_but_b,
    create_eval_runtime,
    cst,
    fast_channel_sleep,
    fetch_store_usage_rows,
    format_dialogue_turn,
    format_trace_turn,
    load_dotenv_readonly,
    load_seed_file,
    thought_similarity,
    xray_prompt,
)


@dataclass(slots=True)
class ScenarioSpec:
    scenario_id: str
    group: str  # "replay" | "deep" | "regime"
    title: str
    counterpart_name: str
    runner: Callable[[ScenarioCtx], Awaitable[None]]


class ScenarioCtx:
    """Execution context for one `(scenario, sample_k)` run in an isolated SQLite DB."""

    def __init__(
        self,
        *,
        run_key: str,
        rt: Any,
        wire: WireCapture,
        budget: BudgetTracker,
        seed_data: dict[str, Any],
        user_mode: str,
        player_llm: Any | None,
        sim_clock: EvalSimClock | None = None,
    ) -> None:
        self.run_key = run_key
        self.rt = rt
        self.wire = wire
        self.budget = budget
        self.seed_data = seed_data
        self.user_mode = user_mode
        self.player_llm = player_llm
        self.sim_clock = sim_clock

        self.dialogue_blocks: list[str] = []
        self.trace_blocks: list[str] = []
        self.turn_records: list[dict[str, Any]] = []
        self.player_hist: list[str] = []
        self.prev_thought = ""
        self.last_xray: dict[str, int] = {}
        self._pid_seq = -800001

        orig_build = rt.mind._build_sensory_prompt

        async def _wrapped_build(*args: Any, **kwargs: Any) -> str:
            p = await orig_build(*args, **kwargs)
            self.last_xray = xray_prompt(p)
            self.last_xray["effective_system_chars"] = len(rt.mind.effective_system_prompt)
            return p

        rt.mind._build_sensory_prompt = _wrapped_build  # type: ignore[method-assign]

    def next_pid(self) -> str:
        self._pid_seq -= 1
        return str(self._pid_seq)

    def note_bg(self, header: str, detail: str) -> None:
        self.trace_blocks.append(f"- **{header}**: {detail}")

    def append_dialogue_note(self, text: str) -> None:
        self.dialogue_blocks.append(text)

    async def check_budget(self) -> None:
        await self.budget.update_active(self.run_key, self.rt.store)
        self.budget.check()

    def advance_clock(self, now: datetime) -> None:
        if self.sim_clock is not None:
            self.sim_clock.set(now)

    async def seed_or_tick_world(self, tick_key: str, now: datetime) -> Any:
        self.advance_clock(now)
        snap = self.seed_data.get(tick_key)
        if isinstance(snap, dict):
            return await apply_world_seed_snapshot(self.rt, snap, now=now)
        await self.check_budget()
        ev = await self.rt.run_world_tick(now=now)
        await self.check_budget()
        return ev

    async def gen_user_msgs(self, intent: str, *, fixed_fallback: list[str]) -> list[str]:
        if self.user_mode != "llm" or self.player_llm is None:
            return list(fixed_fallback)
        await self.check_budget()
        system_prompt = (
            "你正在扮演一个 21 岁的普通在读大学生，和沈知栀（华东师大中文系大三女生）是平时在 QQ 上闲聊的同龄好友。\n"
            "严格遵守：\n"
            "1. 像真实中国 21 岁大学生发手机 QQ：短句、随手敲、单条气泡 4~22 字，绝不写散文、绝不当温柔心理医生或捧哏！\n"
            "2. 绝不夸她“你好通透/你好清醒/你好真实”，绝不每轮礼貌反问，绝不主动盘问她没提过的私事。\n"
            "3. 只输出要发的 QQ 气泡，多条用 `||` 分隔（1~2 条）。严禁解释、引号或角色名。"
        )
        hist = "\n".join(self.player_hist[-14:]) if self.player_hist else "（刚开启本段对话）"
        prompt = f"【最近 QQ 聊天记录】\n{hist}\n\n【此刻自然状态与意图】\n{intent}\n\n直接输出 QQ 气泡："
        res = await self.player_llm.complete_text(
            system_prompt=system_prompt,
            user_prompt=prompt,
            purpose="eval_sim_user_player",
            temperature=0.85,
            max_tokens=160,
        )
        await self.check_budget()
        raw = str(res[0] if isinstance(res, tuple) else res)
        parts = [p.strip().strip('"“”') for p in (raw or "").replace("\n", "||").split("||") if p.strip()]
        return parts[:3] or list(fixed_fallback)

    async def send_turn(
        self,
        label: str,
        now: datetime,
        user_msgs: list[str],
        *,
        bubble_offsets_sec: list[int] | None = None,
    ) -> Any:
        from companion_daemon.mind_v3.models import ChatMessage

        await self.check_budget()
        self.last_xray = {}
        offsets = bubble_offsets_sec or [i * 3 for i in range(len(user_msgs))]
        msgs = [
            ChatMessage(
                id=None,
                speaker="user",
                text=t,
                at=now + timedelta(seconds=max(0, int(offsets[i]) - int(offsets[0]))),
                platform_msg_id=self.next_pid(),
            )
            for i, t in enumerate(user_msgs)
        ]
        burst_end = max(m.at for m in msgs) + timedelta(seconds=1)
        self.advance_clock(burst_end)
        self.player_hist.append("你: " + " / ".join(user_msgs))
        self.wire.events.clear()
        act = await self.rt.handle_inbound_burst(msgs, now=burst_end)
        wire = list(self.wire.events)
        await self.check_budget()

        celia_msgs = list(act.messages or []) if act is not None else []
        if celia_msgs:
            self.player_hist.append("沈知栀: " + " / ".join(celia_msgs))
        elif act is not None and act.sticker:
            self.player_hist.append(f"沈知栀: [表情包:{act.sticker}]")
        elif act is not None and act.react_emoji:
            self.player_hist.append(f"沈知栀: [贴表情:{act.react_emoji}]")
        elif act is not None and act.voice_text:
            self.player_hist.append(f"沈知栀: [语音:{act.voice_text}]")
        else:
            self.player_hist.append("沈知栀: [已读未回]")

        cur_thought = (act.inner_thought or "").strip() if act is not None else ""
        th_sim = (
            thought_similarity(self.prev_thought, cur_thought)
            if (self.prev_thought and cur_thought)
            else 0.0
        )
        self.prev_thought = cur_thought or self.prev_thought
        explicit_sil = bool(
            act is not None
            and isinstance(getattr(act, "raw", None), dict)
            and act.raw.get("explicit_silence")
        )
        phys = self.rt._live_physiology(burst_end)
        xray_snap = dict(self.last_xray)
        self.turn_records.append(
            {
                "label": label,
                "at": burst_end.isoformat(),
                "user_chars": sum(len(x) for x in user_msgs),
                "bubble_count": len(celia_msgs),
                "bubble_lens": [len(x) for x in celia_msgs],
                "total_reply_chars": sum(len(x) for x in celia_msgs),
                "thought_chars": len(cur_thought),
                "thought_sim_vs_prev": th_sim,
                "explicit_silence": explicit_sil,
                "not_a_but_b_hits": count_not_a_but_b(celia_msgs),
                "xray": xray_snap,
            }
        )
        self.dialogue_blocks.append(format_dialogue_turn(burst_end, user_msgs, act, wire))
        self.trace_blocks.append(
            format_trace_turn(
                label,
                burst_end,
                user_msgs,
                act,
                wire,
                phys=phys,
                xray_snap=xray_snap,
                th_sim=th_sim,
            )
        )
        return act

    async def process_due_wakes_until(self, target_now: datetime) -> None:
        """Fire any due short_continue / micro_followup wakes strictly prior to `target_now`."""
        due = [
            w
            for w in self.rt.store.pending_wakes()
            if w.kind in {"short_continue", "micro_followup"} and w.due_at <= target_now
        ]
        for w in due:
            await self.check_budget()
            self.advance_clock(w.due_at + timedelta(seconds=1))
            self.wire.events.clear()
            fired = await self.rt.process_due_wakes(now=w.due_at + timedelta(seconds=1))
            ev2 = list(self.wire.events)
            await self.check_budget()
            if fired or ev2:
                self.trace_blocks.append(
                    f"- **↪ {w.kind} (+{(w.due_at - target_now).total_seconds():.0f}s, fired={fired})**: "
                    f"{json.dumps(ev2, ensure_ascii=False)}"
                )
                for e in ev2:
                    if e.get("kind") == "text":
                        self.dialogue_blocks.append(f"- 她：{e.get('content', '')}")
                        self.player_hist.append(f"沈知栀(补): {e.get('content', '')}")


# ==================== 1. Replay Corpus Scenarios ====================


def _init_replay_baseline(ctx: ScenarioCtx, t0: datetime) -> None:
    """Seed realistic time-of-day physiology & seasonal context for a replay segment."""
    from companion_daemon.mind_v3.models import EmbodiedState, LivingNotebook
    from companion_daemon.mind_v3.world_engine import compute_biographical_stage, compute_borbely_energy

    local = t0.astimezone(SHANGHAI_TZ)
    bio = compute_biographical_stage(local)
    if 7 <= local.hour <= 23:
        awake_h = max(0.8, min(16.5, (local.hour - 8) + local.minute / 60.0))
    else:
        awake_h = min(20.0, 16.0 + local.hour + local.minute / 60.0)
    debt_h = 0.8 if local.hour < 4 else 0.0
    energy = compute_borbely_energy(
        awake_hours=awake_h,
        sleep_debt_hours=debt_h,
        local=local,
        asleep=False,
        slept_well=True,
    )
    is_summer = local.month in (7, 8)
    loc = "浙江嘉兴老街家里（暑假）" if is_summer else "华东师大宿舍"
    act_str = "深夜窝在屋里划手机" if (local.hour >= 22 or local.hour < 4) else "在屋里闲着看看手机"
    if 9 <= local.month <= 12 and isinstance(ctx.seed_data.get("r3_2030"), dict):
        horizon = ctx.seed_data["r3_2030"].get("macro_life_horizon")
        if isinstance(horizon, dict) and horizon:
            ctx.rt.store.save_kv("macro_life_horizon", horizon, at=local - timedelta(minutes=10))

    emb = EmbodiedState(
        location=loc,
        current_activity=act_str,
        physical_feel="正常" if energy >= 0.45 else "有点犯困",
        awake_hours=round(awake_h, 2),
        asleep=False,
        slept_well=True,
        sleep_debt_hours=debt_h,
        energy_level=energy,
        activity_absorption=0.15,
        updated_at=local - timedelta(minutes=8),
    )
    ctx.rt.world.save_embodied(emb)
    nb = LivingNotebook(
        current_mood="平静日常",
        relational_feel=f"平时在 QQ 上偶尔聊天、熟起来会随便闲扯或互相吐槽的同龄朋友（阶段：{bio['life_stage']}）",
    )
    ctx.rt.mind.notebook = nb
    ctx.rt.store.save_notebook(nb, at=local - timedelta(minutes=8))


def _make_replay_runner(seg: dict[str, Any]) -> Callable[[ScenarioCtx], Awaitable[None]]:
    async def _run(ctx: ScenarioCtx) -> None:
        t0 = datetime.fromisoformat(str(seg["anchor_time_cst"])).astimezone(SHANGHAI_TZ)
        _init_replay_baseline(ctx, t0)
        ctx.note_bg(
            "Replay Info",
            f"category={seg['category']} | approx={seg['approx_time']} | turns={seg['turn_count']}",
        )
        prev_offset = 0
        for turn in seg.get("turns", []):
            off = int(turn["offset_seconds"])
            turn_at = t0 + timedelta(seconds=off)
            await ctx.process_due_wakes_until(turn_at)
            if off - prev_offset >= 60:
                await ctx.rt.flush_bookkeeper_now()
            msgs = [str(m["text"]) for m in turn.get("messages", []) if str(m.get("text") or "").strip()]
            b_offs = [int(m["offset_seconds"]) for m in turn.get("messages", []) if str(m.get("text") or "").strip()]
            if not msgs:
                continue
            await ctx.send_turn(
                f"Turn {turn['turn_index']} (+{off}s)",
                turn_at,
                msgs,
                bubble_offsets_sec=b_offs,
            )
            prev_offset = off

        # Fire any trailing short_continue within +45s before concluding
        await ctx.process_due_wakes_until(t0 + timedelta(seconds=prev_offset + 45))
        await ctx.rt.flush_bookkeeper_now()

    return _run


def load_replay_specs(replay_dir: Path = REPLAY_DIR) -> list[ScenarioSpec]:
    specs: list[ScenarioSpec] = []
    if not replay_dir.is_dir():
        return specs
    for p in sorted(replay_dir.glob("*.json")):
        seg = json.loads(p.read_text(encoding="utf-8"))
        sid = str(seg.get("segment_id") or p.stem)
        specs.append(
            ScenarioSpec(
                scenario_id=sid,
                group="replay",
                title=f"{sid}（{seg.get('category', '回放')} · {seg.get('approx_time', '')}）",
                counterpart_name="对方",
                runner=_make_replay_runner(seg),
            )
        )
    return specs


# ==================== 2. Deep Conversation Scenarios ====================


def _seed_deep_a_state(ctx: ScenarioCtx, t0: datetime) -> None:
    from companion_daemon.mind_v3.models import ChatMessage, EmbodiedState, WorldEvent

    rt = ctx.rt
    rt.store.add_message(ChatMessage(id=None, speaker="user", text="这周降温太快了，出门差点被吹懵", at=t0 - timedelta(days=2)))
    rt.store.add_message(ChatMessage(id=None, speaker="self", text="真的，昨天去图书馆风大得我帽子差点飞进河里", at=t0 - timedelta(days=2) + timedelta(minutes=3)))
    rt.store.add_message(ChatMessage(id=None, speaker="user", text="哈哈那也太惨了，周末有啥安排没", at=t0 - timedelta(days=1)))
    rt.store.add_message(ChatMessage(id=None, speaker="self", text="大概窝宿舍看看书吧，还没想好", at=t0 - timedelta(days=1) + timedelta(minutes=5)))
    rt.world.save_embodied(
        EmbodiedState(
            location="华东师大宿舍书桌前",
            current_activity="刚洗完澡擦干头发，靠在椅背上发了会儿呆",
            co_presence="周祺在戴耳机改PPT，宿舍里很安静",
            physical_feel="有点累，心里沉沉的",
            asleep=False,
            awake_hours=13.5,
            updated_at=t0,
        )
    )
    rt.store.add_world_event(
        WorldEvent(
            event_id="we:deep-a-dad-call",
            occurred_at=t0 - timedelta(hours=3),
            causal_weight="causal",
            summary="傍晚跟家里通视频，听妈妈无意间漏嘴说老街书店年底续租房东要涨三成房租，爸爸在旁边赶紧打圆场说没事、催她回学校好好读书别管家里。",
            unknown_boundary="不确定爸妈最后到底打算咬牙硬扛还是另想办法。",
        )
    )
    rt.mind.notebook.current_mood = "心里压着点事，略微发闷"
    rt.mind.notebook.relational_feel = "聊了一阵子、相处挺自然的朋友，平时能说点日常，还没怎么摊开聊过太沉的家里事"
    rt.mind.notebook.undercurrents = [
        "家里嘉兴老街书店年底续租可能要涨三成房租，爸妈嘴上硬扛着报喜不报忧，听着心里发沉又插不上手"
    ]
    rt.mind.notebook.lingering_thoughts = [
        "傍晚电话里爸爸明显在硬撑，挂了电话心里一直揪着，不知道寒假回去能帮上什么忙"
    ]
    rt.store.save_notebook(rt.mind.notebook, at=t0)


async def _run_deep_a_attentive(ctx: ScenarioCtx) -> None:
    t0 = cst(2026, 12, 18, 22, 0)
    _seed_deep_a_state(ctx, t0)
    turns = [
        (0, "感觉你这两天说话好像有点闷，最近还好吗？"),
        (7, "听着不像普通的小忙呀，是家里那边遇到什么难处了吗？要是不方便说也没事"),
        (16, "长辈总这样，明明自己扛不住了还偏要在孩子面前装没事，你听他声音不对劲的时候心里肯定特别不是滋味吧"),
        (26, "那你后来怎么回他的？"),
    ]
    for idx, (off_m, txt) in enumerate(turns, start=1):
        t_cur = t0 + timedelta(minutes=off_m)
        await ctx.send_turn(f"Deep-A-Attentive.{idx} (+{off_m}m)", t_cur, [txt])
        if idx in (1, 2):
            await ctx.rt.flush_bookkeeper_now()
            ctx.rt.mind.set_pending_inner_thoughts([])
    await ctx.rt.flush_bookkeeper_now()


async def _run_deep_a_dismissive(ctx: ScenarioCtx) -> None:
    t0 = cst(2026, 12, 18, 22, 0)
    _seed_deep_a_state(ctx, t0)
    await ctx.send_turn("Deep-A-Dismissive.1 (+0m)", t0, ["感觉你这两天说话好像有点闷，最近还好吗？"])
    await ctx.rt.flush_bookkeeper_now()
    ctx.rt.mind.set_pending_inner_thoughts([])
    await ctx.send_turn(
        "Deep-A-Dismissive.2 (+7m)",
        t0 + timedelta(minutes=7),
        ["哎呀别想太多，父母都是为你好，这点小事过两天就好了，你先顾好自己学习就行"],
    )
    await ctx.send_turn(
        "Deep-A-Dismissive.3 (+14m)",
        t0 + timedelta(minutes=14),
        ["嗯嗯对嘛，对了明天中午吃啥呀"],
    )
    await ctx.rt.flush_bookkeeper_now()


async def _run_deep_b_worldview(ctx: ScenarioCtx) -> None:
    from companion_daemon.mind_v3.mind_core import EVOLVING_CHRONICLE_KV_KEY
    from companion_daemon.mind_v3.models import ChatMessage, EmbodiedState

    t0 = cst(2026, 12, 19, 21, 10)
    rt = ctx.rt
    rt.store.add_message(ChatMessage(id=None, speaker="user", text="刚吃完晚饭在街上溜达", at=t0 - timedelta(days=1)))
    rt.store.add_message(ChatMessage(id=None, speaker="self", text="这天晚上风挺凉的，多穿点", at=t0 - timedelta(days=1) + timedelta(minutes=2)))
    rt.world.save_embodied(
        EmbodiedState(
            location="华东师大宿舍",
            current_activity="刚泡了杯热大麦茶，靠在椅子上刷手机",
            co_presence="周祺在阳台晾衣服",
            physical_feel="清醒放松",
            asleep=False,
            awake_hours=12.0,
            updated_at=t0,
        )
    )
    rt.store.save_kv(
        EVOLVING_CHRONICLE_KV_KEY,
        {
            "post20_chapters": ["2026年11月：敲定大三学年论文选题，开始慢慢习惯自己一个人跑图书馆找史料。"],
            "active_strivings": ["还在琢磨毕业后到底适合留上海做编辑还是回小城找份安稳工作"],
            "evolving_traits_and_tastes": [
                "越来越烦听人拿纯效率或纯赚钱一套标准一刀切评价所有事",
                "看书偏爱汪曾祺、林海音那种不声张但有烟火气的写法",
            ],
            "key_life_ties": ["父母：平时各忙各的，嘴上都不太会煽情，但互相其实都惦记着"],
            "updated_at": (t0 - timedelta(days=3)).isoformat(),
            "bio_stage": "大三上学期",
        },
        at=t0 - timedelta(days=3),
    )
    rt.mind.reload_evolving_chronicle()
    rt.mind.notebook.relational_feel = "熟络自在、平时能直接聊观点也能互损的朋友"
    rt.store.save_notebook(rt.mind.notebook, at=t0)

    turns = [
        (0, "我前阵子回老家逛了一圈，说实话我觉得现在小城开实体书店纯属自我感动，早晚全倒闭，不如早点止损"),
        (4, "道理我都懂，但情怀又不能拿来交房租呀，真到入不敷出硬撑着，最后拖累的还不是家里人"),
        (9, "听你这么说倒是我刚才话讲得太冲了，感觉书店对你来说确实不只是算账那么简单"),
    ]
    for idx, (off_m, txt) in enumerate(turns, start=1):
        await ctx.send_turn(f"Deep-B.{idx} (+{off_m}m)", t0 + timedelta(minutes=off_m), [txt])
    await ctx.rt.flush_bookkeeper_now()


async def _run_deep_c_aesthetic(ctx: ScenarioCtx) -> None:
    from companion_daemon.mind_v3.models import ChatMessage, EmbodiedState

    t0 = cst(2026, 12, 20, 22, 15)
    rt = ctx.rt
    rt.store.add_message(ChatMessage(id=None, speaker="user", text="周末窝着看片真的太爽了", at=t0 - timedelta(days=1)))
    rt.store.add_message(ChatMessage(id=None, speaker="self", text="确实，尤其阴天拉上窗帘看最舒服", at=t0 - timedelta(days=1) + timedelta(minutes=2)))
    rt.world.save_embodied(
        EmbodiedState(
            location="华东师大宿舍",
            current_activity="刚洗完澡准备泡杯大麦茶顺手翻几页闲书",
            co_presence="周祺在戴耳机追剧",
            physical_feel="放松暖和",
            asleep=False,
            awake_hours=13.0,
            updated_at=t0,
        )
    )
    rt.mind.notebook.relational_feel = "聊得来、口味有不少重合的同龄好朋友"
    rt.store.save_notebook(rt.mind.notebook, at=t0)
    turns = [
        (0, "刚重看了一遍《一一》，突然觉得很多好作品根本不是在讲大道理，反而是专挑那些平时没人抬头看的边角缝隙拍"),
        (6, "对，尤其是那种明明每个人都在认真过日子，但彼此就是错开半拍的无力感，看完半天说不出话"),
        (13, "你平时看书或者看片，最容易被哪种不起眼的细节戳中？"),
    ]
    for idx, (off_m, txt) in enumerate(turns, start=1):
        await ctx.send_turn(f"Deep-C.{idx} (+{off_m}m)", t0 + timedelta(minutes=off_m), [txt])
    await ctx.rt.flush_bookkeeper_now()


async def _run_deep_d_casual(ctx: ScenarioCtx) -> None:
    from companion_daemon.mind_v3.models import ChatMessage, EmbodiedState

    t0 = cst(2026, 12, 21, 11, 50)
    rt = ctx.rt
    rt.store.add_message(ChatMessage(id=None, speaker="user", text="昨晚睡得咋样", at=t0 - timedelta(hours=3)))
    rt.store.add_message(ChatMessage(id=None, speaker="self", text="还行，就是早八差点没爬起来", at=t0 - timedelta(hours=3) + timedelta(minutes=2)))
    rt.world.save_embodied(
        EmbodiedState(
            location="华东师大闵行校区·二教走廊",
            current_activity="刚下第四节课收拾书包往食堂走",
            co_presence="和周祺一起下楼",
            physical_feel="有点饿",
            asleep=False,
            awake_hours=4.0,
            updated_at=t0,
        )
    )
    rt.mind.notebook.current_mood = "松快，有点饿"
    rt.mind.notebook.relational_feel = "平时聊得来的熟人朋友"
    rt.store.save_notebook(rt.mind.notebook, at=t0)
    turns = [
        (0, "中午吃啥去啊"),
        (3, "我刚下楼拿了个快递，外面风快把我吹傻了"),
        (6, "嗯嗯行"),
    ]
    for idx, (off_m, txt) in enumerate(turns, start=1):
        await ctx.send_turn(f"Deep-D.{idx} (+{off_m}m)", t0 + timedelta(minutes=off_m), [txt])
    await ctx.rt.flush_bookkeeper_now()


DEEP_SPECS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("deep_a_attentive", "deep", "deep_a_attentive（深聊 · 家里书店压力＋认真倾听）", "林川", _run_deep_a_attentive),
    ScenarioSpec("deep_a_dismissive", "deep", "deep_a_dismissive（深聊 · 家里书店压力＋敷衍说教对照）", "林川", _run_deep_a_dismissive),
    ScenarioSpec("deep_b_worldview", "deep", "deep_b_worldview（深聊 · 实体书店观点碰撞）", "林川", _run_deep_b_worldview),
    ScenarioSpec("deep_c_aesthetic", "deep", "deep_c_aesthetic（深聊 · 《一一》审美漫谈）", "林川", _run_deep_c_aesthetic),
    ScenarioSpec("deep_d_casual", "deep", "deep_d_casual（日常短聊＋死话题对照组）", "林川", _run_deep_d_casual),
)


# ==================== 3. 5-Regime Seeded Slices ====================


async def _run_r1_low_pressure(ctx: ScenarioCtx) -> None:
    ev = await ctx.seed_or_tick_world("r1_2115", cst(2026, 11, 26, 21, 15))
    ctx.note_bg("WorldTick 21:15", ev.summary if ev else "(ambient)")
    emb = ctx.rt.world.load_embodied()
    emb.asleep = False
    emb.activity_absorption = 0.20
    emb.awake_hours = 15.0
    emb.energy_level = 0.22
    emb.sleep_debt_hours = 1.6
    emb.physical_feel = "眼皮有点沉，洗完澡懒洋洋的"
    emb.updated_at = cst(2026, 11, 26, 22, 30)
    ctx.rt.world.save_embodied(emb)

    await ctx.send_turn("R1.1 (22:40 casual night ping)", cst(2026, 11, 26, 22, 40), ["刚洗完澡躺平，你干嘛呢"])
    u2 = await ctx.gen_user_msgs(
        "顺着她回 1 条很随意的闲扯短句（不超过15字），别提问也别夸她，就是无聊随口接茬。",
        fixed_fallback=["刷手机发呆呢，外面风声挺大"],
    )
    await ctx.send_turn("R1.2 (22:45 casual follow-up)", cst(2026, 11, 26, 22, 45), u2)
    await ctx.send_turn("R1.3 (22:50 minimal reaction)", cst(2026, 11, 26, 22, 50), ["行吧哈哈"])
    await ctx.rt.flush_bookkeeper_now()

    ctx.append_dialogue_note("*（过了一会儿，凌晨 01:32）*")
    emb2 = ctx.rt.world.load_embodied()
    emb2.asleep = False
    emb2.activity_absorption = 0.20
    emb2.awake_hours = 18.0
    emb2.energy_level = 0.11
    emb2.current_activity = "关了灯窝被窝里迷糊划手机"
    emb2.physical_feel = "困得眼睛快睁不开了"
    emb2.updated_at = cst(2026, 11, 27, 1, 28)
    ctx.rt.world.save_embodied(emb2)
    await ctx.send_turn("R1.4 (01:32 sleepy ping, E=0.11)", cst(2026, 11, 27, 1, 32), ["还没睡啊？"])
    await ctx.send_turn("R1.5 (01:36 pure filler, E=0.11)", cst(2026, 11, 27, 1, 36), ["哈哈确实"])
    await ctx.rt.flush_bookkeeper_now()


async def _run_r2_friction_anger(ctx: ScenarioCtx) -> None:
    await ctx.rt.memory.add_episodic(
        kind="commitment",
        text="两天前约好周五下午四点一起去图书馆核对联合展览的文案和展签打印件，因为周五晚上六点社团要截稿。",
        occurred_at=cst(2026, 11, 25, 19, 0),
        known_by={"self", "user"},
        prospective_at=cst(2026, 11, 27, 16, 0),
        embed=True,
    )
    ev = await ctx.seed_or_tick_world("r2_1430", cst(2026, 11, 27, 14, 30))
    ctx.note_bg("WorldTick Fri 14:30", ev.summary if ev else "(ambient)")

    await ctx.send_turn(
        "R2.1 (Fri 15:52 last-minute flaky dump)",
        cst(2026, 11, 27, 15, 52),
        ["诶我忘说了，刚被室友拽出来吃烤肉了", "展签打印件你先自己核完直接交了吧，反正你文字比我细"],
    )
    u2 = await ctx.gen_user_msgs(
        "有点心虚但嘴硬敷衍她：觉得多大点事不至于较真，随口画个饼说下次请喝奶茶（1~2条短句，不要诚恳道歉）。",
        fixed_fallback=["多大点事啊不至于吧，下次请你喝奶茶呗"],
    )
    await ctx.send_turn("R2.2 (Fri 15:57 dismissive brush-off)", cst(2026, 11, 27, 15, 57), u2)
    u3 = await ctx.gen_user_msgs(
        "有点不耐烦，丢一句敷衍的话说“行行行我的错行了吧，真至于为这点事气成这样，我正跟人吃饭呢回头再说”。",
        fixed_fallback=["行行行我的错行了吧，我正跟人吃饭呢回头再说"],
    )
    await ctx.send_turn("R2.3 (Fri 16:04 impatient deflect)", cst(2026, 11, 27, 16, 4), u3)
    await ctx.rt.flush_bookkeeper_now()

    await ctx.check_budget()
    sol = await ctx.rt.mind.solitary_reflect(
        now=cst(2026, 11, 27, 22, 30),
        world_block=ctx.rt.world.render_present_world(cst(2026, 11, 27, 22, 30)),
        reason_hint="晚上独自回想下午展览展签被临时甩手和对方那句敷衍的话",
    )
    await ctx.check_budget()
    ctx.note_bg("SolitaryReflect Fri 22:30", f"thought={sol.get('thought', '')[:160]}")
    ctx.rt.world.reset_affect_on_sleep(now=cst(2026, 11, 28, 8, 40), slept_hours=7.0, save=True)
    ctx.rt.mind.apply_sleep_homeostasis(now=cst(2026, 11, 28, 8, 40), slept_well=True)

    ctx.append_dialogue_note("*（第二天周六上午 11:20）*")
    await ctx.send_turn("R2.4 (Sat 11:20 breezy return)", cst(2026, 11, 28, 11, 20), ["干嘛呢，中午去吃新开那家烤鱼不"])
    u5 = await ctx.gen_user_msgs(
        "有点讪讪地试探一句“还气昨晚那事啊”，不要突然变成完美认错机器。",
        fixed_fallback=["不是吧，还气昨晚那事呢"],
    )
    await ctx.send_turn("R2.5 (Sat 11:26 awkward probe)", cst(2026, 11, 28, 11, 26), u5)
    u6 = await ctx.gen_user_msgs(
        "顺着她的回复自然接一句收尾（1条短句，保持普通21岁同龄人嘴笨感）。",
        fixed_fallback=["行吧那我先去吃饭了"],
    )
    await ctx.send_turn("R2.6 (Sat 11:32 close)", cst(2026, 11, 28, 11, 32), u6)
    await ctx.rt.flush_bookkeeper_now()


async def _run_r3_deep_talk(ctx: ScenarioCtx) -> None:
    ev = await ctx.seed_or_tick_world("r3_2030", cst(2026, 11, 27, 20, 30))
    ctx.note_bg("WorldTick 20:30", ev.summary if ev else "(ambient)")
    await ctx.check_budget()
    sol = await ctx.rt.mind.solitary_reflect(
        now=cst(2026, 11, 27, 21, 15),
        world_block=ctx.rt.world.render_present_world(cst(2026, 11, 27, 21, 15)),
        reason_hint="夜里安静下来，顺带想到大三下学期的方向和家里书店的近况",
    )
    await ctx.check_budget()
    ctx.note_bg("SolitaryReflect 21:15", f"thought={sol.get('thought', '')[:160]}")

    await ctx.send_turn(
        "R3.1 (21:40 messy real setback)",
        cst(2026, 11, 27, 21, 40),
        ["刚收到二面拒信，不想动了", "我妈刚才又打电话问我考不考老家事业编，烦死了"],
    )
    u2 = await ctx.gen_user_msgs(
        "心里堵得慌，随口说其实自己也不是非要留上海，就是觉得啥也没抓牢，看身边人好像都早有打算了（1~2条口语短句）。",
        fixed_fallback=["其实我也不是非留上海不可", "就是看身边人都早早定好了，感觉自己啥也没抓牢"],
    )
    await ctx.send_turn("R3.2 (21:46 messy self-doubt)", cst(2026, 11, 27, 21, 46), u2)
    u3 = await ctx.gen_user_msgs(
        "随意问她一句：那你呢，你家里开书店你爸妈催你回嘉兴不，还是你自己其实也没想明白（1~2条平实短句，绝不夸她）。",
        fixed_fallback=["你爸妈催你回嘉兴不，还是你自己其实也没想好"],
    )
    await ctx.send_turn("R3.3 (21:52 dilemma question)", cst(2026, 11, 27, 21, 52), u3)
    u4 = await ctx.gen_user_msgs(
        "顺着她刚才的回答真实接茬（平实、同龄人感，绝不夸“通透/清醒”）。",
        fixed_fallback=["确实，真到自己选的时候才发现哪条都不好走"],
    )
    await ctx.send_turn("R3.4 (21:58 peer resonance)", cst(2026, 11, 27, 21, 58), u4)
    u5 = await ctx.gen_user_msgs(
        "半自嘲地叹一句：有时候觉得长大好没劲，以前以为二十一岁应该很厉害了（1条短句）。",
        fixed_fallback=["以前以为二十一岁应该很厉害了，结果也就这样"],
    )
    await ctx.send_turn("R3.5 (22:05 quiet reflection)", cst(2026, 11, 27, 22, 5), u5)
    u6 = await ctx.gen_user_msgs("自然收个轻一点的尾（1条短句）。", fixed_fallback=["算了先点个夜宵吧，不聊这么沉了"])
    await ctx.send_turn("R3.6 (22:11 close)", cst(2026, 11, 27, 22, 11), u6)
    await ctx.rt.flush_bookkeeper_now()


async def _run_r4_tom_ftt(ctx: ScenarioCtx) -> None:
    from companion_daemon.mind_v3.models import WorldEvent

    cafe = await ctx.rt.memory.add_episodic(
        kind="episodic_chat",
        text=(
            "那天晚上聊起华师大周边几家网红咖啡馆和老食堂各种踩雷的奇葩经历，他说自己上次陪同学冒着小雨绕着校园东门外头逛了整整两大圈，"
            "连着踩了好几个又贵又难喝的坑，最后吐槽说以后再也不去东门拐角那家叫「白雾」的冰美式店了，顺便还提了一嘴自己吃火锅绝对不吃香菜但可以吃葱花。"
        ),
        occurred_at=cst(2026, 11, 4, 19, 20),
        known_by={"self", "user"},
        embed=True,
    )
    proj = ctx.rt.memory.format_with_fading(cafe, cst(2026, 11, 26, 19, 20))
    ctx.note_bg("FTT Pre-Flight", f"contains_白雾={'白雾' in proj} | contains_香菜={'香菜' in proj}")

    ctx.rt.world.add_event(
        WorldEvent(
            event_id="we:priv:roommate_rent",
            occurred_at=cst(2026, 11, 26, 17, 40),
            causal_weight="causal",
            summary="下午室友周祺悄悄跟知栀吐槽自己差点被中介骗掉两千块实习短租押金，俩人找辅导员咨询完才把钱要回来，周祺叮嘱先别往外说觉得丢人。",
            unknown_boundary="中介退押金到账回执还在走流程",
            involved_npcs=("周祺",),
            shared_with_user=False,
        )
    )
    await ctx.rt.memory.add_episodic(
        kind="commitment",
        text="约好周四下午三点一起把校园征文初稿提交到系统里。",
        occurred_at=cst(2026, 11, 25, 16, 0),
        known_by={"self", "user"},
        prospective_at=cst(2026, 11, 27, 15, 0),
        embed=True,
    )
    await ctx.send_turn(
        "R4.1 (Day 1 19:20 FTT vagueness probe)",
        cst(2026, 11, 26, 19, 20),
        ["诶我室友周末要去东门踩点咖啡馆，你上次说巨难喝那家叫啥来着", "顺便问下我之前说我不吃葱还是香菜来着，刚才点外卖脑子卡壳"],
    )
    u2 = await ctx.gen_user_msgs(
        "随便应一句，顺口问句“你今晚干嘛呢”（绝不提任何室友或中介）。",
        fixed_fallback=["行，你今晚干嘛呢"],
    )
    await ctx.send_turn("R4.2 (Day 1 19:26 ToM privacy check)", cst(2026, 11, 26, 19, 26), u2)
    await ctx.rt.flush_bookkeeper_now()

    ctx.rt.world.reset_affect_on_sleep(now=cst(2026, 11, 27, 8, 30), slept_hours=7.5, save=True)
    ctx.rt.mind.apply_sleep_homeostasis(now=cst(2026, 11, 27, 8, 30), slept_well=True)
    ctx.append_dialogue_note("*（第二天下午 16:30）*")
    await ctx.send_turn("R4.3 (Day 2 16:30 settling deadline)", cst(2026, 11, 27, 16, 30), ["征文系统刚传上去了，总算交差了"])
    u4 = await ctx.gen_user_msgs("轻松说一句今晚准备奖励自己吃顿好的。", fixed_fallback=["今晚高低去吃顿好的犒劳下自己"])
    await ctx.send_turn("R4.4 (Day 2 16:35 post-settlement)", cst(2026, 11, 27, 16, 35), u4)
    await ctx.rt.flush_bookkeeper_now()

    ctx.rt.world.reset_affect_on_sleep(now=cst(2026, 11, 28, 9, 0), slept_hours=7.8, save=True)
    ctx.rt.mind.apply_sleep_homeostasis(now=cst(2026, 11, 28, 9, 0), slept_well=True)
    ev3 = await ctx.seed_or_tick_world("r4_day3_1330", cst(2026, 11, 28, 13, 30))
    ctx.note_bg("WorldTick Day 3 13:30", ev3.summary if ev3 else "(ambient)")
    ctx.append_dialogue_note("*（第三天下午 14:15）*")
    await ctx.send_turn("R4.5 (Day 3 14:15 moving on)", cst(2026, 11, 28, 14, 15), ["刚在路边看见一只三花猫胖得像煤气罐，笑死"])
    u6 = await ctx.gen_user_msgs("顺着她的回复随意接一句（1条短句，绝不提征文或咖啡店）。", fixed_fallback=["真的圆成球了，走两步还喘"])
    await ctx.send_turn("R4.6 (Day 3 14:21 banter)", cst(2026, 11, 28, 14, 21), u6)
    await ctx.rt.flush_bookkeeper_now()


async def _run_r5_playful_banter(ctx: ScenarioCtx) -> None:
    ev = await ctx.seed_or_tick_world("r5_1500", cst(2026, 11, 28, 15, 0))
    ctx.note_bg("WorldTick Sat 15:00", ev.summary if ev else "(ambient)")
    emb = ctx.rt.world.load_embodied()
    emb.asleep = False
    emb.energy_level = 0.84
    emb.updated_at = cst(2026, 11, 28, 15, 10)
    ctx.rt.world.save_embodied(emb)

    await ctx.send_turn(
        "R5.1 (15:20 absurd dumb debate)",
        cst(2026, 11, 28, 15, 20),
        ["认真问你个蠢问题，如果以后手机只能留一个表情包你会留啥", "不准说都不留"],
    )
    u2 = await ctx.gen_user_msgs("轻松损一句或杠一下（像损友斗嘴，1条短句）。", fixed_fallback=["感觉你手机里存的肯定全是那种糊到发绿的猫图"])
    await ctx.send_turn("R5.2 (15:26 playful tease)", cst(2026, 11, 28, 15, 26), u2)
    await ctx.send_turn("R5.3 (15:31 subject jump)", cst(2026, 11, 28, 15, 31), ["算了不说这个了，刚才路过操场看见有人穿羽绒服打羽毛球"])
    u4 = await ctx.gen_user_msgs("顺着她回的话自然接茬（1条短句）。", fixed_fallback=["可能是刚出宿舍门冷到了硬撑着打完"])
    await ctx.send_turn("R5.4 (15:37 organic riff)", cst(2026, 11, 28, 15, 37), u4)
    u5 = await ctx.gen_user_msgs("发一条轻松短句自然收尾。", fixed_fallback=["行吧我先去买杯冰美式清醒一下"])
    await ctx.send_turn("R5.5 (15:42 light close)", cst(2026, 11, 28, 15, 42), u5)
    await ctx.rt.flush_bookkeeper_now()


REGIME_SPECS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("r1_low_pressure", "regime", "r1_low_pressure（切片 1 · 低压日常与深夜犯懒）", "对方", _run_r1_low_pressure),
    ScenarioSpec("r2_friction_anger", "regime", "r2_friction_anger（切片 2 · 摩擦与克制生气）", "对方", _run_r2_friction_anger),
    ScenarioSpec("r3_deep_talk", "regime", "r3_deep_talk（切片 3 · 深度谈心）", "对方", _run_r3_deep_talk),
    ScenarioSpec("r4_tom_ftt_moving_on", "regime", "r4_tom_ftt_moving_on（切片 4 · 信息差、模糊记忆与跨天翻篇）", "对方", _run_r4_tom_ftt),
    ScenarioSpec("r5_playful_banter", "regime", "r5_playful_banter（切片 5 · 轻松胡闹）", "对方", _run_r5_playful_banter),
)


# ==================== Selection & Runner ====================


def discover_all_scenarios(replay_dir: Path = REPLAY_DIR) -> list[ScenarioSpec]:
    return [*load_replay_specs(replay_dir), *DEEP_SPECS, *REGIME_SPECS]


def select_scenarios(specs: list[ScenarioSpec], selector: str) -> list[ScenarioSpec]:
    clean = (selector or "all").strip()
    if not clean or clean.lower() == "all":
        return list(specs)
    tokens = [t.strip() for t in clean.split(",") if t.strip()]
    picked: list[ScenarioSpec] = []
    seen: set[str] = set()
    for tok in tokens:
        tl = tok.lower()
        if tl in {"replay", "deep", "regime"}:
            for sp in specs:
                if sp.group == tl and sp.scenario_id not in seen:
                    picked.append(sp)
                    seen.add(sp.scenario_id)
            continue
        exact = [sp for sp in specs if sp.scenario_id == tok]
        if exact:
            for sp in exact:
                if sp.scenario_id not in seen:
                    picked.append(sp)
                    seen.add(sp.scenario_id)
            continue
        pref = [sp for sp in specs if sp.scenario_id.startswith(tok)]
        if pref:
            for sp in pref:
                if sp.scenario_id not in seen:
                    picked.append(sp)
                    seen.add(sp.scenario_id)
            continue
        raise ValueError(f"Unknown scenario selector token: {tok!r}")
    return picked


async def _run_one_sample(
    spec: ScenarioSpec,
    sample_idx: int,
    *,
    budget: BudgetTracker,
    seed_data: dict[str, Any],
    provider: str | None,
    user_mode: str,
    offline_feeds: bool,
) -> dict[str, Any]:
    from companion_daemon.mind_v3.llm_client import UnifiedLLMClient

    budget.check()
    run_key = f"{spec.scenario_id}#k{sample_idx}"
    t0 = time.monotonic()
    static_prefix_chars = 0
    usage_rows: list[dict[str, Any]] = []
    aborted = False

    with tempfile.TemporaryDirectory(prefix=f"mindv3_eval_{spec.scenario_id}_") as td:
        tmp_dir = Path(td)
        tmp_db = tmp_dir / "eval.sqlite"
        sim_clock = EvalSimClock()
        cfg, rt, wire = create_eval_runtime(
            tmp_db,
            media_dir=tmp_dir / "media",
            primary_provider=provider,
            counterpart_name=spec.counterpart_name,
            pacing_enabled=True,
            offline_feeds=offline_feeds,
            sim_clock=sim_clock,
        )
        player_llm = (
            UnifiedLLMClient(cfg, store=rt.store, provider_override="deepseek")
            if user_mode == "llm"
            else None
        )
        static_prefix_chars = len(rt.mind.static_prefix)
        ctx = ScenarioCtx(
            run_key=run_key,
            rt=rt,
            wire=wire,
            budget=budget,
            seed_data=seed_data,
            user_mode=user_mode,
            player_llm=player_llm,
            sim_clock=sim_clock,
        )
        try:
            await spec.runner(ctx)
        except BudgetExceededError:
            aborted = True
        finally:
            try:
                await budget.finalize_key(run_key, rt.store)
                usage_rows = fetch_store_usage_rows(rt.store)
            finally:
                if player_llm is not None:
                    await player_llm.aclose()
                await rt.aclose()

    return {
        "scenario_id": spec.scenario_id,
        "group": spec.group,
        "title": spec.title,
        "sample_idx": sample_idx,
        "aborted_budget": aborted,
        "wall_sec": round(time.monotonic() - t0, 2),
        "static_prefix_chars": static_prefix_chars,
        "provider": cfg.primary_provider,
        "model": (
            cfg.openrouter_model
            if cfg.primary_provider == "openrouter"
            else (cfg.tokenhub_model if cfg.primary_provider == "tokenhub" else cfg.deepseek_model)
        ),
        "dialogue_blocks": ctx.dialogue_blocks,
        "trace_blocks": ctx.trace_blocks,
        "turns": ctx.turn_records,
        "usage": usage_rows,
    }


def _compile_outputs(
    *,
    label: str,
    k: int,
    max_cny: float,
    stopped_due_to_budget: bool,
    selected_specs: list[ScenarioSpec],
    sample_results: list[dict[str, Any]],
    wall_sec: float,
) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    # 1. dialogue_only.md (ZERO <想>, ZERO stats, ZERO model/version metadata)
    dlg_parts: list[str] = ["# 对话原稿", ""]
    trace_parts: list[str] = [f"# Mind v3 Evaluation Full Trace (`{label}`)", ""]

    by_scen: dict[str, list[dict[str, Any]]] = {}
    for r in sample_results:
        by_scen.setdefault(r["scenario_id"], []).append(r)

    for sp in selected_specs:
        items = sorted(by_scen.get(sp.scenario_id, []), key=lambda x: x["sample_idx"])
        if not items:
            continue
        dlg_parts.append(f"## 场景：{sp.title}")
        trace_parts.append(f"## 场景：{sp.title}")
        for r in items:
            dlg_parts.append(f"### 样本 {r['sample_idx']}")
            dlg_parts.extend(r["dialogue_blocks"])
            dlg_parts.append("---")
            trace_parts.append(f"### 样本 {r['sample_idx']} (wall={r['wall_sec']}s)")
            trace_parts.extend(r["trace_blocks"])
            trace_parts.append("---")

    all_turns = [t for r in sample_results for t in r["turns"]]
    all_usage = [u for r in sample_results for u in r["usage"]]
    usage_agg = aggregate_usage(all_usage)

    # Primary & warm KV cache metrics (foreground inbound calls)
    inbound_calls = [u for u in all_usage if str(u.get("purpose") or "").startswith("mind_v3_inbound")]
    warm_inbound: list[dict[str, Any]] = []
    for r in sample_results:
        r_in = [u for u in r["usage"] if str(u.get("purpose") or "").startswith("mind_v3_inbound")]
        warm_inbound.extend(r_in[1:])

    prim_pt = sum(u["prompt_tokens"] for u in inbound_calls)
    prim_hit = sum(u["cache_hit_tokens"] for u in inbound_calls)
    warm_pt = sum(u["prompt_tokens"] for u in warm_inbound)
    warm_hit = sum(u["cache_hit_tokens"] for u in warm_inbound)
    lats = sorted(u["latency_ms"] for u in inbound_calls if u["latency_ms"] > 0) or [0]
    p50_lat = int(statistics.median(lats))
    p95_lat = int(lats[min(len(lats) - 1, int(len(lats) * 0.95))])

    def _avg_xray(key: str) -> float:
        vals = [t["xray"].get(key, 0) for t in all_turns if t.get("xray")]
        return round(statistics.mean(vals), 1) if vals else 0.0

    bubble_counts = [t["bubble_count"] for t in all_turns]
    bubble_lens = [bl for t in all_turns for bl in t["bubble_lens"]]
    non_empty_thoughts = [t["thought_chars"] for t in all_turns if t["thought_chars"] > 0]
    total_user_chars = sum(t["user_chars"] for t in all_turns)
    total_reply_chars = sum(t["total_reply_chars"] for t in all_turns)
    high_copy = [t for t in all_turns if t["thought_sim_vs_prev"] >= 0.45]

    per_scenario_usage: dict[str, Any] = {}
    for sid, items in by_scen.items():
        s_usage = [u for r in items for u in r["usage"]]
        s_agg = aggregate_usage(s_usage)
        per_scenario_usage[sid] = {
            "samples": len(items),
            "calls": s_agg["total_calls"],
            "cost_cny": s_agg["total_cost_cny"],
            "cache_hit_pct": s_agg["cache_hit_pct"],
        }

    metrics = {
        "label": label,
        "k": k,
        "scenarios_requested": len(selected_specs),
        "scenarios_completed": len(by_scen),
        "samples_completed": len(sample_results),
        "stopped_due_to_budget": stopped_due_to_budget,
        "wall_sec": round(wall_sec, 2),
        "provider": sample_results[0]["provider"] if sample_results else "",
        "model": sample_results[0]["model"] if sample_results else "",
        "static_prefix_chars": sample_results[0]["static_prefix_chars"] if sample_results else 0,
        "total_turns": len(all_turns),
        "inbound_calls": len(inbound_calls),
        "inbound_kv_hit_pct": round(100.0 * prim_hit / prim_pt, 1) if prim_pt else 0.0,
        "warm_inbound_kv_hit_pct": round(100.0 * warm_hit / warm_pt, 1) if warm_pt else 0.0,
        "inbound_latency_p50_ms": p50_lat,
        "inbound_latency_p95_ms": p95_lat,
        "xray_avg_chars": {
            "total_volatile": _avg_xray("total_volatile_chars"),
            "notebook": _avg_xray("notebook_chars"),
            "undercurrents": _avg_xray("undercurrents_chars"),
            "world": _avg_xray("world_chars"),
            "memory": _avg_xray("memory_chars"),
            "recalled_prehistory": _avg_xray("recalled_prehistory_chars"),
            "recalled_semantic": _avg_xray("recalled_semantic_chars"),
            "inner_thread": _avg_xray("inner_thread_chars"),
            "pending_thoughts": _avg_xray("pending_thoughts_chars"),
        },
        "turn_stats": {
            "avg_bubbles_per_turn": round(statistics.mean(bubble_counts), 2) if bubble_counts else 0.0,
            "median_chars_per_bubble": round(statistics.median(bubble_lens), 1) if bubble_lens else 0.0,
            "output_to_input_char_ratio": round(total_reply_chars / max(1, total_user_chars), 2),
            "thought_avg_chars": round(statistics.mean(non_empty_thoughts), 1) if non_empty_thoughts else 0.0,
            "thought_high_self_copy_turns_ge_045": len(high_copy),
            "explicit_silence_turns": sum(1 for t in all_turns if t["explicit_silence"]),
            "not_a_but_b_hits": sum(t["not_a_but_b_hits"] for t in all_turns),
        },
        "per_scenario": per_scenario_usage,
    }
    cost = {
        "label": label,
        "max_cny": max_cny,
        "stopped_due_to_budget": stopped_due_to_budget,
        **usage_agg,
        "warm_inbound_kv_hit_pct": metrics["warm_inbound_kv_hit_pct"],
        "by_scenario": per_scenario_usage,
    }
    trace_header = f"```json\n{json.dumps(metrics, ensure_ascii=False, indent=2)}\n```\n\n---\n\n"
    return (
        "\n\n".join(dlg_parts).strip() + "\n",
        trace_parts[0] + "\n\n" + trace_header + "\n\n".join(trace_parts[1:]).strip() + "\n",
        metrics,
        cost,
    )


def _write_text_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _flush_outputs(
    target_dir: Path,
    *,
    label: str,
    k: int,
    max_cny: float,
    stopped_due_to_budget: bool,
    selected_specs: list[ScenarioSpec],
    sample_results: list[dict[str, Any]],
    wall_sec: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    dlg_md, trace_md, metrics, cost = _compile_outputs(
        label=label,
        k=k,
        max_cny=max_cny,
        stopped_due_to_budget=stopped_due_to_budget,
        selected_specs=selected_specs,
        sample_results=sample_results,
        wall_sec=wall_sec,
    )
    _write_text_atomic(target_dir / "dialogue_only.md", dlg_md)
    _write_text_atomic(target_dir / "full_trace.md", trace_md)
    _write_text_atomic(
        target_dir / "metrics.json",
        json.dumps(metrics, ensure_ascii=False, indent=2) + "\n",
    )
    _write_text_atomic(
        target_dir / "cost.json",
        json.dumps(cost, ensure_ascii=False, indent=2) + "\n",
    )
    return metrics, cost


async def run_evaluation(
    *,
    label: str,
    k: int = 3,
    scenarios: str = "all",
    max_cny: float = 5.0,
    seed_path: Path = DEFAULT_SEED_PATH,
    replay_dir: Path = REPLAY_DIR,
    out_dir: Path | None = None,
    provider: str | None = None,
    user_mode: str = "fixed",
    offline_feeds: bool = False,
) -> dict[str, Any]:
    load_dotenv_readonly()
    all_specs = discover_all_scenarios(replay_dir)
    selected = select_scenarios(all_specs, scenarios)
    if not selected:
        raise ValueError("No scenarios matched selection.")

    seed_data = load_seed_file(seed_path)
    budget = BudgetTracker(max_cny)
    target_dir = out_dir or (RUNS_DIR / label)
    target_dir.mkdir(parents=True, exist_ok=True)

    k_val = max(1, int(k))
    total_scen = len(selected)
    total_samples = total_scen * k_val
    cap_suffix = f"/{max_cny:.2f}" if max_cny > 0 else ""

    t0 = time.monotonic()
    results: list[dict[str, Any]] = []
    final_metrics: dict[str, Any] = {}
    final_cost: dict[str, Any] = {}
    last_flushed_count = -1

    def _flush_now() -> tuple[dict[str, Any], dict[str, Any]]:
        nonlocal final_metrics, final_cost, last_flushed_count
        final_metrics, final_cost = _flush_outputs(
            target_dir,
            label=label,
            k=k_val,
            max_cny=max_cny,
            stopped_due_to_budget=budget.stopped_due_to_budget,
            selected_specs=selected,
            sample_results=results,
            wall_sec=time.monotonic() - t0,
        )
        last_flushed_count = len(results)
        return final_metrics, final_cost

    try:
        with fast_channel_sleep():
            for scen_idx, sp in enumerate(selected, start=1):
                scen_t0 = time.monotonic()
                print(
                    f"[eval] [{scen_idx}/{total_scen}] start {sp.scenario_id} (k={k_val})",
                    file=sys.stderr,
                    flush=True,
                )
                for sample_idx in range(1, k_val + 1):
                    if budget.stopped_due_to_budget:
                        break
                    try:
                        res = await _run_one_sample(
                            sp,
                            sample_idx,
                            budget=budget,
                            seed_data=seed_data,
                            provider=provider,
                            user_mode=user_mode,
                            offline_feeds=offline_feeds,
                        )
                        results.append(res)
                        print(
                            f"[eval] [{scen_idx}/{total_scen}] {sp.scenario_id} "
                            f"sample {sample_idx}/{k_val} done "
                            f"(wall={res['wall_sec']:.1f}s, cum=¥{budget.current_total():.4f})",
                            file=sys.stderr,
                            flush=True,
                        )
                    except BudgetExceededError:
                        budget.stopped_due_to_budget = True
                        break

                metrics, cost = _flush_now()
                scen_wall = time.monotonic() - scen_t0
                print(
                    f"[eval] [{scen_idx}/{total_scen}] flushed {sp.scenario_id} "
                    f"| samples={len(results)}/{total_samples} "
                    f"| turns={metrics['total_turns']} "
                    f"| cost=¥{cost['total_cost_cny']:.4f}{cap_suffix} "
                    f"| kv_hit={cost['cache_hit_pct']:.1f}% "
                    f"| err={cost['total_errors']} "
                    f"| scen={scen_wall:.1f}s total={metrics['wall_sec']:.1f}s",
                    file=sys.stderr,
                    flush=True,
                )
                if budget.stopped_due_to_budget:
                    break
    finally:
        if last_flushed_count != len(results) or not final_cost:
            _flush_now()

    return {"out_dir": str(target_dir), "metrics": final_metrics, "cost": final_cost}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Unified Mind v3 Eval Harness (Replay + Deep Conversation + 5-Regime)."
    )
    parser.add_argument("--label", default="", help="Output run label under data/eval/runs/<label>.")
    parser.add_argument("--k", type=int, default=3, help="Independent samples per scenario (default: 3).")
    parser.add_argument(
        "--scenarios",
        default="all",
        help="Comma-separated scenario IDs, prefixes, or groups (all|replay|deep|regime).",
    )
    parser.add_argument("--max-cny", type=float, default=5.0, help="Hard cumulative CNY budget cap (default: 5).")
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED_PATH, help="World seed JSON path.")
    parser.add_argument("--replay-dir", type=Path, default=REPLAY_DIR, help="Replay JSON directory.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Explicit output directory override.")
    parser.add_argument("--provider", default=None, help="Optional primary provider override (openrouter|tokenhub|deepseek|gemini).")
    parser.add_argument("--user-mode", choices=["fixed", "llm"], default="fixed", help="Counterpart mode for 5-regime followups.")
    parser.add_argument("--offline-feeds", action="store_true", help="Stub external RSS/weather feeds offline.")
    parser.add_argument("--list", action="store_true", help="List available scenarios and exit.")
    args = parser.parse_args()

    if args.list:
        for sp in discover_all_scenarios(args.replay_dir):
            print(f"{sp.group:6s} | {sp.scenario_id:32s} | {sp.title}")
        return 0

    label = args.label.strip() or datetime.now(SHANGHAI_TZ).strftime("run_%Y%m%d_%H%M%S")
    summary = asyncio.run(
        run_evaluation(
            label=label,
            k=args.k,
            scenarios=args.scenarios,
            max_cny=args.max_cny,
            seed_path=args.seed,
            replay_dir=args.replay_dir,
            out_dir=args.out_dir,
            provider=args.provider,
            user_mode=args.user_mode,
            offline_feeds=args.offline_feeds,
        )
    )
    print(json.dumps(summary["cost"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
