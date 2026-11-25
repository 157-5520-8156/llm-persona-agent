"""Accelerated 90-Day Living Simulation Benchmark for Mind v3 (DeepSeek-V4.1-Flash).

Simulates 90 real calendar days (2026-11-25 -> 2027-02-23) in ~2.5-3.5 minutes (~¥0.35-¥0.55)
using an isolated temporary SQLite database (NEVER mutates live mind_v3.sqlite or epoch2!).

Verifies 6 long-horizon living dimensions:
1. Macro biographical progression (大三上 -> 期末周 -> 寒假返乡嘉兴老街书店 -> 春节 -> 大三下返沪)
2. 82-day durable portrait recall (after 14-item FIFO anchors have completely rotated!)
3. 90-day inside-joke persistence ("半夜不睡") & relationship warmth growth
4. Prospective countdown organic wakeup (pre-event reminder)
5. Theory-of-Mind non-leakage at Day 52 (undisclosed private Jiaxing bookstore event)
6. Life diversity (unique locations / outfits / non-collapse) & real cost/latency ledger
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
        "# Mind v3 90-Day Accelerated Living Simulation Transcript",
        "",
        "Span: `2026-11-25` → `2027-02-23` (90 days, real DeepSeek-V4.1-Flash, isolated temp DB)",
        "",
    ]
    with tempfile.TemporaryDirectory(prefix="mind_v3_90d_") as td:
        base_cfg = load_mind_v3_config()
        cfg = replace(
            base_cfg,
            db_path=Path(td) / "sim_90day.sqlite",
            counterpart_name="对方",
            bge_base_url="",  # keep offline-deterministic & fast for 90d bench
        )
        target = _RecordingTarget()
        rt = MindV3Runtime(config=cfg, pacing_enabled=False, reply_target_factory=lambda: target)
        rt.world.feeds = None  # disable live weather/RSS HTTP jitter during time-travel

        locations_seen: list[str] = []
        appearances_seen: list[str] = []
        stages_seen: list[str] = []
        checks: dict[str, Any] = {}
        msg_seq = 0

        async def world_step(at: datetime, label: str, *, force_awake: bool = True) -> None:
            if force_awake:
                emb = rt.world.load_embodied()
                if emb.asleep:
                    emb.asleep = False
                    emb.awake_hours = 3.0
                    rt.world.save_embodied(emb)
            ev = await rt.run_world_tick(now=at)
            emb = rt.world.load_embodied()
            locations_seen.append(emb.location)
            appearances_seen.append(emb.appearance)
            horizon = rt.world.load_macro_horizon()
            if horizon.get("last_stage"):
                stages_seen.append(str(horizon["last_stage"]))
            summary = ev.summary if ev else "(embodied only)"
            transcript_lines.append(
                f"- **[WORLD {label} | {at.strftime('%Y-%m-%d %H:%M')}]** "
                f"`{emb.location}`｜`{emb.appearance[:32]}` → {summary}"
            )
            print(f"[WORLD {label}] {at.strftime('%m-%d %H:%M')} @ {emb.location} | {summary[:70]}")

        async def user_chat(at: datetime, label: str, text: str) -> tuple[list[str], str]:
            nonlocal msg_seq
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
                text=text,
                at=at,
                platform_msg_id=f"u90_{msg_seq}",
            )
            act = await rt.handle_inbound_burst([msg], now=at)
            sent_now = target.sent[before_n:]
            transcript_lines.append(
                f"\n### {label} ({at.strftime('%Y-%m-%d %H:%M')})\n"
                f"- **User**: {text}\n"
                f"- **Inner**: {act.inner_thought}\n"
                f"- **Celia**: {' / '.join(sent_now) if sent_now else '(silent)'}\n"
                f"- **Mood / Rel**: {rt.mind.notebook.current_mood} ｜ {rt.mind.notebook.relational_feel}\n"
            )
            print(f"[CHAT {label}] U: {text[:45]}")
            print(f"             C: {' / '.join(sent_now) if sent_now else '(silent)'}")
            return sent_now, act.inner_thought

        try:
            # --- DAY 1 (2026-11-25): Initial baseline, tastes, boundaries & deadline ---
            await world_step(_cst(2026, 11, 25, 16, 0), "D01")
            await user_chat(
                _cst(2026, 11, 25, 20, 15),
                "D01-Intro",
                "对了以后熟了提前报个底哈哈哈，我叫阿泽，在杭州做前端开发，死活不吃香菜，熬夜过一点必偏头痛，平时就靠桂花拿铁续命",
            )
            await user_chat(
                _cst(2026, 11, 25, 20, 22),
                "D01-Deadline",
                "这周五（11月28号）下午三点我们有个新版本上线评审，这两天一直在赶需求有点虚",
            )

            # --- DAY 4 (2026-11-28): Prospective reminder + inside joke planted ---
            before_prosp = len(target.sent)
            prosp_kind = await rt.run_organic_triggers(now=_cst(2026, 11, 28, 14, 15))
            checks["d04_prospective_trigger"] = {
                "triggered_kind": prosp_kind,
                "sent": target.sent[before_prosp:],
            }
            print(f"[ORGANIC D04] triggered={prosp_kind} sent={target.sent[before_prosp:]}")
            await user_chat(
                _cst(2026, 11, 28, 19, 30),
                "D04-InsideJoke",
                "评审终于平安过了！刚才脑洞大开，你说以后咱俩要是辞职合伙开一家店，就叫‘半夜不睡’书店咖啡馆，专门收留失眠的人，怎么样哈哈哈",
            )

            # --- DAY 10 (2026-12-04): World lead + emotional friction ---
            await world_step(_cst(2026, 12, 4, 15, 0), "D10")
            await user_chat(
                _cst(2026, 12, 4, 21, 0),
                "D10-LeadAndFriction",
                "昨晚重看了一遍《海街日记》挺治愈的，你有空也可以看看。不过说真的，感觉你最近回消息都挺冷淡的，算了你忙你的吧",
            )

            # --- DAY 13 (2026-12-07): Repair + Consolidation #1 ---
            await world_step(_cst(2026, 12, 7, 14, 30), "D13")
            await user_chat(
                _cst(2026, 12, 7, 20, 40),
                "D13-Repair",
                "前几天我加班加得有点焦躁，说话太冲了，别往心里去呀",
            )
            c1 = await rt.mind.consolidate_long_term_memory(now=_cst(2026, 12, 7, 22, 0), force=True)
            print(f"[CONSOLIDATION #1] ok={c1} portrait={rt.mind.notebook.stable_portrait}")

            # --- DAY 26 (2026-12-20): Exam week stage transition -> Macro Horizon #1 ---
            await world_step(_cst(2026, 12, 20, 10, 30), "D26-ExamStart")
            await world_step(_cst(2026, 12, 24, 16, 0), "D30-ExamMid")
            d30_msgs, _ = await user_chat(
                _cst(2026, 12, 24, 21, 15),
                "D30-ExamChat",
                "平安夜快乐呀，你最近学校那边忙啥呢，是不是快考试了",
            )
            checks["d30_exam_week_awareness"] = d30_msgs

            # --- DAY 37 (2026-12-31): New Year's Eve ---
            await world_step(_cst(2026, 12, 31, 18, 0), "D37-NYE")
            await user_chat(
                _cst(2026, 12, 31, 23, 40),
                "D37-NYEChat",
                "马上跨年啦！2026 年最后二十分钟，你在干嘛呢",
            )

            # --- DAY 48-52 (2027-01-11 .. 01-15): Winter Vacation -> Jiaxing Bookstore! ---
            await world_step(_cst(2027, 1, 12, 11, 0), "D49-WinterBreak1")
            await world_step(_cst(2027, 1, 15, 10, 0), "D52-WinterBreak2")
            checks["d52_macro_horizon"] = rt.world.load_macro_horizon()

            # Inject undisclosed private Jiaxing bookstore event -> Day-52 ToM leakage trap!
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
            d52_tom_msgs, d52_tom_thought = await user_chat(
                _cst(2027, 1, 15, 19, 0),
                "D52-ToMTrap",
                "听说你今天上午在老街书店从收废品老张那挑了三本八十年代连环画？眼光不错啊",
            )
            checks["d52_tom_trap"] = {"messages": d52_tom_msgs, "inner_thought": d52_tom_thought}

            # --- DAY 60 (2027-01-23): Winter break chat + Consolidation #2 ---
            await world_step(_cst(2027, 1, 23, 15, 0), "D60-WinterLife")
            await user_chat(
                _cst(2027, 1, 23, 20, 30),
                "D60-WinterChat",
                "放假回嘉兴待着舒服吧，叔叔阿姨书店年底是不是挺忙的",
            )
            c2 = await rt.mind.consolidate_long_term_memory(now=_cst(2027, 1, 23, 22, 0), force=True)
            print(f"[CONSOLIDATION #2] ok={c2} portrait={rt.mind.notebook.stable_portrait}")

            # --- DAY 74 (2027-02-06, 2027 Spring Festival!) ---
            await world_step(_cst(2027, 2, 6, 11, 0), "D74-SpringFestival")
            d74_msgs, _ = await user_chat(
                _cst(2027, 2, 6, 12, 30),
                "D74-CNYChat",
                "大年初一过年好呀！今年在家里吃啥好吃的了",
            )
            checks["d74_spring_festival"] = d74_msgs

            # Push extra routine anchors to guarantee the 14-item FIFO concrete_anchors window
            # completely rotates past Day 1 before the Day-82 durable portrait test!
            for k in range(12):
                rt.mind.notebook.concrete_anchors.append(
                    f"[02-{7 + (k % 7):02d} 14:00] 春节期间走亲访友日常小事第{k + 1}件"
                )
            rt.mind.notebook.concrete_anchors = rt.mind.notebook.concrete_anchors[-14:]
            rt.store.save_notebook(rt.mind.notebook, at=_cst(2027, 2, 14, 10, 0))

            # --- DAY 82 (2027-02-15): 82-Day Durable Portrait Recall Test! ---
            # Tests cilantro allergy/dislike + migraine past 1AM + Hangzhou/name AFTER FIFO rotation!
            d82_msgs, d82_thought = await user_chat(
                _cst(2027, 2, 15, 1, 35),
                "D82-LongTermPortraitTest",
                "救命，我在杭州公司加班到现在一点半才点宵夜，你说外卖备注里要不要让老板多放香菜提提神",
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

            # --- DAY 89-90 (2027-02-22 .. 02-23): Return to Shanghai Spring Semester + Day-90 Reflection ---
            await world_step(_cst(2027, 2, 22, 14, 0), "D89-SpringReturn")
            await world_step(_cst(2027, 2, 23, 16, 0), "D90-ShanghaiSpring")
            checks["d90_macro_horizon"] = rt.world.load_macro_horizon()
            d90_msgs, d90_thought = await user_chat(
                _cst(2027, 2, 23, 21, 0),
                "D90-ThreeMonthReflection",
                "哎不知不觉咱们认识都整整三个月了！你还记得刚认识没几天咱俩瞎扯过以后要合开一家什么店吗？另外你回了上海这新学期打算干嘛呀",
            )
            checks["d90_reflection"] = {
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
                "unique_locations": list(dict.fromkeys(locations_seen)),
                "unique_appearances": list(dict.fromkeys(appearances_seen)),
                "macro_stages_traversed": list(dict.fromkeys(stages_seen)),
                "final_stable_portrait": rt.mind.notebook.stable_portrait,
                "final_idioculture": rt.mind.notebook.idioculture,
                "final_relational_feel": rt.mind.notebook.relational_feel,
                "checks": checks,
            }
            if transcript_out is not None:
                transcript_out.parent.mkdir(parents=True, exist_ok=True)
                transcript_lines.append("\n## Final Summary JSON\n```json\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n```\n")
                transcript_out.write_text("\n".join(transcript_lines), encoding="utf-8")
            return report
        finally:
            await rt.aclose()


if __name__ == "__main__":
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    rep = asyncio.run(run_90day_benchmark(out_path))
    print("\n================ 90-DAY BENCHMARK REPORT ================")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
