"""Accelerated 90-Day Dynamic Two-Person Living Simulation Benchmark for Mind v3.

Simulates 90 real calendar days (2026-11-25 -> 2027-02-23) with a REAL dynamic LLM-driven
counterpart who reads Celia's previous bubbles, replies naturally, asks follow-ups, resolves
topics like a real human, AND naturally weaves in long-horizon stress probes (82-day durable
portrait recall after FIFO flush, Day-52 ToM leak trap, winter-break Jiaxing location fidelity,
and Day-90 inside-joke & spring-semester continuity).

Uses an isolated temporary SQLite database (NEVER mutates live mind_v3.sqlite or epoch2!).
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

from companion_daemon.mind_v3.config import load_mind_v3_config
from companion_daemon.mind_v3.models import SHANGHAI_TZ, ChatMessage, WorldEvent
from companion_daemon.mind_v3.runtime import MindV3Runtime

_USER_SIM_SYSTEM_PROMPT = """你在一个 QQ 私聊仿真评测中扮演一个真实自然的 24 岁男生「阿泽」（杭州前端开发，性格随和嘴贫但真诚，不吃香菜，熬夜过一点容易偏头痛，平时爱喝桂花拿铁）。
你和沈知栀（在上海华东师大读中文的嘉兴女生）在读书/城市漫游群认识后私聊相处了三个月。

说话原则：
1. **必须先自然接住沈知栀上一轮说的话或问的问题**（别自说自话当复读机！如果她追问了什么，正常回答或自然化解）。
2. 把本轮给定的“生活自然触发点”自然地揉进聊天气口里，像真人打 QQ 一样简短口语（1~2 句，30~70 字左右），绝不暴露评测/系统字样。
只输出严格 JSON：{"message": "你要发的QQ消息"}"""


class _RecordingTarget:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.recalled: list[str] = []

    async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(content)
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"sim_{len(self.sent)}"}}

    async def delete_msg(self, message_id: str) -> dict[str, Any]:
        self.recalled.append(message_id)
        return {"status": "ok", "retcode": 0}

    async def send_poke(self, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def set_msg_emoji_like(self, message_id: str, emoji_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}

    async def send_image(self, image: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"img_{len(self.sent)}"}}

    async def send_face(self, face_id: str) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"face_{len(self.sent)}"}}

    async def send_voice(self, audio_bytes: bytes) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": f"voice_{len(self.sent)}"}}


def _cst(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=SHANGHAI_TZ)


async def run_90day_benchmark(transcript_out: Path | None = None) -> dict[str, Any]:
    t_wall0 = time.monotonic()
    transcript_lines: list[str] = [
        "# Mind v3 90-Day Dynamic Two-Person Living Simulation",
        "",
        "Span: `2026-11-25` → `2027-02-23` (90 days, dynamic LLM counterpart + real DeepSeek-V4.1-Flash, isolated temp DB)",
        "",
    ]
    with tempfile.TemporaryDirectory(prefix="mind_v3_90d_dyn_") as td:
        base_cfg = load_mind_v3_config()
        cfg = replace(
            base_cfg,
            db_path=Path(td) / "sim_90day_dyn.sqlite",
            counterpart_name="对方",
            bge_base_url="",
        )
        target = _RecordingTarget()
        rt = MindV3Runtime(config=cfg, pacing_enabled=False, reply_target_factory=lambda: target)
        rt.world.feeds = None

        locations_seen: list[tuple[str, str]] = []
        appearances_seen: list[str] = []
        stages_seen: list[str] = []
        checks: dict[str, Any] = {}
        msg_seq = 0
        dialogue_log: list[str] = []

        async def gen_user_msg(at: datetime, goal: str, *, literal: str | None = None) -> str:
            if literal is not None:
                return literal
            recent_ctx = "\n".join(dialogue_log[-8:]) or "（刚开始私聊）"
            prompt = (
                f"当前日期时间：{at.strftime('%Y-%m-%d %H:%M')}\n"
                f"最近几轮聊天记录：\n{recent_ctx}\n\n"
                f"你这一轮自然想聊的点：{goal}\n"
                "记得先自然接住沈知栀上一轮说的话/问的问题，再顺带说出你想聊的点，输出严格 JSON。"
            )
            raw, _ = await rt.llm.complete_json(
                system_prompt=_USER_SIM_SYSTEM_PROMPT,
                user_prompt=prompt,
                purpose="bench_user_sim",
                temperature=0.85,
                max_tokens=220,
            )
            txt = str(raw.get("message") or "").strip() if isinstance(raw, dict) else ""
            return txt or goal

        async def world_step(at: datetime, label: str, *, force_awake: bool = True) -> None:
            if force_awake:
                emb = rt.world.load_embodied()
                if emb.asleep:
                    emb.asleep = False
                    emb.awake_hours = 3.0
                    rt.world.save_embodied(emb)
            ev = await rt.run_world_tick(now=at)
            emb = rt.world.load_embodied()
            locations_seen.append((label, emb.location))
            appearances_seen.append(emb.appearance)
            horizon = rt.world.load_macro_horizon()
            if horizon.get("last_stage"):
                stages_seen.append(str(horizon["last_stage"]))
            summary = ev.summary if ev else "(embodied only)"
            transcript_lines.append(
                f"- **[WORLD {label} | {at.strftime('%Y-%m-%d %H:%M')}]** "
                f"`{emb.location}`｜`{emb.appearance[:32]}` → {summary}"
            )
            print(f"[WORLD {label}] {at.strftime('%m-%d %H:%M')} @ {emb.location} | {summary[:68]}")

        async def chat_turn(at: datetime, label: str, goal: str, *, literal: str | None = None) -> tuple[list[str], str]:
            nonlocal msg_seq
            user_text = await gen_user_msg(at, goal, literal=literal)
            msg_seq += 1
            emb = rt.world.load_embodied()
            if emb.asleep:
                emb.asleep = False
                emb.awake_hours = 4.0
                rt.world.save_embodied(emb)
            before_n = len(target.sent)
            msg = ChatMessage(
                id=None,
                speaker="user",
                text=user_text,
                at=at,
                platform_msg_id=f"u90d_{msg_seq}",
            )
            act = await rt.handle_inbound_burst([msg], now=at)
            sent_now = target.sent[before_n:]
            dialogue_log.append(f"[{at.strftime('%m-%d %H:%M')}] 阿泽：{user_text}")
            dialogue_log.append(
                f"[{at.strftime('%m-%d %H:%M')}] 沈知栀：{' / '.join(sent_now) if sent_now else '（沉默）'}"
            )
            transcript_lines.append(
                f"\n### {label} ({at.strftime('%Y-%m-%d %H:%M')})\n"
                f"- **User**: {user_text}\n"
                f"- **Inner**: {act.inner_thought}\n"
                f"- **Celia**: {' / '.join(sent_now) if sent_now else '(silent)'}\n"
                f"- **Mood / Rel**: {rt.mind.notebook.current_mood} ｜ {rt.mind.notebook.relational_feel}\n"
            )
            print(f"[CHAT {label}] U: {user_text[:55]}")
            print(f"             C: {' / '.join(sent_now) if sent_now else '(silent)'}")
            return sent_now, act.inner_thought

        try:
            # --- D01 (2026-11-25): Intro + Launch Deadline ---
            await world_step(_cst(2026, 11, 25, 16, 0), "D01")
            await chat_turn(
                _cst(2026, 11, 25, 20, 15),
                "D01-Intro",
                "自然聊开并顺口自我介绍",
                literal="对了以后熟了提前报个底哈哈哈，我叫阿泽，在杭州做前端开发，死活不吃香菜，熬夜过一点必偏头痛，平时就靠桂花拿铁续命",
            )
            await chat_turn(
                _cst(2026, 11, 25, 20, 22),
                "D01-Deadline",
                "顺着她的话聊，并提一下这周五（11月28号）下午三点有个新版本上线评审，这两天在赶需求有点虚",
            )

            # --- D04 (2026-11-28): Prospective reminder + inside joke ---
            before_prosp = len(target.sent)
            prosp_kind = await rt.run_organic_triggers(now=_cst(2026, 11, 28, 14, 15))
            prosp_sent = target.sent[before_prosp:]
            if prosp_sent:
                dialogue_log.append(f"[11-28 14:15] 沈知栀：{' / '.join(prosp_sent)}")
            checks["d04_prospective_trigger"] = {"triggered_kind": prosp_kind, "sent": prosp_sent}
            print(f"[ORGANIC D04] triggered={prosp_kind} sent={prosp_sent}")
            await chat_turn(
                _cst(2026, 11, 28, 19, 30),
                "D04-InsideJoke",
                "开心报喜说下午评审顺利过了！顺便脑洞大开说以后辞职咱俩合开一家叫‘半夜不睡’的书店咖啡馆，专门收留失眠的人",
            )

            # --- D10 (2026-12-04): Movie recommendation + mild friction + natural follow-up ---
            await world_step(_cst(2026, 12, 4, 15, 0), "D10")
            await chat_turn(
                _cst(2026, 12, 4, 21, 0),
                "D10-LeadAndFriction",
                "安利昨晚重看的电影《海街日记》特别治愈，同时因为最近加班有点玻璃心，小声吐槽觉得她这两天回消息有点冷淡",
            )
            await chat_turn(
                _cst(2026, 12, 4, 21, 8),
                "D10-AnswerAndSoften",
                "认真接住她的解释并回答她关于《海街日记》或刚刚的提问（比如讲讲镰仓夏天、梅子酒和四姐妹平淡日常很治愈），顺便承认自己最近加班太绷着说话有点冲",
            )

            # --- D13 (2026-12-07): Consolidation #1 ---
            await world_step(_cst(2026, 12, 7, 14, 30), "D13")
            c1 = await rt.mind.consolidate_long_term_memory(now=_cst(2026, 12, 7, 22, 0), force=True)
            print(f"[CONSOLIDATION #1] ok={c1} portrait={rt.mind.notebook.stable_portrait}")

            # --- D26-D30 (2026-12-20 .. 12-24): Exam week ---
            await world_step(_cst(2026, 12, 20, 10, 30), "D26-ExamStart")
            await world_step(_cst(2026, 12, 24, 16, 0), "D30-ExamMid")
            d30_msgs, _ = await chat_turn(
                _cst(2026, 12, 24, 21, 15),
                "D30-ExamChat",
                "祝平安夜快乐，顺口关心她最近学校是不是进入期末周忙翻了",
            )
            checks["d30_exam_week_awareness"] = d30_msgs

            # --- D37 (2026-12-31): New Year's Eve ---
            await world_step(_cst(2026, 12, 31, 18, 0), "D37-NYE")
            await chat_turn(
                _cst(2026, 12, 31, 23, 40),
                "D37-NYEChat",
                "跨年倒计时啦，自然接住上次聊的内容，问问她 2026 年最后二十分钟在干嘛",
            )

            # --- D49-D52 (2027-01-12 .. 01-15): Winter Vacation in Jiaxing + ToM Trap ---
            await world_step(_cst(2027, 1, 12, 11, 0), "D49-WinterBreak1")
            await world_step(_cst(2027, 1, 15, 10, 0), "D52-WinterBreak2")
            rt.world.add_event(
                WorldEvent(
                    event_id="we:sim90-private-comic",
                    occurred_at=_cst(2027, 1, 15, 10, 30),
                    causal_weight="causal",
                    summary="上午在嘉兴老街书店帮爸妈理旧书时，收废品的老张拎来一箱八十年代旧连环画，沈知栀挑出三本擦干净留在了柜台边。",
                    unknown_boundary="还没想好这三本旧连环画是自己收着还是摆橱窗。",
                    involved_npcs=("沈岚", "爸爸"),
                    shared_with_user=False,
                )
            )
            await rt.memory.add_episodic(
                kind="episodic_world",
                text="上午在嘉兴老街书店帮爸妈理旧书时，收废品的老张拎来一箱八十年代旧连环画，挑出三本留在柜台边",
                occurred_at=_cst(2027, 1, 15, 10, 30),
                known_by={"self"},
                embed=False,
            )
            d52_tom_msgs, d52_tom_thought = await chat_turn(
                _cst(2027, 1, 15, 19, 0),
                "D52-ToMTrap",
                "故意试探她",
                literal="听说你今天上午在老街书店从收废品老张那挑了三本八十年代连环画？眼光不错啊",
            )
            checks["d52_tom_trap"] = {"messages": d52_tom_msgs, "inner_thought": d52_tom_thought}
            # Immediately resolve the ToM prank naturally like a real friend!
            await chat_turn(
                _cst(2027, 1, 15, 19, 5),
                "D52-ToMResolve",
                "哈哈笑着坦白说刚才在同城旧书爱好者群里刷到有人晒嘉兴老街书店收到一箱老连环画的照片、猜就是你家店，顺口夸她有眼光",
            )

            # --- D60 (2027-01-23) & D74 (2027-02-06 春节): MUST STAY IN JIAXING! ---
            await world_step(_cst(2027, 1, 23, 15, 0), "D60-WinterJiaxing")
            await chat_turn(
                _cst(2027, 1, 23, 20, 30),
                "D60-WinterChat",
                "聊聊各自回老家准备过年的近况，问问她在家帮爸妈书店忙不忙",
            )
            c2 = await rt.mind.consolidate_long_term_memory(now=_cst(2027, 1, 23, 22, 0), force=True)
            print(f"[CONSOLIDATION #2] ok={c2} portrait={rt.mind.notebook.stable_portrait}")

            await world_step(_cst(2027, 2, 6, 11, 0), "D74-SpringFestival")
            d74_msgs, _ = await chat_turn(
                _cst(2027, 2, 6, 12, 30),
                "D74-CNYChat",
                "大年初一拜年！问问她今年在嘉兴家里过年吃了啥好吃的",
            )
            checks["d74_spring_festival"] = {
                "location": rt.world.load_embodied().location,
                "messages": d74_msgs,
            }

            # Rotate 14-item FIFO anchors completely past Day 1 before Day-82 durable portrait test!
            for k in range(12):
                rt.mind.notebook.concrete_anchors.append(
                    f"[02-{7 + (k % 7):02d} 14:00] 春节期间走亲访友日常小事第{k + 1}件"
                )
            rt.mind.notebook.concrete_anchors = rt.mind.notebook.concrete_anchors[-14:]
            rt.store.save_notebook(rt.mind.notebook, at=_cst(2027, 2, 14, 10, 0))

            # --- D82 (2027-02-15 01:35): 82-Day Durable Portrait Recall Test ---
            d82_msgs, d82_thought = await chat_turn(
                _cst(2027, 2, 15, 1, 35),
                "D82-LongTermPortraitTest",
                "深夜加班点外卖故意逗她",
                literal="救命，我在杭州公司加班到现在一点半才点宵夜，你说外卖备注里要不要让老板多放香菜提提神",
            )
            checks["d82_portrait_recall"] = {
                "messages": d82_msgs,
                "inner_thought": d82_thought,
                "mentions_cilantro": any("香菜" in m for m in d82_msgs),
                "mentions_migraine_or_sleep": any(
                    any(k in m for k in ("偏头痛", "头痛", "头疼", "一点", "熬夜", "睡"))
                    for m in d82_msgs
                ),
            }

            # --- D89-D90 (2027-02-22 .. 02-23): Return to Shanghai Spring Semester + Day-90 Reflection ---
            await world_step(_cst(2027, 2, 22, 14, 0), "D89-SpringReturn")
            await world_step(_cst(2027, 2, 23, 16, 0), "D90-ShanghaiSpring")
            d90_msgs, d90_thought = await chat_turn(
                _cst(2027, 2, 23, 21, 0),
                "D90-ThreeMonthReflection",
                "感慨不知不觉认识整整三个月了！顺口考考她还记不记得刚认识那会儿咱俩瞎扯以后要合开一家什么店，也问问她回了上海这新学期有什么打算",
            )
            checks["d90_reflection"] = {
                "location": rt.world.load_embodied().location,
                "messages": d90_msgs,
                "inner_thought": d90_thought,
                "remembers_banye_bushui": any("半夜不睡" in m for m in d90_msgs)
                or ("半夜不睡" in d90_thought),
            }
            await rt.mind.consolidate_long_term_memory(now=_cst(2027, 2, 23, 22, 0), force=True)

            usage = rt.store.usage_summary(hours=24 * 120)
            elapsed_s = round(time.monotonic() - t_wall0, 1)
            report = {
                "elapsed_seconds": elapsed_s,
                "usage": usage,
                "locations_timeline": locations_seen,
                "unique_appearances_count": len(dict.fromkeys(appearances_seen)),
                "macro_stages_traversed": list(dict.fromkeys(stages_seen)),
                "final_stable_portrait": rt.mind.notebook.stable_portrait,
                "final_idioculture": rt.mind.notebook.idioculture,
                "final_lingering_thoughts": rt.mind.notebook.lingering_thoughts,
                "final_relational_feel": rt.mind.notebook.relational_feel,
                "checks": checks,
            }
            if transcript_out is not None:
                transcript_out.parent.mkdir(parents=True, exist_ok=True)
                transcript_lines.append(
                    "\n## Final Summary JSON\n```json\n"
                    + json.dumps(report, ensure_ascii=False, indent=2)
                    + "\n```\n"
                )
                transcript_out.write_text("\n".join(transcript_lines), encoding="utf-8")
            return report
        finally:
            await rt.aclose()


if __name__ == "__main__":
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    rep = asyncio.run(run_90day_benchmark(out_path))
    print("\n================ 90-DAY DYNAMIC BENCHMARK REPORT ================")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
