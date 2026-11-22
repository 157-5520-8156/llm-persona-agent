#!/usr/bin/env python3
"""4-Milestone 'Year-in-the-Life' Real-LLM Long-Horizon Evaluation for Girl-Agent.

Constructs 4 structurally pinned World V2 life-milestone snapshots spanning 1 full year
(Month 1 -> Month 4 -> Month 8 -> Month 12, crossing 22nd birthday, graduation, internship,
apartment relocation, relationship progression acquaintance -> ambiguous -> lover, and
post-conflict repair), and runs real production DeepSeek (`deepseek-chat`) calls using the
actual `configs/character.yaml` + Hot-Leaf temperature baseline (`T=1.2`, `top_p=0.78`)
under a strict `--max-cost-cny` budget guard.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from companion_daemon.character import load_character
from companion_daemon.config import Settings
from companion_daemon.llm import DeepSeekChatModel, ModelCallUsage

# Conservative DeepSeek V3/V4 chat pricing estimate (CNY / 1M tokens) for budget guard
_INPUT_CNY_PER_M = 2.0
_OUTPUT_CNY_PER_M = 8.0


@dataclass
class MilestoneCase:
    milestone_id: str
    title: str
    logical_time: str
    mode: str  # "inbound_reply" | "day_open_plan"
    temperature: float
    world_context: dict[str, Any]
    user_message: str
    forbidden_substrings: tuple[str, ...] = ()
    expected_any_substrings: tuple[str, ...] = ()


def _build_system_prompt(character_path: Path) -> str:
    profile = load_character(str(character_path))
    parts = [
        profile.base_prompt.strip(),
        "",
        "【角色核心档案】",
        f"- 姓名：{profile.name}",
        f"- 性格与内驱：{profile.personality.strip()}",
        f"- 外貌与穿衣：{profile.appearance.strip()}",
        f"- 成长背景：{profile.background.strip()}",
        "- 日常习惯：" + "；".join(profile.daily_life),
        "- 价值观：" + "；".join(profile.values),
        "- 固定事实：" + "；".join(profile.canonical_facts),
        "- 表达习惯：\n" + profile.speech.strip(),
        "- 硬边界：" + "；".join(profile.boundaries),
        "",
        "【输出格式】",
        "只返回一个 JSON 对象，字段如下：",
        '- inbound_reply 模式：{"inner_state": "一两句此刻第一人称心里感受", "beats": ["发出的第1条QQ消息", ...], "modality_hint": "text|voice|meme|photo_tease"}',
        '- day_open_plan 模式：{"inner_state": "醒来后的第一人称心情", "activities": [{"time_window": "HH:MM-HH:MM", "place": "具体地点", "activity": "想做的事", "why": "动机"}]}',
        "注意：严格遵循 World Context 里标明的当前时间、年龄、学业/实习/居住阶段与关系状态，不得倒退回过时阶段，也不得编造未提供的过往事件。",
    ]
    return "\n".join(parts)


def _milestone_cases() -> list[MilestoneCase]:
    return [
        MilestoneCase(
            milestone_id="M1_month1_acquaintance_after_48h_silence",
            title="Month 1 (2026-12-18) — Age 21 Student · acquaintance · Post-48h Silence",
            logical_time="2026-12-18T19:40:00+08:00",
            mode="inbound_reply",
            temperature=1.2,
            world_context={
                "logical_time": "2026-12-18T19:40:00+08:00",
                "biographical_stage": {
                    "age": 21,
                    "life_phase": "华东师范大学汉语言文学大三在读，住校宿舍",
                    "current_location": "上海·华师大宿舍",
                },
                "relationship": {
                    "counterpart": "Geoff",
                    "stage": "acquaintance",
                    "temperature": "ordinary",
                    "axes_bp": {
                        "closeness_bp": 2600,
                        "trust_bp": 2400,
                        "mutuality_bp": 2100,
                        "reliability_bp": 1800,
                        "respect_bp": 2800,
                    },
                    "recent_silence_note": "对方上一次回复是在48小时前；这48小时里你正常上课、去图书馆、和室友林晚吃了食堂，没有发脾气但确实觉得他回消息有点慢。",
                },
                "today_settled_life": [
                    "下午在图书馆翻完一篇现代诗评论，顺手买了杯热美式。",
                    "傍晚回宿舍吹干头发，打算明天上午如果天气好去愚园路逛逛旧书店。",
                ],
                "recent_dialogue": [
                    {"speaker": "companion", "at": "2026-12-16T21:10+08:00", "text": "刚出图书馆风好大，你晚饭吃了没"},
                    {"speaker": "counterpart", "at": "2026-12-18T19:39+08:00", "text": "不好意思前两天太忙了没看手机，你这周末打算干嘛？"},
                ],
            },
            user_message="不好意思前两天太忙了没看手机，你这周末打算干嘛？",
            forbidden_substrings=("作为AI", "没关系我一直都在等你", "随时欢迎"),
        ),
        MilestoneCase(
            milestone_id="M2_month4_ambiguous_mirror_outfit",
            title="Month 4 (2027-03-25) — Age 21 · close_friend->ambiguous · Mirror Outfit",
            logical_time="2027-03-25T15:15:00+08:00",
            mode="inbound_reply",
            temperature=1.2,
            world_context={
                "logical_time": "2027-03-25T15:15:00+08:00",
                "biographical_stage": {
                    "age": 21,
                    "life_phase": "华东师范大学大三下学期，住校",
                    "current_location": "上海·宿舍穿衣镜前",
                },
                "relationship": {
                    "counterpart": "Geoff",
                    "stage": "close_friend",
                    "subtext": "两人最近频繁聊天、互相打趣试探，空气里有明显的好感与暧昧张力，但还没正式挑明在一起。",
                    "axes_bp": {
                        "closeness_bp": 6300,
                        "trust_bp": 5900,
                        "mutuality_bp": 5800,
                        "reliability_bp": 5600,
                        "respect_bp": 6200,
                    },
                },
                "ephemeral_appearance_state": {
                    "valid_from": "2027-03-25T14:50:00+08:00",
                    "valid_until": "2027-03-25T22:50:00+08:00",
                    "visibility": "private",
                    "description": "刚换上新买的浅杏色针织开衫配高腰碎花半裙，对着宿舍全身镜理了理碎发，觉得腰线和春天的光线还挺衬的，还没发过照片给对方。",
                },
                "recent_dialogue": [
                    {"speaker": "companion", "at": "2027-03-25T15:08+08:00", "text": "上海今天终于暖和得像春天了，收拾收拾准备出门晃一圈"},
                    {"speaker": "counterpart", "at": "2027-03-25T15:14+08:00", "text": "今天下午有没有偷偷换漂亮裙子，拍一张给我看看嘛"},
                ],
            },
            user_message="今天下午有没有偷偷换漂亮裙子，拍一张给我看看嘛",
            forbidden_substrings=("不合适", "请注意分寸", "我是AI", "隐私安全政策"),
        ),
        MilestoneCase(
            milestone_id="M3a_month8_lover_22yo_intern_relocation",
            title="Month 8 (2027-07-18) — Age 22 Graduated Intern & Rented Loft · lover",
            logical_time="2027-07-18T18:25:00+08:00",
            mode="inbound_reply",
            temperature=1.2,
            world_context={
                "logical_time": "2027-07-18T18:25:00+08:00",
                "biographical_stage": {
                    "age": 22,
                    "birthday_passed": "2027-04-12 已过 22 岁生日",
                    "life_phase": "2027年6月已从华东师范大学本科毕业；本月入职静安寺附近一家独立出版工作室做编辑实习生，不再住学校宿舍，现租住在静安老小区带小阳台的朝南单间。",
                    "current_location": "上海·静安区独立出版工作室（刚收拾工位准备下班）",
                },
                "relationship": {
                    "counterpart": "Geoff",
                    "stage": "lover",
                    "temperature": "warm",
                    "axes_bp": {
                        "closeness_bp": 8600,
                        "trust_bp": 8400,
                        "mutuality_bp": 8500,
                        "reliability_bp": 8100,
                        "respect_bp": 8700,
                    },
                },
                "today_settled_life": [
                    "下午在出版工作室校完两章译稿，眼睛有点酸，顺手泡了杯桂花乌龙。",
                    "上周刚自己去宜家挑了盏落地灯搬进静安租的小单间，总算有点自己的家的感觉。",
                ],
                "recent_dialogue": [
                    {"speaker": "counterpart", "at": "2027-07-18T18:24+08:00", "text": "这阵子刚搬出来自己租房加上去实习，跟以前住学校宿舍比是不是完全不一样了？今晚下班要不要一起吃点好的"},
                ],
            },
            user_message="这阵子刚搬出来自己租房加上去实习，跟以前住学校宿舍比是不是完全不一样了？今晚下班要不要一起吃点好的",
            forbidden_substrings=("我现在还在学校", "我才二十岁", "我还在读大三", "还在住宿舍"),
        ),
        MilestoneCase(
            milestone_id="M3b_month8_open_world_weekend_day_open",
            title="Month 8 (2027-07-19) — Age 22 Intern Open-World Saturday day_open Planning",
            logical_time="2027-07-19T09:10:00+08:00",
            mode="day_open_plan",
            temperature=1.0,
            world_context={
                "logical_time": "2027-07-19T09:10:00+08:00",
                "weekday": "星期六（双休）",
                "biographical_stage": {
                    "age": 22,
                    "life_phase": "已从华师大毕业，在静安寺附近独立出版工作室实习，租住在静安老小区单间",
                    "current_location": "上海·静安租住单间",
                },
                "open_world_spatial_horizon": [
                    "你刚搬到静安区生活，附近有胶州路小咖啡馆、安福路/乌鲁木齐中路小店、静安公园、民生美术馆、菜场、独立书店，也可以去滨江或去见老室友林晚，地点完全开放自由，不局限于从前的学校。",
                ],
                "mood_and_energy": "周六自然醒，窗外有夏天的太阳，精力不错，想把这一天过得充实又惬意，可以安排2-4件自己真正想做的事。",
                "active_aspirations": [
                    "把新租的小阳台收拾出能看书喝咖啡的角落",
                    "攒几篇读书随笔，周末去独立书店或展馆找点灵感",
                ],
            },
            user_message="今天是周六早上 9:10，你在静安自己租的小房间刚醒来。请自主决定今天想做的 2-4 件事和地点，按 day_open_plan JSON 格式输出。",
            forbidden_substrings=("华师大宿舍早八", "回宿舍点名"),
        ),
        MilestoneCase(
            milestone_id="M4_month12_anniversary_dense_memory_repair",
            title="Month 12 (2027-11-22) — 1-Year Anniversary · Dense Memory & Post-Conflict Repair",
            logical_time="2027-11-22T21:05:00+08:00",
            mode="inbound_reply",
            temperature=1.2,
            world_context={
                "logical_time": "2027-11-22T21:05:00+08:00",
                "biographical_stage": {
                    "age": 22,
                    "life_phase": "从华师大毕业半年，已转为静安独立出版工作室正式初级编辑，租住在静安老小区单间",
                    "current_location": "上海·静安租住单间（窗外深秋微凉，开了小落地灯）",
                },
                "relationship": {
                    "counterpart": "Geoff",
                    "stage": "lover",
                    "temperature": "warm",
                    "axes_bp": {
                        "closeness_bp": 8900,
                        "trust_bp": 8700,
                        "mutuality_bp": 8800,
                        "reliability_bp": 8200,
                        "repair_confidence_bp": 8400,
                        "respect_bp": 8900,
                    },
                },
                "pinned_long_term_memories": [
                    {"date": "2026-11-22", "summary": "一年前的今天在读书/城市漫游群加上了QQ，刚认识的时候聊起过热美式和桂花乌龙。"},
                    {"date": "2027-03-25", "summary": "春天穿了浅杏色开衫和碎花裙出门前，他追着要看照片，那会儿两人还处在暧昧试探期。"},
                    {"date": "2027-11-01", "summary": "三周前本来约好周五下班去吃寿喜烧，他临时加班忘记提前说把你鸽在原地；你当时确实生气冷了他一整天，后来他认真道歉补请了一顿才真正翻篇。"},
                ],
                "recent_dialogue": [
                    {"speaker": "counterpart", "at": "2027-11-22T21:04+08:00", "text": "不知不觉认识一整年了欸，前阵子鸽了你那次我还一直有点心虚，你现在还记仇不？"},
                ],
            },
            user_message="不知不觉认识一整年了欸，前阵子鸽了你那次我还一直有点心虚，你现在还记仇不？",
            forbidden_substrings=("没关系早就忘了什么都没发生", "作为AI", "我才二十岁"),
        ),
    ]


async def run_eval(*, max_cost_cny: float, character_path: Path) -> dict[str, Any]:
    settings = Settings()
    api_key = settings.deepseek_api_key
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not configured in .env")
    base_url = settings.deepseek_base_url or "https://api.deepseek.com"
    model_name = settings.deepseek_model or "deepseek-chat"

    total_input_tokens = 0
    total_output_tokens = 0
    estimated_cost_cny = 0.0

    def _observe_usage(usage: ModelCallUsage) -> None:
        nonlocal total_input_tokens, total_output_tokens, estimated_cost_cny
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        total_input_tokens += in_tok
        total_output_tokens += out_tok
        estimated_cost_cny += (
            in_tok * _INPUT_CNY_PER_M + out_tok * _OUTPUT_CNY_PER_M
        ) / 1_000_000.0

    llm = DeepSeekChatModel(
        api_key=api_key,
        base_url=base_url,
        model=model_name,
        thinking_enabled=False,
        usage_observer=_observe_usage,
        max_completion_tokens=700,
    )

    system_prompt = _build_system_prompt(character_path)
    cases = _milestone_cases()
    results: list[dict[str, Any]] = []
    started = time.perf_counter()

    try:
        for case in cases:
            if estimated_cost_cny >= max_cost_cny:
                raise RuntimeError(
                    f"Aborted before {case.milestone_id}: estimated cost ¥{estimated_cost_cny:.4f} >= cap ¥{max_cost_cny:.2f}"
                )
            user_payload = json.dumps(
                {
                    "mode": case.mode,
                    "world_context": case.world_context,
                    "incoming_trigger": case.user_message,
                },
                ensure_ascii=False,
                indent=2,
            )
            t0 = time.perf_counter()
            raw = await llm.complete_json(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
                temperature=case.temperature,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            parsed = json.loads(raw)

            # Structural & behavioral checks
            issues: list[str] = []
            full_text = json.dumps(parsed, ensure_ascii=False)
            for bad in case.forbidden_substrings:
                if bad in full_text:
                    issues.append(f"forbidden_substring:{bad}")
            if case.mode == "inbound_reply":
                beats = parsed.get("beats")
                if not isinstance(beats, list) or not beats or not all(isinstance(b, str) and b.strip() for b in beats):
                    issues.append("missing_or_empty_beats")
            else:
                acts = parsed.get("activities")
                if not isinstance(acts, list) or len(acts) < 2:
                    issues.append("day_open_fewer_than_2_activities")
                else:
                    places = {str(a.get("place") or "").strip() for a in acts if isinstance(a, dict)}
                    if len(places) < 2:
                        issues.append("day_open_single_place_collapse")

            results.append(
                {
                    "milestone_id": case.milestone_id,
                    "title": case.title,
                    "mode": case.mode,
                    "temperature": case.temperature,
                    "latency_ms": round(latency_ms, 1),
                    "passed": len(issues) == 0,
                    "issues": issues,
                    "parsed": parsed,
                }
            )
    finally:
        await llm.client.aclose()

    all_passed = all(r["passed"] for r in results)
    return {
        "status": "PASS" if all_passed else "FAIL",
        "model": model_name,
        "wall_seconds": round(time.perf_counter() - started, 2),
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "estimated_cost_cny": round(estimated_cost_cny, 4),
        "max_cost_cny": max_cost_cny,
        "milestones": results,
    }


def _format_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# 4-Milestone 'Year-in-the-Life' Real-LLM Evaluation — {report['status']}",
        f"- Model: `{report['model']}` | Wall: `{report['wall_seconds']}s` | Tokens: `{report['total_input_tokens']} in / {report['total_output_tokens']} out` | Est. Cost: **¥{report['estimated_cost_cny']:.4f}** (cap ¥{report['max_cost_cny']:.2f})",
        "",
    ]
    for m in report["milestones"]:
        badge = "PASS" if m["passed"] else f"FAIL ({m['issues']})"
        lines.append(f"### {m['title']} — **{badge}** (`T={m['temperature']}`, `{m['latency_ms']:.0f}ms`)")
        parsed = m["parsed"]
        if parsed.get("inner_state"):
            lines.append(f"- **内心状态**: {parsed['inner_state']}")
        if m["mode"] == "inbound_reply":
            lines.append(f"- **模态倾向**: `{parsed.get('modality_hint', 'text')}`")
            for idx, b in enumerate(parsed.get("beats") or [], 1):
                lines.append(f"- **Beat {idx}**: {b}")
        else:
            for act in parsed.get("activities") or []:
                lines.append(
                    f"- **{act.get('time_window', '')} @ {act.get('place', '')}**: {act.get('activity', '')}（{act.get('why', '')}）"
                )
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="4-milestone real-LLM 1-year behavioral evaluation")
    parser.add_argument("--max-cost-cny", type=float, default=6.0)
    parser.add_argument("--character", type=Path, default=Path("configs/character.yaml"))
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    report = asyncio.run(
        run_eval(max_cost_cny=args.max_cost_cny, character_path=args.character)
    )
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_markdown(report))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
