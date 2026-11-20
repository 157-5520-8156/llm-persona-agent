from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextvars import ContextVar
import hashlib
import json
import logging

from ..json_wire_repair import loads_one_json_object

logger = logging.getLogger(__name__)

LATENT_IMPULSE_PURPOSES = frozenset({"proactive_contact", "private_impression_reflection"})
_WEIGHT_SCALE = 1_000_000
_SAMPLER_VERSION = "latent-impulse-vs.1"

_NO_SPOTLIGHT: dict[str, object] = {"__latent_impulse_skipped__": True}

LATENT_IMPULSE_SPOTLIGHT: ContextVar[dict[str, object] | None] = ContextVar(
    "latent_impulse_spotlight",
    default=None,
)


def active_latent_impulse_spotlight() -> dict[str, object] | None:
    val = LATENT_IMPULSE_SPOTLIGHT.get()
    if val is None or val.get("__latent_impulse_skipped__"):
        return None
    return val


def draw_weighted_latent_impulse(
    candidates: object,
    *,
    world_id: str,
    snapshot_id: str,
    trigger_ref: str,
    purpose: str,
    flattening_alpha: float = 0.75,
) -> dict[str, object] | None:
    """Deterministically draw one character-authored latent impulse from her own weight distribution."""
    if not isinstance(candidates, list):
        return None
    valid: list[tuple[str, float, str]] = []
    seen_texts: set[str] = set()
    for idx, item in enumerate(candidates):
        if not isinstance(item, Mapping):
            continue
        impulse = str(item.get("impulse") or item.get("thought") or "").strip()
        if not impulse or len(impulse) < 4:
            continue
        norm_key = "".join(impulse.split())[:24]
        if norm_key in seen_texts:
            continue
        seen_texts.add(norm_key)
        raw_w = item.get("weight")
        if isinstance(raw_w, (int, float)) and not isinstance(raw_w, bool) and raw_w > 0:
            weight = float(raw_w)
        else:
            weight = 0.25
        cid = str(item.get("id") or f"c{idx + 1}").strip() or f"c{idx + 1}"
        valid.append((cid, weight, impulse[:140]))
        if len(valid) >= 5:
            break
    if len(valid) < 2:
        return None

    alpha = max(0.35, min(1.0, float(flattening_alpha)))
    powered = [max(1e-6, w) ** alpha for _, w, _ in valid]
    total = sum(powered)
    raw_ppms = [max(1, int(round((p / total) * _WEIGHT_SCALE))) for p in powered]
    diff = _WEIGHT_SCALE - sum(raw_ppms)
    raw_ppms[-1] = max(1, raw_ppms[-1] + diff)

    weight_vector = [
        {"id": cid, "weight_ppm": ppm}
        for (cid, _, _), ppm in zip(valid, raw_ppms, strict=True)
    ]
    vector_hash = hashlib.sha256(
        json.dumps(weight_vector, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    seed_payload = {
        "world_id": world_id,
        "snapshot_id": snapshot_id,
        "trigger_ref": trigger_ref,
        "purpose": purpose,
        "sampler_version": _SAMPLER_VERSION,
        "weight_vector_hash": vector_hash,
    }
    seed_hash = hashlib.sha256(
        json.dumps(seed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    ticket = int(seed_hash, 16) % _WEIGHT_SCALE

    cumulative = 0
    chosen_idx = len(valid) - 1
    for idx, ppm in enumerate(raw_ppms):
        cumulative += ppm
        if ticket < cumulative:
            chosen_idx = idx
            break

    chosen_id, _orig_w, chosen_impulse = valid[chosen_idx]
    chosen_ppm = raw_ppms[chosen_idx]
    return {
        "contract": "latent-impulse-spotlight.1",
        "sampler_version": _SAMPLER_VERSION,
        "focus_kind": "character_authored_latent_impulse",
        "mind_foreground": f"此刻掠过心头的一缕潜念：{chosen_impulse}",
        "selected_id": chosen_id,
        "selected_weight_ppm": chosen_ppm,
        "candidate_count": len(valid),
        "seed_hash": seed_hash,
        "note": (
            "这是你自己在当下潜空间念头分布中浮现出的其中一缕念头（仅作此刻心境的注意力背景；"
            "顺着这份念头开口、换个方式表达、还是觉得没必要发而选 silent / no_change，最终决定权完全在你）。"
        ),
    }


def _compact_sampling_context(
    *,
    purpose: str,
    full_materials: Mapping[str, object],
    inner_continuity_narrative: str,
    core_life_atlas: Mapping[str, object],
    logical_time_iso: str,
) -> dict[str, object]:
    recent_dialogue: list[dict[str, str]] = []
    raw_rd = full_materials.get("recent_dialogue")
    rd_rows: list[object] = []
    if isinstance(raw_rd, Mapping):
        for key in ("stable_turns", "volatile_tail"):
            rows = raw_rd.get(key)
            if isinstance(rows, list):
                rd_rows.extend(rows)
        if isinstance(raw_rd.get("volatile_last_turn"), Mapping):
            rd_rows.append(raw_rd["volatile_last_turn"])
    elif isinstance(raw_rd, list):
        rd_rows.extend(raw_rd)
    for row in rd_rows[-6:]:
        if not isinstance(row, Mapping):
            continue
        txt = str(row.get("text") or "").strip()
        if not txt:
            continue
        recent_dialogue.append(
            {
                "speaker": str(row.get("speaker") or ""),
                "time": str(row.get("occurred_at") or "")[:19],
                "text": txt[:140],
            }
        )

    rel_summary: dict[str, object] = {}
    rels = full_materials.get("relationship")
    if isinstance(rels, list) and rels:
        chosen_rel = next(
            (r for r in rels if isinstance(r, Mapping) and str(r.get("subject_ref") or "").startswith("user:")),
            rels[0] if isinstance(rels[0], Mapping) else None,
        )
        if isinstance(chosen_rel, Mapping):
            rel_summary = {
                "subject_ref": chosen_rel.get("subject_ref"),
                "stage": chosen_rel.get("stage"),
                "temperature": chosen_rel.get("temperature"),
                "variables": chosen_rel.get("variables"),
            }

    arcs = []
    for key in ("active_life_arcs_and_recent_clusters", "prehistory_story_clusters"):
        vals = core_life_atlas.get(key)
        if isinstance(vals, list):
            for v in vals[:2]:
                if isinstance(v, str) and v.strip():
                    arcs.append(v.strip()[:160])

    shareable_moments: list[str] = []
    raw_moms = full_materials.get("moments_i_can_share")
    mom_items = (
        raw_moms.get("items")
        if isinstance(raw_moms, Mapping) and isinstance(raw_moms.get("items"), list)
        else raw_moms
        if isinstance(raw_moms, list)
        else ()
    )
    for m_item in mom_items:
        if not isinstance(m_item, Mapping):
            continue
        hold = str(m_item.get("hold_reason") or "").strip().lower()
        if hold in {"expired", "skipped", "already_shared", "withheld"}:
            continue
        if m_item.get("photo_in_hand") is False and hold:
            continue
        desc = str(
            m_item.get("caption")
            or m_item.get("what_happened")
            or m_item.get("scene_summary")
            or m_item.get("summary")
            or m_item.get("scene")
            or m_item.get("description")
            or ""
        ).strip()
        if desc:
            shareable_moments.append(desc[:90])
        if len(shareable_moments) >= 3:
            break
    present_mom = full_materials.get("present_moment")
    photographable_now = bool(
        isinstance(present_mom, Mapping) and present_mom.get("photographable") is True
    )
    scheduled_revisits: list[str] = []
    raw_advisories = full_materials.get("advisories")
    adv_items = (
        raw_advisories.get("items")
        if isinstance(raw_advisories, Mapping) and isinstance(raw_advisories.get("items"), list)
        else raw_advisories
        if isinstance(raw_advisories, list)
        else ()
    )
    for adv in adv_items:
        if not isinstance(adv, Mapping):
            continue
        val = adv.get("value") if isinstance(adv.get("value"), Mapping) else adv
        if str(val.get("kind") or "") != "revisit_intention":
            continue
        for cand in val.get("candidates") or ():
            if isinstance(cand, Mapping):
                cval = str(cand.get("value") or "").strip()
                if cval and cval not in scheduled_revisits:
                    scheduled_revisits.append(cval[:180])
    recallable_msgs: list[dict[str, str]] = []
    try:
        from .contracts import _ACTIVE_CHAT_DISCLOSURE_LEDGER

        _active_disc = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
        raw_rec = (
            list(_active_disc.recallable_own_messages)
            if _active_disc is not None and _active_disc.recallable_own_messages
            else full_materials.get("recallable_own_messages")
            if isinstance(full_materials.get("recallable_own_messages"), list)
            else []
        )
        for r_item in raw_rec[:3]:
            if isinstance(r_item, Mapping) and r_item.get("message_id"):
                recallable_msgs.append(
                    {
                        "message_id": str(r_item.get("message_id")),
                        "text": str(r_item.get("text") or "")[:60],
                    }
                )
    except Exception:
        recallable_msgs = []
    fresh_browsed: str | None = None
    if purpose == "proactive_contact":
        try:
            from ..plugins.perception_bilibili.walking_in import _walking_in_recent_browsed_tidbit

            comp_texts = [d["text"] for d in recent_dialogue if d.get("speaker") == "companion"]
            tidbit = _walking_in_recent_browsed_tidbit(
                perception=full_materials.get("perception"),
                companion_texts=comp_texts,
                materials=full_materials,
            )
            if tidbit and "此前已在聊天提过" not in tidbit:
                fresh_browsed = tidbit[:180]
        except Exception:
            fresh_browsed = None

    ctx_payload: dict[str, object] = {
        "purpose": purpose,
        "logical_time": logical_time_iso,
        "relationship": rel_summary,
        "inner_continuity_narrative": inner_continuity_narrative[:900],
        "recent_dialogue": recent_dialogue,
        "salient_memories": arcs[:4],
    }
    if scheduled_revisits:
        ctx_payload["scheduled_come_back"] = scheduled_revisits[:2]
    if recallable_msgs:
        ctx_payload["recallable_own_messages"] = recallable_msgs
    if shareable_moments or photographable_now:
        ctx_payload["shareable_visual_moments"] = {
            "photographable_now": photographable_now,
            "available_moments": shareable_moments,
        }
    if fresh_browsed:
        ctx_payload["fresh_browsed_tidbit"] = fresh_browsed
    return ctx_payload


async def sample_latent_impulse_spotlight(
    *,
    model: object,
    living_frame_json: str | None,
    request: object,
    temperature: float,
    timeout_seconds: float = 12.0,
) -> dict[str, object] | None:
    """Run lightweight Verbalized Sampling on the character model to surface one non-collapsed latent impulse."""
    purpose = str(getattr(request, "purpose", "") or "")
    if purpose not in LATENT_IMPULSE_PURPOSES:
        return None
    snapshot = getattr(request, "snapshot", None)
    if snapshot is None:
        return None
    try:
        full_view = snapshot.model_view()
    except Exception:
        return None
    full_mats = full_view.get("materials") if isinstance(full_view, Mapping) else None
    if not isinstance(full_mats, Mapping):
        return None

    from ..plugins.affect_relationship import _build_inner_continuity_narrative
    from ..plugins.memory_atlas import _build_core_life_atlas

    lt = getattr(snapshot, "logical_time", None)
    lt_iso = lt.isoformat() if lt is not None else ""
    atlas = _build_core_life_atlas(dict(full_mats), [], boundaries=None, logical_time=lt_iso or None) or {}
    narrative = _build_inner_continuity_narrative(dict(full_mats), core_life_atlas=atlas) or ""

    disp = json.loads(living_frame_json) if living_frame_json else {}
    lead_parts: list[str] = []
    bp = str(disp.get("base_prompt") or "").strip()
    sp = str(disp.get("speech") or "").strip()
    if bp:
        lead_parts.append(bp)
    if sp:
        lead_parts.append("说话方式：\n" + sp)
    lead = ("\n\n".join(lead_parts) + "\n\n") if lead_parts else ""

    if purpose == "proactive_contact":
        task_prompt = (
            "此刻是你过自己日常时脑海里掠过念头的瞬间。人在同一刻往往会有多种完全不同的真实潜念——"
            "既包括最顺手的日常惯性或懒得打扰，也包括平时不容易直接表露的微妙念头、试探、嘴硬、惦记、突然心软或别扭；"
            "若上下文里带着你自己留下的回访念头（scheduled_come_back，比如刚下课/忙完想回来接着聊或补一句）或2分钟内可撤回的刚发消息（recallable_own_messages），可自然把它们算作眼前真实选项之一；"
            "若上下文里眼前刚好有可拍/可发的生活画面（shareable_visual_moments）或刚刷到的好笑/槽点内容（fresh_browsed_tidbit），"
            "也可自然包含纯粹零负担、前言不搭后语甩一句或随手拍一张图/发条短语音分享此刻好玩瞬间的轻念头（眼前没有新鲜画面时不必硬凑）。"
            "注意分清主体：你自己的学业、社团、兼职排班、室友与家事属于你自己的生活，聊天对象不是当事人也未必知情，不要把该找老师/同学处理的事混成找他。"
            "请站在“我”的真实处境里，列出 4 种彼此明显不同、此刻真实可能掠过心头的具体潜念（每条一句平实第一人称大白话，不写心理学术语或格言口号），"
            "并标上你直觉中每种潜念出现的概率权重 weight（总和约 1.0，覆盖高频惯性到低频长尾）。"
            '只返回严格 JSON：{"candidates":[{"id":"c1","weight":0.40,"impulse":"..."},...]}'
        )
    else:
        task_prompt = (
            "此刻是你独处回想近期一段人际往来与生活经历的瞬间。人静下来复盘时，脑子里往往会同时掠过 4 种彼此正交的真实角度："
            "① 惯性务实（维持现状、随时间淡化翻篇或把心思收回自己眼前生活）；"
            "② 自我保护与戒备（对边界、敷衍、失约或不确定性的警惕与距离感）；"
            "③ 跨回合复盘后的预测误差改观（回头串联几次真实细节，发现对方比自己先前低预期更靠谱/记得住小事，或冷静后看到自己也有冲动之处而心软，也可能是印证了确实不太靠谱）；"
            "④ 与普通社交对象之间的质性区别感（诚实审视对方在你心里的位置——是仍属普通搭子、信赖朋友、由衷敬佩、暗中较劲，还是在真实相处里悄然冒出的微妙偏爱、惦记、心动与想靠近；绝不脱离真实聊天硬凑感情）。"
            "注意分清主体：把你对身边室友/同学的事与对聊天对象的事分清，不要张冠李戴。"
            "请站在“我”的真实处境里，写出 4 种彼此明显不同、此刻真实可能浮现的具体内心角度（每条一句平实第一人称大白话，不写心理学术语或格言口号），"
            "并标上你直觉中每种角度的概率权重 weight（总和约 1.0，覆盖高频惯性到低频长尾）。"
            '只返回严格 JSON：{"candidates":[{"id":"c1","weight":0.40,"impulse":"..."},...]}'
        )

    compact_ctx = _compact_sampling_context(
        purpose=purpose,
        full_materials=full_mats,
        inner_continuity_narrative=narrative,
        core_life_atlas=atlas,
        logical_time_iso=lt_iso,
    )
    messages = [
        {"role": "system", "content": lead + task_prompt},
        {"role": "user", "content": json.dumps(compact_ctx, ensure_ascii=False, separators=(",", ":"))},
    ]

    # Prefer unwrapped underlying model if wrapped by _MeteredProactiveModel to avoid polluting review invocation slot
    target_model = getattr(model, "_wrapped", model)
    complete_fn = getattr(target_model, "complete_json", None)
    if not callable(complete_fn):
        return None
    from companion_daemon.llm import model_call_scope

    actor = str(getattr(request, "subject_ref", "") or "agent:companion")
    try:
        with model_call_scope(purpose, actor=actor):
            raw = await asyncio.wait_for(
                complete_fn(messages, temperature=temperature),
                timeout=timeout_seconds,
            )
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = loads_one_json_object(raw)
        if not isinstance(parsed, Mapping):
            return None
        return draw_weighted_latent_impulse(
            parsed.get("candidates"),
            world_id=str(getattr(snapshot, "world_id", "") or ""),
            snapshot_id=str(getattr(snapshot, "snapshot_id", "") or ""),
            trigger_ref=str(getattr(request, "trigger_ref", "") or ""),
            purpose=purpose,
        )
    except Exception as exc:
        logger.warning("latent impulse sampling fell back cleanly: %s", exc)
        return None
