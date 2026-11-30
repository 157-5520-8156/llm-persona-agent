"""Mind v3 — Open-Ended 48h AI Human-Life Critic & Live SQLite Cost/Cache Health Auditor.

Combines:
1. Zero-LLM-cost plumbing/vitality check on `mind_v3.sqlite` (db size, 24h usage,
   KV cache hit %, error rate, average latency, projected 100-turns/day monthly CNY cost,
   NPC/world-event vitality, pending wakes).
2. Open-Ended Frontier LLM Human-Life Critic: feeds the raw 48-hour chronological
   timeline (world events + QQ messages + notebook mood + inner thoughts) to an
   independent reviewer to catch multi-dimensional "acts inhuman / amnesiac / robotic"
   moments that rigid code assertions can never exhaustively list.

Run via:
    .venv/bin/python -m companion_daemon.mind_v3.critic_audit [--run-ai-critic] [--hours 48]
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta
import json
from typing import Any

from .clock import Clock, SystemClock, resolve_clock
from .config import MindV3Config, load_mind_v3_config
from .models import SHANGHAI_TZ, to_shanghai
from .store import MindV3Store


def audit_plumbing_health(
    store: MindV3Store,
    *,
    hours: float = 24.0,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> dict[str, Any]:
    """Zero-cost deterministic plumbing & cost-envelope audit on mind_v3.sqlite."""
    now_cst = to_shanghai(now) or resolve_clock(clock).now()
    since = now_cst - timedelta(hours=hours)
    usage = store.usage_summary(hours=hours, now=now_cst)
    msgs = store.recent_messages(limit=500)
    recent_msgs = [m for m in msgs if m.at >= since]
    events = store.recent_world_events(limit=200, since=since)
    npcs = store.all_npcs()
    nb = store.load_notebook()
    pending = store.pending_wakes()
    db_bytes = store.db_path.stat().st_size if store.db_path.exists() else 0

    calls = int(usage.get("calls") or 0)
    avg_cost = (float(usage.get("cost_cny") or 0.0) / calls) if calls > 0 else 0.0
    # 100 chat turns/day + 12 offline wakeups/day = 112 wakeups/day * 30 days
    projected_monthly_cny = round(avg_cost * 112.0 * 30.0, 2) if calls > 0 else 0.0

    warnings: list[str] = []
    if calls > 0 and usage["errors"] / calls > 0.10:
        warnings.append(f"high_llm_error_rate:{usage['errors']}/{calls}")
    if calls >= 5 and usage["cache_hit_pct"] < 50.0:
        warnings.append(f"low_kv_cache_hit:{usage['cache_hit_pct']}%")
    if projected_monthly_cny > 50.0:
        warnings.append(f"projected_cost_over_50cny:{projected_monthly_cny}")
    if not npcs:
        warnings.append("zero_npcs_seeded")

    return {
        "status": "warn" if warnings else "ok",
        "warnings": warnings,
        "db_bytes": db_bytes,
        "window_hours": hours,
        "messages_in_window": len(recent_msgs),
        "world_events_in_window": len(events),
        "npcs_count": len(npcs),
        "pending_wakes": len(pending),
        "notebook_mood": nb.current_mood,
        "notebook_anchors": len(nb.concrete_anchors),
        "usage": usage,
        "projected_monthly_cny_100turns": projected_monthly_cny,
    }


def build_raw_life_slice(
    store: MindV3Store,
    *,
    hours: float = 48.0,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> str:
    """Build a raw chronological 48h human-readable slice of world events + QQ chat + notebook."""
    now_cst = to_shanghai(now) or resolve_clock(clock).now()
    since = now_cst - timedelta(hours=hours)
    events = store.recent_world_events(limit=100, since=since)
    msgs = [m for m in store.recent_messages(limit=200) if m.at >= since]
    nb = store.load_notebook()

    combined: list[tuple[str, str]] = []
    for ev in events:
        st = ev.occurred_at.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
        ub = f" [未知边界: {ev.unknown_boundary}]" if ev.unknown_boundary else ""
        combined.append((ev.occurred_at.isoformat(), f"[{st}] (世界·{ev.causal_weight}) {ev.summary}{ub}"))
    for m in msgs:
        st = m.at.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
        who = "沈知栀" if m.speaker == "self" else "对方"
        rec = " [已撤回]" if m.recalled else ""
        combined.append((m.at.isoformat(), f"[{st}] (QQ·{who}){rec} {m.text}"))

    combined.sort(key=lambda x: x[0])
    lines = [
        f"=== 过去 {hours:.0f} 小时连续实录（截至 {now_cst.strftime('%Y-%m-%d %H:%M CST')}）===",
        f"当前手账心境：{nb.current_mood}",
        f"当前关系感受：{nb.relational_feel}",
        "",
    ]
    lines.extend(line for _, line in combined)
    return "\n".join(lines)


async def run_open_ended_ai_critic(
    config: MindV3Config,
    store: MindV3Store,
    *,
    hours: float = 48.0,
    critic_provider: str = "gemini",
    custom_slice: str | None = None,
    context_notes: str = "",
    now: datetime | None = None,
    clock: Clock | None = None,
) -> dict[str, Any]:
    """Run an independent open-ended AI Human-Life Critic over a 48h slice."""
    from .llm_client import UnifiedLLMClient

    eff_clock = resolve_clock(clock)
    life_slice = (
        custom_slice
        if custom_slice is not None
        else build_raw_life_slice(store, hours=hours, now=now, clock=eff_clock)
    )
    sys_prompt = (
        "你是一位极其挑剔、反 AI 味、专门评审拟真人伴侣系统的人类小说编辑与心理学专家。"
        "请通读这段连续的真实生活与 QQ 私聊实录（对象是一位 22 岁上海华东师大中文系女生沈知栀）。"
        "严禁客套夸奖，用苛刻的真人常识找问题：指出所有显得失忆、编造未发生事实、违背时间逻辑、"
        "越界偷看未读撤回消息、没察觉心智理论信息差（ToM）、重复套话、像客服/B站播报机、或暴露硬规则痕迹的瞬间。"
        '只输出一个合法 JSON 对象：{"human_likeness_score_10": 8.5, '
        '"hallucination_or_tom_leaks": [], "time_or_memory_slips": [], '
        '"robotic_or_rule_seams": [], "standout_human_moments": [], "overall_verdict": "..."}'
    )
    user_prompt = (
        (f"补充客观基准说明：\n{context_notes}\n\n" if context_notes.strip() else "")
        + life_slice
    )
    client = UnifiedLLMClient(config, store=None, provider_override=critic_provider, clock=eff_clock)
    try:
        out, tel = await client.complete_json(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            purpose="mind_v3_open_ended_critic",
            temperature=0.25,
            max_tokens=1600,
        )
        return {"critic_model": client.model, "latency_ms": tel.latency_ms, "review": out}
    finally:
        await client.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit Mind v3 plumbing health & optional 48h AI critic.")
    parser.add_argument("--hours", type=float, default=48.0)
    parser.add_argument("--run-ai-critic", action="store_true")
    parser.add_argument("--critic-provider", choices=("gemini", "deepseek"), default="gemini")
    args = parser.parse_args()

    cfg = load_mind_v3_config()
    clock = SystemClock()
    store = MindV3Store(cfg.db_path, clock=clock)
    try:
        health = audit_plumbing_health(store, hours=min(args.hours, 24.0), clock=clock)
        result: dict[str, Any] = {"plumbing_health": health}
        if args.run_ai_critic:
            result["ai_critic"] = asyncio.run(
                run_open_ended_ai_critic(
                    cfg,
                    store,
                    hours=args.hours,
                    critic_provider=args.critic_provider,
                    clock=clock,
                )
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
