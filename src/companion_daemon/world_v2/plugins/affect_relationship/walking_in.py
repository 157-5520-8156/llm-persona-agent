from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import re

from ..bus import _elapsed_phrase, _instant, _material_entries
from ..memory_atlas.disclosure_ledger import _is_unshared_in_companion_dialogue
from ...affect_decay_runtime import (
    LivingRegulationContext,
    LivingRegulationEvidence,
    _clean_evidence_summary,
    _has_conflict_distress_text,
    _is_sleep_completion_text,
    _is_soothing_activity_text,
)
from ...affect_math import is_late_night_rumination_hour
from ...mood_view import MOOD_LABELS

def _walking_in_residue(appraisals: object, logical_time: datetime | None = None) -> str | None:
    if not isinstance(appraisals, list):
        return None
    dict_entries = [entry for entry in appraisals if isinstance(entry, dict)]
    if not dict_entries:
        return None
    epoch = _instant("1970-01-01T00:00:00Z")
    ordered_entries = sorted(
        dict_entries,
        key=lambda e: _instant(e.get("accepted_at")) or epoch,  # type: ignore[arg-type, return-value]
        reverse=True,
    )
    for entry in ordered_entries:
        accepted = _instant(entry.get("accepted_at"))
        if (
            accepted is not None
            and logical_time is not None
            and (logical_time - accepted).total_seconds() > 6 * 3600
        ):
            continue
        meaning = None
        hypotheses = entry.get("hypotheses")
        if isinstance(hypotheses, list):
            for hypo in hypotheses:
                if (
                    isinstance(hypo, dict)
                    and isinstance(hypo.get("meaning"), str)
                    and hypo["meaning"].strip()
                ):
                    meaning = hypo["meaning"].strip()[:80]
                    break
        excerpt = None
        excerpts = entry.get("stimulus_excerpts")
        if isinstance(excerpts, list):
            for item in excerpts:
                if isinstance(item, str) and item.strip():
                    excerpt = item.strip()[:80]
                    break
        age = (
            _elapsed_phrase(accepted, logical_time)
            if accepted is not None and logical_time is not None
            else None
        )
        age_prefix = f"（{age}）" if age and age != "刚刚" else ""
        if meaning and excerpt:
            return f"还挂着{age_prefix}：{excerpt} → {meaning}"
        if meaning:
            return f"还挂着{age_prefix}：{meaning}"
        if excerpt:
            return f"还挂着{age_prefix}：{excerpt}"
    return None
_CORRUPTED_SAMPLING_SUBSTRINGS: tuple[str, ...] = (
    "被摸的鼻子",
    "第三第二轮",
    "闷在筐里烂下去",
    "不回我也不硬下",
    "想不认识也没有时",
    "我到这心定了这个手位",
    "让狗血",
)


def _is_corrupted_sampling_text(text: str) -> bool:
    return len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", text)) >= 2 or any(
        tok in text for tok in _CORRUPTED_SAMPLING_SUBSTRINGS
    )


_GHOST_OLIVE_BRANCH_MARKERS: tuple[str, ...] = (
    "递过的台阶",
    "递过三回台阶",
    "递过两次台阶",
    "递的台阶",
    "再递台阶",
    "一次次递台阶",
    "八天磨出来的分寸",
    "不能再把自己贴上去",
    "再贴上去就是作践自己",
    "是我自己作践自己",
    "刚发出去那条'修仙'的段子",
    "大概又没看见，或者看见了懒得回",
    "没有'守着别人消息'这个习惯",
    "没有守消息的习惯",
    "把希望全押在别人",
    "把精力耗在等别人",
    "情绪押在别人回不回消息上",
    "保持联系但不贴上去",
    "我这头没撤",
    "但也不往前迈",
    "留位置给我",
    "等一个不确定的回应",
    "别人的态度我控制不了",
    "管住自己不贴上去",
)

_SILENCE_WAIT_MARKERS: tuple[str, ...] = (
    "没下文",
    "没人接",
    "没他消息",
    "没回消息",
    "没等来",
    "没声响",
    "被晾",
    "石沉大海",
    "等他回",
    "等他上线",
    "守消息",
    "守着别人消息",
    "回消息的节奏",
    *_GHOST_OLIVE_BRANCH_MARKERS,
)
_DAYS_SILENCE_RE = re.compile(
    r"(?:[两三四五六七八九十\d]+天|[一二三四五六七八九十\d]+个?小时)没(?:回|等来|声响|动静|理)"
)


def _has_ghost_olive_branch_phrase(text: str) -> bool:
    return bool(text and any(k in text for k in _GHOST_OLIVE_BRANCH_MARKERS))


def _contains_silence_wait_phrase(text: str) -> bool:
    if not text:
        return False
    return any(k in text for k in _SILENCE_WAIT_MARKERS) or bool(
        _DAYS_SILENCE_RE.search(text)
    )


def _extract_recent_dialogue_rows(
    materials: Mapping[str, object] | None,
) -> list[object]:
    if not isinstance(materials, Mapping):
        return []
    rd = materials.get("recent_dialogue")
    rd_rows: list[object] = []
    if isinstance(rd, Mapping):
        for key in ("stable_turns", "volatile_tail"):
            rows = rd.get(key)
            if isinstance(rows, list):
                rd_rows.extend(rows)
        if isinstance(rd.get("volatile_last_turn"), Mapping):
            rd_rows.append(rd["volatile_last_turn"])
    elif isinstance(rd, list):
        rd_rows.extend(rd)
    return rd_rows


def _counterpart_reply_timeline(
    materials: Mapping[str, object] | None,
) -> tuple[datetime | None, tuple[datetime, ...], int]:
    rd_rows = _extract_recent_dialogue_rows(materials)
    if not rd_rows:
        return None, (), 0
    cp_dts: list[datetime] = []
    cp_cjk_recent = 0
    for r in rd_rows:
        if not isinstance(r, Mapping) or r.get("speaker") != "counterpart":
            continue
        if not str(r.get("text") or "").strip():
            continue
        dt = _instant(r.get("occurred_at"))
        if dt is not None:
            cp_dts.append(dt)
    for r in rd_rows[-6:]:
        if (
            isinstance(r, Mapping)
            and r.get("speaker") == "counterpart"
            and any("\u4e00" <= ch <= "\u9fff" for ch in str(r.get("text") or ""))
        ):
            cp_cjk_recent += 1
    latest = max(cp_dts) if cp_dts else None
    return latest, tuple(cp_dts), cp_cjk_recent


def _has_substantive_counterpart_reply_after(
    materials: Mapping[str, object] | None,
    entry_ts: datetime,
) -> bool:
    for r in _extract_recent_dialogue_rows(materials):
        if not isinstance(r, Mapping) or r.get("speaker") != "counterpart":
            continue
        dt = _instant(r.get("occurred_at"))
        if dt is None or dt <= entry_ts:
            continue
        txt = str(r.get("text") or "")
        if sum(1 for ch in txt if "\u4e00" <= ch <= "\u9fff") >= 8:
            return True
    return False


def _silence_wait_superseded(
    text: str,
    entry_ts: datetime | None,
    *,
    materials: Mapping[str, object] | None,
    logical_time: datetime | None = None,
) -> bool:
    """Return True when a pre-reply silence complaint has been superseded by new counterpart replies."""
    if not _contains_silence_wait_phrase(text):
        return False
    _latest_cp, cp_dts, cp_cjk_recent = _counterpart_reply_timeline(materials)
    if _has_ghost_olive_branch_phrase(text) and bool(cp_dts):
        return True
    if entry_ts is not None and cp_dts:
        cp_after = sum(1 for ts in cp_dts if ts > entry_ts)
        if cp_after >= 2:
            return True
        if cp_after >= 1 and _has_substantive_counterpart_reply_after(materials, entry_ts):
            return True
        if (
            cp_after >= 1
            and logical_time is not None
            and (logical_time - entry_ts).total_seconds() >= 2 * 86400
        ):
            return True
        return False
    return cp_cjk_recent >= 2


_STRIPPED_SILENCE_EXTRA_TOKENS: tuple[str, ...] = (
    "再不主动",
    "不是赌气",
    "保自己的分寸",
    "作践自己",
    "把希望全押在别人",
    "耗在等别人",
    "磨明白",
    "喜欢归喜欢",
    "日子得自己过稳",
    "日子得自己先过稳",
    "分寸得分清",
    "八天磨出来的分寸",
    "我这头没撤",
    "但也不往前迈",
    "得看他愿不愿意",
    "留位置给我",
    "保持联系但不贴上去",
    "是我自己作践自己",
    "不能再把自己贴上去",
    "刚发出去那条",
    "大概又没看见",
    "看见了懒得回",
    "他那头有没有",
    "现实一堆事压在身上",
    "现实一压下来",
    "人就容易觉得孤单",
    "这时候更得稳住自己",
    "这时候硬凑只会",
    "这时候硬凑只会让自己更难受",
    "现实压力又堆上来",
    "回消息的节奏跟我不是一个路子",
    "我不能再把精力耗在等别人回消息上",
    "Geoff那头",
    "十天没声",
    "八天了",
    "情绪押在别人",
    "分享点轻松的",
    "别人的态度我控制不了",
    "管住自己不贴上去",
)


def _strip_silence_clauses_from_text(text: str) -> str:
    """Strip silence-wait / pre-reply slogan clauses unconditionally from arbitrary text."""
    if not text:
        return ""
    if not _contains_silence_wait_phrase(text) and not any(
        tok in text for tok in _STRIPPED_SILENCE_EXTRA_TOKENS
    ):
        return text
    clauses = [c.strip() for c in re.split(r"[。；;！？\n，,]+", text) if c.strip()]
    kept: list[str] = []
    for cl in clauses:
        if _contains_silence_wait_phrase(cl):
            continue
        if any(k in cl for k in _STRIPPED_SILENCE_EXTRA_TOKENS):
            continue
        kept.append(cl)
    if not kept:
        return ""
    joined = "，".join(kept).strip()
    if sum(1 for ch in joined if "\u4e00" <= ch <= "\u9fff") < 6:
        return ""
    return joined


def _strip_superseded_silence_wait_clauses(
    text: str,
    entry_ts: datetime | None,
    *,
    materials: Mapping[str, object] | None,
    logical_time: datetime | None = None,
) -> str:
    """Remove outdated pre-reply wait clauses from multi-clause self notes while keeping real life facts."""
    if not text or not _silence_wait_superseded(
        text, entry_ts, materials=materials, logical_time=logical_time
    ):
        return text
    return _strip_silence_clauses_from_text(text)


def _walking_in_impression(
    impressions: object,
    logical_time: datetime | None = None,
    *,
    materials: Mapping[str, object] | None = None,
) -> str | None:
    if not isinstance(impressions, list):
        return None
    parts: list[str] = []
    seen_sums: set[str] = set()
    for entry in impressions:
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if status not in {None, "active"}:
            continue
        summary = entry.get("reflection_summary")
        if not (isinstance(summary, str) and summary.strip()):
            continue
        if _is_corrupted_sampling_text(summary):
            continue
        entry_ts = _instant(entry.get("last_supported") or entry.get("first_seen"))
        if _silence_wait_superseded(
            summary, entry_ts, materials=materials, logical_time=logical_time
        ):
            continue
        clean_sum = summary.strip().replace("「", "").replace("」", "")
        if clean_sum in seen_sums:
            continue
        seen_sums.add(clean_sum)
        first = _instant(entry.get("first_seen"))
        age = (
            _elapsed_phrase(first, logical_time)
            if first is not None and logical_time is not None
            else None
        )
        if age and age != "刚刚":
            parts.append(f"心里还搁着（{age}记下的）：{clean_sum[:80]}")
        else:
            parts.append(f"心里还搁着：{clean_sum[:80]}")
        if len(parts) >= 3:
            break
    if not parts:
        return None
    return "；".join(parts)

_AFFECT_CN_LABELS: dict[str, str] = {
    "hurt": "委屈/受伤",
    "anger": "恼火/生气",
    "sadness": "低落/难过",
    "loneliness": "孤单/想念",
    "anxiety": "悬心/不安",
    "resentment": "郁结/闷气",
    "warmth": "温暖/熨帖",
    "joy": "雀跃/愉快",
}
_AFFECT_FELT_TEXTURE: dict[str, tuple[str, str]] = {
    "hurt": ("心里像被轻轻磕了一下，有点发酸", "胸口闷闷地发酸发胀，硌得慌"),
    "anger": ("心头有点冒火，一阵阵发烦", "火气直往上撞，太阳穴跟着发紧"),
    "sadness": ("心里空落发闷，精力沉下来了", "胸口沉甸甸地往下坠，兴致很低"),
    "loneliness": ("四周静得有点清冷，心里空出一块", "心里空落落的，冷清感特别明显"),
    "anxiety": ("心里像悬着根细弦，稍微有些发紧", "心口揪得紧紧的，思绪老往悬着的事上拐"),
    "resentment": ("心里闷着股没散开的别扭", "心口堵着团散不开的闷气，越想越硌人"),
    "warmth": ("心里暖融融的，肩颈都松快些", "心口像被温水泡开一样柔暖熨帖"),
    "joy": ("心情亮堂轻快，人很松弛", "心里亮闪闪的满是雀跃，轻快得像要飘起来"),
}
_NEGATIVE_REGULATION_DIMS: frozenset[str] = frozenset(
    {"hurt", "anger", "sadness", "loneliness", "anxiety", "resentment"}
)


def _extract_committed_material_regulation_evidences(
    *,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    window_hours: float = 12.0,
) -> tuple[LivingRegulationEvidence, ...]:
    """Extract strictly source-bound regulation evidences from already-committed material slices."""
    evidences: list[LivingRegulationEvidence] = []
    seen_refs: set[str] = set()
    cutoff = (
        logical_time - timedelta(hours=window_hours)
        if logical_time is not None
        else None
    )

    def _collect(rows: Sequence[object], source_kind: str) -> None:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            if row.get("privacy_class") == "withhold":
                continue
            src_ref = str(
                row.get("source_ref")
                or row.get("accepted_event_ref")
                or row.get("settlement_event_ref")
                or row.get("experience_id")
                or row.get("occurrence_id")
                or row.get("activity_id")
                or ""
            ).strip()
            if not src_ref or src_ref in seen_refs:
                continue
            occ_dt = _instant(
                row.get("occurred_to")
                or row.get("occurred_from")
                or row.get("settled_at")
                or row.get("ended_at")
                or row.get("completed_at")
                or row.get("occurred_at")
            )
            if cutoff is not None and occ_dt is not None and occ_dt < cutoff:
                continue
            if logical_time is not None and occ_dt is not None and occ_dt > logical_time:
                continue
            raw_parts = row.get("participant_refs")
            parts = tuple(
                str(p).strip()
                for p in (raw_parts if isinstance(raw_parts, (list, tuple)) else ())
                if isinstance(p, str) and p.strip()
            )
            if parts and actor_ref not in parts:
                continue
            text = str(
                row.get("response_text")
                or row.get("what_happened")
                or row.get("summary")
                or row.get("text")
                or row.get("title")
                or row.get("activity_kind")
                or ""
            ).strip()
            if not text and isinstance(row.get("content"), Mapping):
                text = str(row["content"].get("text") or "").strip()
            if not text or _is_corrupted_sampling_text(text):
                continue
            npc_peers = tuple(p for p in parts if p.startswith("npc:"))
            ev_dt = occ_dt or logical_time or _instant("1970-01-01T00:00:00Z")
            assert ev_dt is not None
            if _is_sleep_completion_text(text):
                seen_refs.add(src_ref)
                evidences.append(
                    LivingRegulationEvidence(
                        source_event_ref=src_ref,
                        source_kind=source_kind,  # type: ignore[arg-type]
                        regulation_kind="sleep_reset",
                        occurred_at=ev_dt,
                        summary=_clean_evidence_summary(text, max_chars=36),
                        participant_refs=parts or (actor_ref,),
                        attenuation_boost_bp=0,
                    )
                )
            elif npc_peers and not _has_conflict_distress_text(text):
                seen_refs.add(src_ref)
                evidences.append(
                    LivingRegulationEvidence(
                        source_event_ref=src_ref,
                        source_kind=source_kind,  # type: ignore[arg-type]
                        regulation_kind="npc_social_support",
                        occurred_at=ev_dt,
                        summary=_clean_evidence_summary(text, max_chars=36),
                        participant_refs=parts,
                        attenuation_boost_bp=3_000,
                    )
                )
            elif _is_soothing_activity_text(text):
                seen_refs.add(src_ref)
                evidences.append(
                    LivingRegulationEvidence(
                        source_event_ref=src_ref,
                        source_kind=source_kind,  # type: ignore[arg-type]
                        regulation_kind="soothing_activity",
                        occurred_at=ev_dt,
                        summary=_clean_evidence_summary(text, max_chars=36),
                        participant_refs=parts or (actor_ref,),
                        attenuation_boost_bp=2_500,
                    )
                )

    if recently_ended_activities is not None:
        _collect(
            _material_entries({"activities": recently_ended_activities}, "activities")
            if isinstance(recently_ended_activities, Mapping)
            else (recently_ended_activities if isinstance(recently_ended_activities, Sequence) and not isinstance(recently_ended_activities, (str, bytes)) else ()),
            "activity_completed",
        )
    if recent_self_experiences is not None:
        _collect(
            _material_entries({"experiences": recent_self_experiences}, "experiences")
            if isinstance(recent_self_experiences, Mapping)
            else (recent_self_experiences if isinstance(recent_self_experiences, Sequence) and not isinstance(recent_self_experiences, (str, bytes)) else ()),
            "experience_committed",
        )
    evidences.sort(key=lambda ev: (ev.occurred_at, ev.source_event_ref), reverse=True)
    return tuple(evidences)


def project_living_emotion_regulation_cue(
    *,
    dim_peak: Mapping[str, int] | None = None,
    regulation_context: LivingRegulationContext | None = None,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    local_timezone: str = "Asia/Shanghai",
) -> str | None:
    """Concise, source-bound first-person somatic cue for §11.8 living emotion regulation (N10).

    Strictly grounded in real committed activities/experiences and local circadian state:
    never fabricates events or emotions, never emits 「」, never prescribes speech.
    """
    neg_peak = max(
        (
            val
            for dim, val in (dim_peak or {}).items()
            if str(dim) in _NEGATIVE_REGULATION_DIMS
            and isinstance(val, int)
            and not isinstance(val, bool)
        ),
        default=0,
    )
    if dim_peak is not None and neg_peak < 1_500:
        return None
    evidences: tuple[LivingRegulationEvidence, ...] = ()
    if regulation_context is not None and regulation_context.evidences:
        evidences = tuple(
            sorted(
                regulation_context.evidences,
                key=lambda ev: (ev.occurred_at, ev.source_event_ref),
                reverse=True,
            )
        )
    else:
        evidences = _extract_committed_material_regulation_evidences(
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
            actor_ref=actor_ref,
        )
    sleep_ev = next((ev for ev in evidences if ev.regulation_kind == "sleep_reset"), None)
    social_ev = next((ev for ev in evidences if ev.regulation_kind == "npc_social_support"), None)
    soothing_ev = next((ev for ev in evidences if ev.regulation_kind == "soothing_activity"), None)
    if sleep_ev is not None:
        if neg_peak >= 5_500:
            return "睡过一觉后急躁那股火气松了些，不过心底那点沉重还没散透"
        return "睡过一觉后，人比之前平顺松快了一些"
    if social_ev is not None:
        fact_clip = _clean_evidence_summary(social_ev.summary, max_chars=28).rstrip("，、。；;… ")
        if fact_clip:
            return f"刚刚{fact_clip}，跟身边人待过一阵后心口那股堵劲缓开了些"
        return "刚刚跟身边人待过一阵，心口那股堵劲缓开了些"
    if soothing_ev is not None:
        fact_clip = _clean_evidence_summary(soothing_ev.summary, max_chars=28).rstrip("，、。；;… ")
        if fact_clip:
            return f"刚才{fact_clip}，自己缓过一阵后心绪稍微平复了些"
        return "刚才自己缓过一阵后，心绪稍微平复了些"
    if (
        logical_time is not None
        and neg_peak >= 2_500
        and is_late_night_rumination_hour(logical_time, local_timezone=local_timezone)
    ):
        return "夜深还没睡，安静下来反而容易把这点心事越想越清醒，散得比白天慢"
    return None


def _felt_affect_experiential_gloss(
    dim_peak: Mapping[str, int],
    *,
    regulation_context: LivingRegulationContext | None = None,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    local_timezone: str = "Asia/Shanghai",
) -> str:
    if not dim_peak:
        return ""
    ranked = sorted(
        (
            (str(dim), val)
            for dim, val in dim_peak.items()
            if isinstance(val, int) and not isinstance(val, bool) and val >= 1500
        ),
        key=lambda kv: (-kv[1], kv[0]),
    )
    if not ranked:
        return ""
    notes: list[str] = []
    for dim, val in ranked[:2]:
        pair = _AFFECT_FELT_TEXTURE.get(dim)
        if pair is None:
            continue
        notes.append(pair[1] if val >= 4500 else pair[0])
    if not notes:
        return ""
    if (
        regulation_context is not None
        or recent_self_experiences is not None
        or recently_ended_activities is not None
        or logical_time is not None
    ):
        reg_cue = project_living_emotion_regulation_cue(
            dim_peak=dim_peak,
            regulation_context=regulation_context,
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
            actor_ref=actor_ref,
            local_timezone=local_timezone,
        )
        if reg_cue:
            notes.append(reg_cue)
    return f"（此刻真切体感：{'，'.join(notes)}）"
def _extract_authored_relationship_note(
    entry: Mapping[str, object], *, is_npc: bool = False
) -> str | None:
    raw_signals = entry.get("recent_authored_signals")
    if not isinstance(raw_signals, (list, tuple)):
        return None
    for item in raw_signals:
        if not isinstance(item, Mapping):
            continue
        sig = str(item.get("signal_code") or "").strip()
        if not sig or not any("\u4e00" <= ch <= "\u9fff" for ch in sig):
            continue
        rat = str(item.get("rationale_code") or "").strip()
        if _is_corrupted_sampling_text(sig) or _is_corrupted_sampling_text(rat):
            continue
        if not is_npc and (
            _contains_silence_wait_phrase(sig) or _contains_silence_wait_phrase(rat)
        ):
            continue
        sig_clean = sig.rstrip("。；，").replace("。", "，").replace("；", "，")[:72]
        rat_clean = (
            rat.rstrip("。；，").replace("。", "，").replace("；", "，")[:72]
            if any("\u4e00" <= ch <= "\u9fff" for ch in rat)
            else ""
        )
        note = (
            f"{sig_clean}（{rat_clean}）"
            if rat_clean and rat_clean not in sig_clean
            else sig_clean
        )
        if is_npc:
            subj = str(entry.get("subject_ref") or "").strip()
            return (
                f"我最近对身边人（{subj}）的感受：{note}"
                if subj
                else f"我最近对身边人的感受：{note}"
            )
        return f"我最近对我们关系的定性与感受：{note}"
    return None
def _walking_in_relational_tension(
    relationship: object,
    protagonist_npc_relationships: object = None,
    *,
    companion_texts: Sequence[str] = (),
    already_rendered_stories: str | None = None,
) -> str | None:
    _rel_stage_labels = {
        "acquaintance": "初识(acquaintance)",
        "friend": "普通朋友(friend)",
        "close_friend": "熟稔好友(close_friend)",
        "ambiguous": "心照不宣的暧昧(ambiguous)",
        "lover": "恋人(lover)",
    }
    if isinstance(relationship, Mapping) and "items" not in relationship:
        entries: list[object] = [relationship]
    else:
        entries = _material_entries({"relationship": relationship}, "relationship") if relationship is not None else []
    all_pieces: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("privacy_class") == "withhold":
            continue
        raw_stage = str(entry.get("stage") or "").strip()
        stage_prefix = (
            f"当前公开阶段={_rel_stage_labels.get(raw_stage, raw_stage)}；"
            if raw_stage
            else ""
        )
        authored_note = _extract_authored_relationship_note(entry, is_npc=False)
        vars_map = entry.get("variables") if isinstance(entry.get("variables"), Mapping) else entry
        closeness = vars_map.get("closeness_bp")
        trust = vars_map.get("trust_bp")
        reliability = vars_map.get("reliability_bp")
        repair_conf = vars_map.get("repair_confidence_bp")
        mutuality = vars_map.get("mutuality_bp")
        respect = vars_map.get("respect_bp")
        has_closeness = isinstance(closeness, int) and not isinstance(closeness, bool)
        has_rel = isinstance(reliability, int) and not isinstance(reliability, bool)
        has_rep = isinstance(repair_conf, int) and not isinstance(repair_conf, bool)
        rel_val = reliability if has_rel else 1000
        rep_val = repair_conf if has_rep else 1000
        trust_val = trust if isinstance(trust, int) and not isinstance(trust, bool) else closeness
        extra_axes: list[str] = []
        if isinstance(mutuality, int) and not isinstance(mutuality, bool):
            extra_axes.append(f"双向对等{mutuality}bp")
        if isinstance(respect, int) and not isinstance(respect, bool):
            extra_axes.append(f"尊重{respect}bp")
        extra_suffix = ("、" + "、".join(extra_axes)) if extra_axes else ""
        if authored_note:
            if has_closeness and (extra_axes or has_rel or has_rep):
                authored_note = (
                    f"{authored_note}（{stage_prefix}客观关系坐标：亲近{closeness}bp、信任{trust_val}bp、"
                    f"靠谱度{rel_val}bp、修复信心{rep_val}bp{extra_suffix}）"
                )
            all_pieces.append(authored_note)
            break
        if has_closeness:
            all_pieces.append(
                f"当前关系状态坐标：亲近{closeness}bp、信任{trust_val}bp、"
                f"靠谱度{rel_val}bp、修复信心{rep_val}bp{extra_suffix}"
            )
            break
    npc_entries = (
        _material_entries(
            {"protagonist_npc_relationships": protagonist_npc_relationships},
            "protagonist_npc_relationships",
        )
        if protagonist_npc_relationships is not None
        else []
    )
    _ = already_rendered_stories
    for npc_entry in npc_entries:
        if not isinstance(npc_entry, Mapping) or npc_entry.get("privacy_class") == "withhold":
            continue
        npc_note = _extract_authored_relationship_note(npc_entry, is_npc=True)
        if npc_note:
            if companion_texts and _is_unshared_in_companion_dialogue(npc_note, companion_texts):
                npc_note += "（所涉私下处境未在聊天提过）"
            all_pieces.append(npc_note)
            break
    if all_pieces:
        return "关系底色与近期相处：" + "｜".join(all_pieces)
    return None

def _walking_in_stage_posture(
    memory_understandings: object,
    *,
    companion_texts: Sequence[str] = (),
    materials: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    facet_priority = {
        "private_self": 0,
        "aspirations_conflicts": 1,
        "personal_taste": 2,
        "expression_stance": 3,
        "emotional_continuity": 4,
        "subjective_relationship": 5,
    }
    candidates: list[tuple[int, int, str, str]] = []
    for idx, entry in enumerate(memory_understandings):
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        raw_summary = entry.get("summary")
        if not isinstance(raw_summary, str) or not raw_summary.strip():
            continue
        entry_ts = _instant(
            entry.get("selected_at") or entry.get("updated_at") or entry.get("first_seen")
        )
        summary = _strip_superseded_silence_wait_clauses(
            raw_summary,
            entry_ts,
            materials=materials,
            logical_time=logical_time,
        )
        if not summary:
            continue
        facet = entry.get("facet")
        facet_str = facet if isinstance(facet, str) else ""
        if facet_str in {
            "counterpart_portrait",
            "shared_callback",
            "relational_habit",
            "open_curiosity",
        } or facet_str.startswith(("counterpart", "shared", "relational", "curiosity")):
            continue
        if facet_str == "subjective_relationship" and any(
            npc in summary for npc in ("林晚", "周叙", "周雨微", "范予安")
        ) and not any(tok in summary for tok in ("他", "Geoff", "我们", "聊天")):
            continue
        prio = facet_priority.get(facet_str, 6)
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 200:
            clean = clean[:199].rstrip("，、 ") + "…"
        is_counterpart_rel = facet_str == "subjective_relationship" and any(
            k in summary for k in ("Geoff", "他回我", "回我消息", "守着别人消息", "等我")
        )
        if not is_counterpart_rel and companion_texts:
            if _is_unshared_in_companion_dialogue(summary, companion_texts):
                clean += "（所涉私下处境未在聊天提过）"
            else:
                sub_sentences = [
                    s.strip()
                    for s in re.split(r"[。；;！？\n]+", summary)
                    if len(s.strip()) >= 8
                ]
                if len(sub_sentences) >= 2 and any(
                    _is_unshared_in_companion_dialogue(s, companion_texts)
                    for s in sub_sentences
                ):
                    clean += "（其中新近私下处境未在聊天提过）"
        candidates.append((prio, idx, facet_str, clean))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    deduped: list[str] = []
    seen_facets: set[str] = set()
    for _prio, _idx, facet_str, text in candidates:
        if facet_str not in seen_facets and text not in deduped:
            seen_facets.add(facet_str)
            deduped.append(text)
        if len(deduped) >= 3:
            break
    if len(deduped) < 3:
        for _prio, _idx, _facet_str, text in candidates:
            if text not in deduped:
                deduped.append(text)
            if len(deduped) >= 3:
                break
    if not deduped:
        return None
    return "近期活法与心气：" + "｜".join(deduped)
def _walking_in_relational_habit(
    memory_understandings: object,
    *,
    materials: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    habits: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "relational_habit" and not facet.startswith("relational"):
            continue
        raw_summary = entry.get("summary")
        if not isinstance(raw_summary, str) or not raw_summary.strip():
            continue
        entry_ts = _instant(
            entry.get("selected_at") or entry.get("updated_at") or entry.get("first_seen")
        )
        summary = _strip_superseded_silence_wait_clauses(
            raw_summary,
            entry_ts,
            materials=materials,
            logical_time=logical_time,
        )
        if not summary:
            continue
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in habits:
            habits.append(clean)
        if len(habits) >= 2:
            break
    if not habits:
        return None
    return "我们平时的相处默契：" + "｜".join(habits)
def _walking_in_personal_taste(memory_understandings: object) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    tastes: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "personal_taste" and not facet.startswith(("personal_taste", "aesthetic", "taste")):
            continue
        summary = entry.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            continue
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in tastes:
            tastes.append(clean)
        if len(tastes) >= 2:
            break
    if not tastes:
        return None
    return "平时自己的审美偏见与看法：" + "｜".join(tastes)
def _walking_in_open_curiosity(memory_understandings: object) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    curiosities: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "open_curiosity" and not facet.startswith("curiosity"):
            continue
        summary = entry.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            continue
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in curiosities:
            curiosities.append(clean)
        if len(curiosities) >= 2:
            break
    if not curiosities:
        return None
    return "心里悬着的好奇/未挑明念头：" + "｜".join(curiosities)
