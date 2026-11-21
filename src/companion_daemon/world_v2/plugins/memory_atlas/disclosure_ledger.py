from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
import json
import re
from types import MappingProxyType

from ..bus import _instant

_GENERIC_CHAT_BIGRAMS: frozenset[str] = frozenset(
    {
        "今天", "昨天", "明天", "今晚", "明早", "上午", "中午", "下午", "晚上", "半夜",
        "最近", "近期", "下周", "上周", "这周", "学期", "下学", "第一", "一次", "第一次",
        "已经", "暂时", "决定", "完成", "开始", "结束", "关闭", "确认", "状态", "预期",
        "半小", "小时", "时间", "日期", "知栀", "自己", "个人", "一起", "大家", "大伙",
        "那头", "这边", "那边", "这个", "那个", "一点", "一下", "一些", "不再", "处于",
        "需要", "可以", "没有", "不能", "不是", "之后", "之前", "当时", "现在", "目前",
        "文学", "材料", "名单", "名额", "活动", "周末", "考试", "期末", "复习", "老师",
        "同学", "上课", "课程", "教室", "寝室", "宿舍", "通知", "登记", "提交", "补交",
        "批复", "分工", "安排", "事情", "东西", "问题", "情况", "感觉", "心里", "脑子",
        "你们", "我们", "他们", "怎么", "么样", "好像", "挺多", "身上", "多事", "看看",
        "说说", "到底", "觉得", "知道", "干嘛", "忙啥", "什么", "哪里", "哪个", "这么",
        "那么", "还是", "或者", "因为", "所以", "如果", "虽然", "但是", "不过", "其实",
        "手机", "机扣", "桌上", "社团", "学校", "结果", "阵仗", "出啥",
        "没人", "有人", "别人", "年级", "高年", "低年", "大一", "大二", "大三", "大四",
        "同意", "不同", "顺势", "随后", "接着", "紧接", "刚才", "刚刚", "立刻", "马上",
        "突然", "忽然", "干脆", "直接", "反正", "本来", "原来", "后来", "话头", "声音",
        "安静", "平静", "热闹", "讨论", "争论", "消息", "回复", "看见", "听到", "顺手",
        "随手", "旁边", "周围", "里面", "外面", "前面", "后面", "底下", "上面", "下面",
        "地方", "时候", "动静", "反应", "态度", "意思", "样子", "节奏", "一句", "两个",
        "几个",
    }
)
_GENERIC_CHAT_TRIGRAMS: frozenset[str] = frozenset(
    {
        "第一次", "半小时", "下学期", "一个周", "个周末", "一上午", "一下午", "一整天",
        "考试周", "试周前", "这两天", "前两天", "那两天", "这几天", "一点半", "七点半",
        "八点半", "九点半", "十点半", "十一点", "十二点", "手机扣",
    }
)
@dataclass(frozen=True)
class SubjectKnowledgeAnnotation:
    subject_ref: str
    source_ref: str
    summary: str
    privacy_label: str
    known_by_actors: tuple[str, ...]
    counterpart_aware: bool
    keep_private_from_counterpart: bool
    occurred_at: datetime | None = None
    source_kind: str = "npc_event"


@dataclass(frozen=True)
class UnsharedNpcUpdate:
    npc_ref: str
    display_name: str
    source_ref: str
    summary: str
    privacy_label: str
    known_by_actors: tuple[str, ...]
    counterpart_aware: bool = False
    keep_private_from_counterpart: bool = False
    occurred_at: datetime | None = None
    arc_status: str = "recent_shift"


@dataclass(frozen=True)
class ChatDisclosureLedger:
    all_companion_texts: tuple[str, ...] = ()
    disclosed_claims_by_ref: Mapping[str, dict[str, str]] = MappingProxyType({})
    recallable_own_messages: tuple[dict[str, object], ...] = ()
    enforce_recall_window: bool = False
    recent_inner_stream: tuple[str, ...] = ()
    subject_knowledge_annotations: tuple[SubjectKnowledgeAnnotation, ...] = ()
    unshared_npc_updates: tuple[UnsharedNpcUpdate, ...] = ()

    @property
    def disclosed_source_refs(self) -> frozenset[str]:
        return frozenset(self.disclosed_claims_by_ref.keys())
_ACTIVE_CHAT_DISCLOSURE_LEDGER: ContextVar[ChatDisclosureLedger | None] = ContextVar(
    "_ACTIVE_CHAT_DISCLOSURE_LEDGER",
    default=None,
)
_DISCLOSURE_LEDGER_BY_CURSOR: OrderedDict[tuple[str, int, int, int], ChatDisclosureLedger] = OrderedDict()
def _clip_inner_stream_thought(raw_text: str, *, max_chars: int = 88) -> str:
    normalized = re.sub(r"（分寸：([^）]+)）", r"，分寸：\1", raw_text)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if normalized.startswith("（") and normalized.endswith("）") and normalized.count("（") == 1:
        normalized = normalized[1:-1].strip()
    cleaned = (
        normalized
        .rstrip("。；; ")
        .replace("。", "，")
        .replace("；", "，")
        .replace(";", "，")
    )
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for sep in ("，", "！", "？", "—", "…", "、"):
        cut = window.rfind(sep)
        if cut >= max_chars // 2:
            return window[:cut].rstrip("，、 ") + "…"
    return window.rstrip("，、 ") + "…"
def _clip_narrative_clause(raw_text: str, max_chars: int = 120) -> str:
    """Clip prose at natural clause boundaries while keeping trailing parenthetical thoughts closed."""
    text = re.sub(r"\s+", " ", raw_text).strip().rstrip("。；; ")
    if len(text) <= max_chars:
        return text
    if text.endswith("）") and "（" in text:
        open_idx = text.rfind("（")
        paren_part = text[open_idx:]
        head_part = text[:open_idx].strip()
        if len(paren_part) < max_chars - 16:
            head_budget = max_chars - len(paren_part)
            head_clipped = _clip_narrative_clause(head_part, head_budget)
            return f"{head_clipped}{paren_part}"
    window = text[:max_chars]
    if window.count("（") > window.count("）"):
        open_idx = window.rfind("（")
        if open_idx >= max_chars // 3:
            window = window[:open_idx].rstrip("，、；。 ")
        else:
            return window.rstrip("，、；。 ") + "…）"
    for sep in ("。", "；", "｜", "，", "！", "？", "—", "、"):
        cut = window.rfind(sep)
        if cut >= max_chars // 2:
            return window[:cut].rstrip("，、；。 ") + "…"
    return window.rstrip("，、；。 ") + "…"
_GENERIC_STANCE_PLACEHOLDERS = frozenset(
    {
        "no outward change.",
        "no outward change",
        "no_change",
        "withhold",
        "withhold_for_now",
        "model_selected_expression",
        "natural",
        "private_capability",
        "respond",
        "remain_silent",
        "defer",
    }
)
@lru_cache(maxsize=4096)
def _extract_proposal_inner_thought(proposal_id: str, proposal_json: str) -> str | None:
    is_solo_stimulus = proposal_id.startswith("proposal:character-interior-world-stimulus:")
    if not is_solo_stimulus and not proposal_id.startswith(("proposal:expression:", "proposal:proactive:")):
        return None
    try:
        proposal = json.loads(proposal_json)
    except Exception:
        return None
    if not isinstance(proposal, Mapping):
        return None
    if proposal.get("action_intents"):
        return None
    if is_solo_stimulus:
        if not proposal.get("proposed_changes"):
            return None
        raw_rat = str(proposal.get("brief_rationale") or "").strip()
        if not raw_rat:
            return None
        stance_part = ""
        for key in ("display_strategy", "stance"):
            cand = str(proposal.get(key) or "").strip()
            if (
                cand
                and cand.lower() not in _GENERIC_STANCE_PLACEHOLDERS
                and cand not in raw_rat
            ):
                stance_part = cand
                break
        combined = f"{raw_rat}，分寸：{stance_part}" if stance_part else raw_rat
        clipped_solo = _clip_inner_stream_thought(combined)
        return f"[独处闪念]{clipped_solo}" if clipped_solo else None
    thought = ""
    pts = proposal.get("private_turn_state")
    if isinstance(pts, Mapping):
        raw_inner = pts.get("inner_state_summary")
        if isinstance(raw_inner, str) and raw_inner.strip():
            thought = raw_inner.strip()
    if not thought and proposal_id.startswith("proposal:proactive:"):
        appraisals = proposal.get("appraisals")
        if isinstance(appraisals, list) and appraisals:
            first_app = appraisals[0]
            if isinstance(first_app, Mapping) and isinstance(first_app.get("summary"), str):
                thought = first_app["summary"].strip()
        if not thought and isinstance(proposal.get("brief_rationale"), str):
            thought = str(proposal["brief_rationale"]).strip()
    if thought and proposal_id.startswith("proposal:proactive:"):
        pro_stance = str(proposal.get("stance") or "").strip()
        if (
            pro_stance
            and pro_stance.lower() not in _GENERIC_STANCE_PLACEHOLDERS
            and pro_stance not in thought
            and "分寸：" not in thought
        ):
            thought = f"{thought}，分寸：{pro_stance}"
    if not thought:
        return None
    clipped = _clip_inner_stream_thought(thought)
    if not clipped:
        return None
    if not clipped.startswith("[未开口]"):
        return f"[未开口]{clipped}"
    return clipped
@lru_cache(maxsize=4096)
def _extract_proposal_world_claims(
    proposal_id: str, proposal_json: str
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    try:
        proposal = json.loads(proposal_json)
    except Exception:
        return ()
    if not isinstance(proposal, Mapping):
        return ()
    extracted: list[tuple[str, str, tuple[str, ...]]] = []
    for change in proposal.get("proposed_changes") or ():
        if not isinstance(change, Mapping) or change.get("kind") != "expression_plan_transition":
            continue
        payload = change.get("payload")
        if not isinstance(payload, Mapping):
            continue
        raw_canonical = payload.get("canonical_json")
        if not isinstance(raw_canonical, str) or not raw_canonical:
            continue
        try:
            canonical = json.loads(raw_canonical)
        except Exception:
            continue
        if not isinstance(canonical, Mapping):
            continue
        for wc in canonical.get("world_claims") or ():
            if not isinstance(wc, Mapping):
                continue
            claim_text = str(wc.get("claim_text") or "").strip()
            scope = str(wc.get("scope") or "").strip()
            srefs = tuple(
                str(r).strip()
                for r in (wc.get("source_refs") or ())
                if isinstance(r, str) and str(r).strip()
            )
            if claim_text and srefs:
                extracted.append((claim_text, scope, srefs))
    return tuple(extracted)
@lru_cache(maxsize=4096)
def _extract_proposal_attended_refs(proposal_id: str, proposal_json: str) -> tuple[str, ...]:
    try:
        proposal = json.loads(proposal_json)
    except Exception:
        return ()
    if not isinstance(proposal, Mapping):
        return ()
    refs: list[str] = []
    seen: set[str] = set()

    def _add(ref_val: object) -> None:
        if not isinstance(ref_val, str):
            return
        r = ref_val.strip()
        if not r or r in seen:
            return
        if (
            "external-perception" in r
            or r.startswith(("perception:", "experience:", "life-influence:", "event:character-life-experience:"))
        ):
            seen.add(r)
            refs.append(r)

    for ev in proposal.get("evidence_refs") or ():
        if isinstance(ev, Mapping):
            _add(ev.get("ref_id"))
        elif isinstance(ev, str):
            _add(ev)
    for change in proposal.get("proposed_changes") or ():
        if not isinstance(change, Mapping):
            continue
        for ev in change.get("evidence_refs") or ():
            if isinstance(ev, str):
                _add(ev)
        if change.get("kind") != "expression_plan_transition":
            continue
        payload = change.get("payload")
        if not isinstance(payload, Mapping):
            continue
        raw_canonical = payload.get("canonical_json")
        if not isinstance(raw_canonical, str) or not raw_canonical:
            continue
        try:
            canonical = json.loads(raw_canonical)
        except Exception:
            continue
        if isinstance(canonical, Mapping):
            binding = canonical.get("proactive_source_plan_binding_v2")
            if isinstance(binding, Mapping):
                _add(binding.get("source_event_ref"))
            for wc in canonical.get("world_claims") or ():
                if isinstance(wc, Mapping):
                    for sr in wc.get("source_refs") or ():
                        _add(sr)
    return tuple(refs)


def _expand_disclosed_ref_keys(ref: str) -> tuple[str, ...]:
    ref_s = ref.strip()
    if not ref_s:
        return ()
    keys: list[str] = [ref_s]
    if ref_s.startswith("biography-coordinate:"):
        bare = ref_s.removeprefix("biography-coordinate:")
        if bare and bare not in keys:
            keys.append(bare)
        if ":occurrence:" in bare:
            occ = "occurrence:" + bare.split(":occurrence:", 1)[1]
            if occ not in keys:
                keys.append(occ)
    if ":window:" in ref_s:
        base_rec = ref_s.split(":window:", 1)[0]
        if base_rec and base_rec not in keys:
            keys.append(base_rec)
    if ref_s.startswith("event:external-perception:perception:"):
        tail = ref_s.removeprefix("event:external-perception:perception:")
        if tail:
            for extra in (f"life-influence:external-perception:{tail}", f"perception:{tail}"):
                if extra not in keys:
                    keys.append(extra)
    elif ref_s.startswith("life-influence:external-perception:"):
        tail = ref_s.removeprefix("life-influence:external-perception:")
        if tail:
            for extra in (f"event:external-perception:perception:{tail}", f"perception:{tail}"):
                if extra not in keys:
                    keys.append(extra)
    if ref_s.startswith("event:life-aftermath:settlement:occurrence:"):
        occ = "occurrence:" + ref_s.removeprefix("event:life-aftermath:settlement:occurrence:")
        if occ not in keys:
            keys.append(occ)
    elif ref_s.startswith("occurrence:"):
        settle = "event:life-aftermath:settlement:" + ref_s
        if settle not in keys:
            keys.append(settle)
    return tuple(keys)


_ASYMMETRY_PRIVACY_RANK: dict[str, int] = {
    "public": 0,
    "shareable": 1,
    "personal": 2,
    "private": 3,
    "withhold": 4,
}
_ASYMMETRY_SHAREABLE_PRIVACY: frozenset[str] = frozenset({"public", "shareable", "personal"})


def _asymmetry_to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _asymmetry_max_privacy(first: str | None, second: str | None) -> str:
    f = first if first in _ASYMMETRY_PRIVACY_RANK else "personal"
    s = second if second in _ASYMMETRY_PRIVACY_RANK else f
    return f if _ASYMMETRY_PRIVACY_RANK[f] >= _ASYMMETRY_PRIVACY_RANK[s] else s


def _is_counterpart_actor_ref(actor_ref: str, counterpart_actor_ref: str | None) -> bool:
    ref_s = actor_ref.strip()
    if not ref_s:
        return False
    if counterpart_actor_ref and ref_s == counterpart_actor_ref:
        return True
    return ref_s.startswith("user:")


def _is_ref_disclosed(
    refs: Sequence[object],
    disclosed_by_ref: Mapping[str, Mapping[str, str]],
) -> bool:
    if not disclosed_by_ref:
        return False
    for raw_ref in refs:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            continue
        for key in _expand_disclosed_ref_keys(raw_ref):
            if key in disclosed_by_ref:
                return True
    return False


def _clean_asymmetry_text(raw: str, *, max_chars: int = 110) -> str:
    normalized = raw.replace("「", "“").replace("」", "”")
    return _clip_narrative_clause(normalized, max_chars=max_chars)


def compile_subject_knowledge_asymmetry(
    projection: object,
    *,
    companion_texts: Sequence[str] = (),
    disclosed_by_ref: Mapping[str, Mapping[str, str]] = MappingProxyType({}),
    content_store: object | None = None,
    protagonist_actor_ref: str = "agent:companion",
    counterpart_actor_ref: str | None = None,
    window_days: int = 14,
) -> tuple[tuple[SubjectKnowledgeAnnotation, ...], tuple[UnsharedNpcUpdate, ...]]:
    """Compile lightweight, source-bound multi-agent information asymmetry annotations (N09).

    Hard invariants:
    - Withheld records (`privacy_class == "withhold"`) are completely excluded (zero leakage).
    - Off-screen NPC events that the protagonist did not participate in or perceive are excluded.
    - Private records (`privacy_class == "private"` not involving/asserted by counterpart) carry
      `keep_private_from_counterpart=True` and NEVER leak into `unshared_npc_updates`.
    - Zero false positives: empty dialogue never marks an event `counterpart_aware=True`, and
      generic location-only fallbacks never trigger text-substring false positives.
    """
    from ...npc_relationship_view import (
        _extract_stored_outcome_prose,
        _read_content_text,
        npc_display_name,
    )

    proj_now = getattr(projection, "logical_time", None)
    now_utc = _asymmetry_to_utc(proj_now) if isinstance(proj_now, datetime) else None
    window_delta = timedelta(days=max(1, int(window_days)))

    npcs = tuple(getattr(projection, "npcs", ()) or ())
    npc_by_ref: dict[str, object] = {}
    alias_to_npc_ref: dict[str, str] = {}
    npc_display_by_ref: dict[str, str] = {}
    npc_floor_by_ref: dict[str, str] = {}
    for npc in npcs:
        npc_id = getattr(npc, "npc_id", None)
        if not isinstance(npc_id, str) or not npc_id:
            continue
        npc_ref = f"npc:{npc_id}"
        npc_priv = str(getattr(npc, "privacy_class", "personal") or "personal")
        if npc_priv == "withhold":
            continue
        npc_by_ref[npc_ref] = npc
        alias_to_npc_ref[npc_ref] = npc_ref
        edge = getattr(npc, "promotion_edge", None)
        provisional = getattr(edge, "provisional_entity_ref", None)
        if isinstance(provisional, str) and provisional:
            alias_to_npc_ref[provisional] = npc_ref
        npc_display_by_ref[npc_ref] = npc_display_name(npc, content_store=content_store)
        npc_floor_by_ref[npc_ref] = npc_priv

    annotations: list[SubjectKnowledgeAnnotation] = []
    seen_annotation_keys: set[tuple[str, str]] = set()
    unshared_candidates_by_npc: dict[str, list[UnsharedNpcUpdate]] = {}

    # 1. Protagonist-observed settled WorldOccurrences involving registered NPCs
    npc_beat_counts: dict[str, int] = {}
    for occ in getattr(projection, "world_occurrences", ()) or ():
        if getattr(occ, "status", None) != "settled":
            continue
        parts = tuple(getattr(occ, "participant_refs", ()) or ())
        if protagonist_actor_ref not in parts:
            continue
        involved_npcs = sorted({alias_to_npc_ref[p] for p in parts if p in alias_to_npc_ref})
        if not involved_npcs:
            continue
        occ_vis = str(getattr(occ, "visibility", "personal") or "personal")
        if occ_vis == "withhold":
            continue
        result_id = getattr(occ, "result_id", None)
        selected_out = next(
            (
                co
                for co in (getattr(occ, "candidate_outcomes", ()) or ())
                if getattr(co, "result_id", None) == result_id
            ),
            None,
        )
        out_priv = (
            str(getattr(selected_out, "privacy_class", occ_vis) or occ_vis)
            if selected_out is not None
            else occ_vis
        )
        if out_priv == "withhold":
            continue
        source_ref = getattr(occ, "settlement_event_ref", None) or getattr(occ, "occurrence_id", None)
        if not isinstance(source_ref, str) or not source_ref:
            continue
        settled_at = _instant(getattr(occ, "settled_at", None))
        known_by = tuple(sorted({p for p in parts if isinstance(p, str) and p}))

        prose = ""
        has_substantive_prose = False
        if selected_out is not None:
            raw_txt = _read_content_text(
                content_store,
                getattr(selected_out, "content_ref", None)
                or getattr(selected_out, "result_payload_ref", None),
            )
            if raw_txt:
                prose = _extract_stored_outcome_prose(raw_txt)
                has_substantive_prose = bool(prose)
        if not prose:
            inline_summary = (
                getattr(occ, "summary", None)
                or getattr(occ, "premise", None)
                or getattr(selected_out, "text", None)
                if selected_out is not None
                else getattr(occ, "summary", None) or getattr(occ, "premise", None)
            )
            if isinstance(inline_summary, str) and inline_summary.strip():
                prose = _clean_asymmetry_text(inline_summary, max_chars=110)
                has_substantive_prose = bool(prose)

        in_window = (
            now_utc is None
            or settled_at is None
            or (_asymmetry_to_utc(now_utc) - _asymmetry_to_utc(settled_at)) <= window_delta
        )
        counterpart_in_scene = any(
            _is_counterpart_actor_ref(actor, counterpart_actor_ref) for actor in known_by
        )
        disclosed_by_ref_hit = _is_ref_disclosed(
            (source_ref, getattr(occ, "occurrence_id", None)),
            disclosed_by_ref,
        )

        for npc_ref in involved_npcs:
            eff_priv = _asymmetry_max_privacy(
                npc_floor_by_ref.get(npc_ref, "personal"),
                _asymmetry_max_privacy(occ_vis, out_priv),
            )
            if eff_priv == "withhold":
                continue
            disp = npc_display_by_ref.get(npc_ref, npc_ref)
            summary = prose
            if not summary:
                loc = str(getattr(occ, "location_ref", "") or "").rsplit(":", 1)[-1]
                summary = f"和{disp}在{loc}碰过面" if loc else f"和{disp}有过一次照面"
            mentioned_in_chat = (
                has_substantive_prose
                and bool(companion_texts)
                and not _is_unshared_in_companion_dialogue(summary, companion_texts)
            )
            counterpart_aware = counterpart_in_scene or disclosed_by_ref_hit or mentioned_in_chat
            keep_private = eff_priv == "private" and not counterpart_aware

            ann_key = (npc_ref, source_ref)
            if ann_key not in seen_annotation_keys:
                seen_annotation_keys.add(ann_key)
                annotations.append(
                    SubjectKnowledgeAnnotation(
                        subject_ref=npc_ref,
                        source_ref=source_ref,
                        summary=summary,
                        privacy_label=eff_priv,
                        known_by_actors=known_by,
                        counterpart_aware=counterpart_aware,
                        keep_private_from_counterpart=keep_private,
                        occurred_at=settled_at,
                        source_kind="npc_event",
                    )
                )
            if in_window:
                npc_beat_counts[npc_ref] = npc_beat_counts.get(npc_ref, 0) + 1
            if (
                in_window
                and not counterpart_aware
                and not keep_private
                and eff_priv in _ASYMMETRY_SHAREABLE_PRIVACY
            ):
                unshared_candidates_by_npc.setdefault(npc_ref, []).append(
                    UnsharedNpcUpdate(
                        npc_ref=npc_ref,
                        display_name=disp,
                        source_ref=source_ref,
                        summary=summary,
                        privacy_label=eff_priv,
                        known_by_actors=known_by,
                        counterpart_aware=False,
                        keep_private_from_counterpart=False,
                        occurred_at=settled_at,
                        arc_status="recent_shift",
                    )
                )

    # 2. Active / planned shared NPC plans involving protagonist
    for plan in getattr(projection, "plans", ()) or ():
        if getattr(plan, "status", None) not in {"planned", "active"}:
            continue
        plan_priv = str(getattr(plan, "privacy_class", "personal") or "personal")
        if plan_priv == "withhold":
            continue
        parts = tuple(getattr(plan, "participant_refs", ()) or ())
        if protagonist_actor_ref not in parts:
            continue
        owner = getattr(plan, "owner_actor_ref", None)
        involved_npcs = sorted(
            {
                alias_to_npc_ref[p]
                for p in (*parts, *([owner] if isinstance(owner, str) else ()))
                if p in alias_to_npc_ref
            }
        )
        if not involved_npcs:
            continue
        origin = getattr(plan, "authority_origin", None)
        source_ref = getattr(origin, "accepted_event_ref", None) or getattr(plan, "plan_id", None)
        if not isinstance(source_ref, str) or not source_ref:
            continue
        plan_at = _instant(
            getattr(plan, "last_transitioned_at", None)
            or (
                getattr(plan.scheduled_window, "opens_at", None)
                if getattr(plan, "scheduled_window", None) is not None
                else None
            )
        )
        known_by = tuple(
            sorted({p for p in (*parts, *([owner] if isinstance(owner, str) else ())) if isinstance(p, str) and p})
        )
        act_kind = _clean_asymmetry_text(
            str(getattr(plan, "activity_kind", None) or "共同安排"),
            max_chars=56,
        )
        counterpart_in_plan = any(
            _is_counterpart_actor_ref(actor, counterpart_actor_ref) for actor in known_by
        )
        disclosed_hit = _is_ref_disclosed((source_ref, getattr(plan, "plan_id", None)), disclosed_by_ref)
        for npc_ref in involved_npcs:
            eff_priv = _asymmetry_max_privacy(npc_floor_by_ref.get(npc_ref, "personal"), plan_priv)
            if eff_priv == "withhold":
                continue
            disp = npc_display_by_ref.get(npc_ref, npc_ref)
            summary = f"和{disp}约了后续安排：{act_kind}"
            mentioned_in_chat = (
                bool(companion_texts)
                and len(act_kind) >= 4
                and not _is_unshared_in_companion_dialogue(summary, companion_texts)
            )
            counterpart_aware = counterpart_in_plan or disclosed_hit or mentioned_in_chat
            keep_private = eff_priv == "private" and not counterpart_aware
            ann_key = (npc_ref, source_ref)
            if ann_key not in seen_annotation_keys:
                seen_annotation_keys.add(ann_key)
                annotations.append(
                    SubjectKnowledgeAnnotation(
                        subject_ref=npc_ref,
                        source_ref=source_ref,
                        summary=summary,
                        privacy_label=eff_priv,
                        known_by_actors=known_by,
                        counterpart_aware=counterpart_aware,
                        keep_private_from_counterpart=keep_private,
                        occurred_at=plan_at,
                        source_kind="npc_plan",
                    )
                )
            if (
                not counterpart_aware
                and not keep_private
                and eff_priv in _ASYMMETRY_SHAREABLE_PRIVACY
            ):
                unshared_candidates_by_npc.setdefault(npc_ref, []).append(
                    UnsharedNpcUpdate(
                        npc_ref=npc_ref,
                        display_name=disp,
                        source_ref=source_ref,
                        summary=summary,
                        privacy_label=eff_priv,
                        known_by_actors=known_by,
                        counterpart_aware=False,
                        keep_private_from_counterpart=False,
                        occurred_at=plan_at,
                        arc_status="active_shared_plan",
                    )
                )

    # 3. Accepted ExternalPerceptionRecorded referencing registered NPCs
    for perc in getattr(projection, "external_perceptions", ()) or ():
        if getattr(perc, "actor_ref", None) != protagonist_actor_ref:
            continue
        perc_priv = str(getattr(perc, "privacy_class", "shareable") or "shareable")
        if perc_priv == "withhold":
            continue
        attended = tuple(getattr(perc, "attended_context_refs", ()) or ())
        involved_npcs = sorted({alias_to_npc_ref[p] for p in attended if p in alias_to_npc_ref})
        if not involved_npcs:
            continue
        source_ref = getattr(perc, "accepted_event_ref", None)
        if not isinstance(source_ref, str) or not source_ref:
            continue
        perc_at = _instant(
            getattr(perc, "encountered_world_time", None)
            or getattr(perc, "observed_wall_time", None)
            or getattr(perc, "perceived_at", None)
            or getattr(perc, "observed_at", None)
        )
        in_window = (
            now_utc is None
            or perc_at is None
            or (_asymmetry_to_utc(now_utc) - _asymmetry_to_utc(perc_at)) <= window_delta
        )
        perc_txt = _clean_asymmetry_text(
            str(getattr(perc, "subjective_summary", None) or getattr(perc, "headline", None) or ""),
            max_chars=100,
        )
        if not perc_txt:
            continue
        disclosed_hit = _is_ref_disclosed((source_ref, getattr(perc, "perception_id", None)), disclosed_by_ref)
        mentioned = bool(companion_texts) and not _is_unshared_in_companion_dialogue(perc_txt, companion_texts)
        for npc_ref in involved_npcs:
            eff_priv = _asymmetry_max_privacy(npc_floor_by_ref.get(npc_ref, "personal"), perc_priv)
            if eff_priv == "withhold":
                continue
            disp = npc_display_by_ref.get(npc_ref, npc_ref)
            counterpart_aware = disclosed_hit or mentioned
            keep_private = eff_priv == "private" and not counterpart_aware
            ann_key = (npc_ref, source_ref)
            if ann_key not in seen_annotation_keys:
                seen_annotation_keys.add(ann_key)
                annotations.append(
                    SubjectKnowledgeAnnotation(
                        subject_ref=npc_ref,
                        source_ref=source_ref,
                        summary=perc_txt,
                        privacy_label=eff_priv,
                        known_by_actors=(protagonist_actor_ref,),
                        counterpart_aware=counterpart_aware,
                        keep_private_from_counterpart=keep_private,
                        occurred_at=perc_at,
                        source_kind="external_perception",
                    )
                )
            if (
                in_window
                and not counterpart_aware
                and not keep_private
                and eff_priv in _ASYMMETRY_SHAREABLE_PRIVACY
            ):
                unshared_candidates_by_npc.setdefault(npc_ref, []).append(
                    UnsharedNpcUpdate(
                        npc_ref=npc_ref,
                        display_name=disp,
                        source_ref=source_ref,
                        summary=perc_txt,
                        privacy_label=eff_priv,
                        known_by_actors=(protagonist_actor_ref,),
                        counterpart_aware=False,
                        keep_private_from_counterpart=False,
                        occurred_at=perc_at,
                        arc_status="recent_shift",
                    )
                )

    # 4. Protagonist->NPC private slow relationship adjustments (always private; never unshared gossip)
    for adj in getattr(projection, "relationship_adjustments", ()) or ():
        subj = getattr(adj, "subject_ref", None)
        if not isinstance(subj, str) or subj not in npc_by_ref:
            continue
        if getattr(adj, "compensates_adjustment_id", None) is not None:
            continue
        source_ref = getattr(adj, "adjustment_id", None)
        if not isinstance(source_ref, str) or not source_ref:
            continue
        adj_at = _instant(getattr(adj, "adjusted_at", None))
        rationale = _clean_asymmetry_text(str(getattr(adj, "rationale_code", "") or ""), max_chars=96)
        if not rationale:
            continue
        counterpart_aware = _is_ref_disclosed((source_ref,), disclosed_by_ref) or (
            bool(companion_texts) and not _is_unshared_in_companion_dialogue(rationale, companion_texts)
        )
        ann_key = (subj, source_ref)
        if ann_key not in seen_annotation_keys:
            seen_annotation_keys.add(ann_key)
            annotations.append(
                SubjectKnowledgeAnnotation(
                    subject_ref=subj,
                    source_ref=source_ref,
                    summary=rationale,
                    privacy_label="private",
                    known_by_actors=(protagonist_actor_ref,),
                    counterpart_aware=counterpart_aware,
                    keep_private_from_counterpart=not counterpart_aware,
                    occurred_at=adj_at,
                    source_kind="npc_relationship",
                )
            )

    # 5. Active committed Facts (per-subject epistemic ownership & secrecy markers)
    for fact in getattr(projection, "facts", ()) or ():
        vals = getattr(fact, "values", None)
        if vals is None:
            continue
        if getattr(vals, "status", "active") != "active":
            continue
        fact_priv = str(getattr(vals, "privacy_class", "personal") or "personal")
        if fact_priv == "withhold":
            continue
        subject_ref = str(getattr(vals, "subject_ref", "") or "").strip()
        fact_id = str(getattr(fact, "fact_id", "") or "").strip()
        if not subject_ref or not fact_id:
            continue
        origin = getattr(fact, "origin", None)
        accepted_ref = getattr(origin, "accepted_event_ref", None)
        source_ref = accepted_ref if isinstance(accepted_ref, str) and accepted_ref else fact_id
        binding = getattr(vals, "assertion_binding", None)
        source_kind_val = getattr(binding, "source_kind", None) if binding is not None else None
        asserted_by = getattr(binding, "actor_ref", None) if binding is not None else None

        known_set: set[str] = {protagonist_actor_ref}
        if isinstance(asserted_by, str) and asserted_by.strip():
            known_set.add(asserted_by.strip())
        if source_kind_val == "observed_message" and _is_counterpart_actor_ref(subject_ref, counterpart_actor_ref):
            known_set.add(subject_ref)
        known_by = tuple(sorted(known_set))

        raw_fact_txt = _read_content_text(content_store, getattr(vals, "value_ref", None))
        has_substantive_fact = bool(isinstance(raw_fact_txt, str) and raw_fact_txt.strip())
        summary = (
            _clean_asymmetry_text(raw_fact_txt, max_chars=100)
            if has_substantive_fact and isinstance(raw_fact_txt, str)
            else str(getattr(vals, "predicate_code", None) or fact_id)
        )
        counterpart_asserted = any(
            _is_counterpart_actor_ref(actor, counterpart_actor_ref) for actor in known_by
        )
        disclosed_hit = _is_ref_disclosed((fact_id, source_ref), disclosed_by_ref)
        mentioned = (
            has_substantive_fact
            and bool(companion_texts)
            and not _is_unshared_in_companion_dialogue(summary, companion_texts)
        )
        counterpart_aware = counterpart_asserted or disclosed_hit or mentioned
        keep_private = fact_priv == "private" and not counterpart_aware
        fact_at = _instant(getattr(fact, "updated_at", None) or getattr(fact, "committed_at", None))
        ann_key = (subject_ref, source_ref)
        if ann_key not in seen_annotation_keys:
            seen_annotation_keys.add(ann_key)
            annotations.append(
                SubjectKnowledgeAnnotation(
                    subject_ref=subject_ref,
                    source_ref=source_ref,
                    summary=summary,
                    privacy_label=fact_priv,
                    known_by_actors=known_by,
                    counterpart_aware=counterpart_aware,
                    keep_private_from_counterpart=keep_private,
                    occurred_at=fact_at,
                    source_kind="fact",
                )
            )

    # Pick freshest unshared shareable/personal update per NPC, enriched with multi-beat status
    unshared_updates: list[UnsharedNpcUpdate] = []
    for npc_ref, candidates in unshared_candidates_by_npc.items():
        candidates.sort(
            key=lambda item: (
                _asymmetry_to_utc(item.occurred_at)
                if isinstance(item.occurred_at, datetime)
                else datetime.min.replace(tzinfo=UTC),
                item.source_ref,
            ),
            reverse=True,
        )
        top = candidates[0]
        arc_status = (
            "active_shared_plan"
            if top.arc_status == "active_shared_plan"
            else ("ongoing_unresolved" if npc_beat_counts.get(npc_ref, 0) >= 2 else top.arc_status)
        )
        unshared_updates.append(
            UnsharedNpcUpdate(
                npc_ref=top.npc_ref,
                display_name=top.display_name,
                source_ref=top.source_ref,
                summary=top.summary,
                privacy_label=top.privacy_label,
                known_by_actors=top.known_by_actors,
                counterpart_aware=False,
                keep_private_from_counterpart=False,
                occurred_at=top.occurred_at,
                arc_status=arc_status,
            )
        )
    unshared_updates.sort(
        key=lambda item: (
            0 if item.arc_status == "ongoing_unresolved" else (1 if item.arc_status == "active_shared_plan" else 2),
            -(_asymmetry_to_utc(item.occurred_at).timestamp()) if isinstance(item.occurred_at, datetime) else 0.0,
            item.npc_ref,
        )
    )
    annotations.sort(
        key=lambda item: (
            -(_asymmetry_to_utc(item.occurred_at).timestamp()) if isinstance(item.occurred_at, datetime) else 0.0,
            item.subject_ref,
            item.source_ref,
        )
    )
    return tuple(annotations[:64]), tuple(unshared_updates[:6])


def compile_chat_disclosure_ledger(
    projection: object,
    *,
    content_store: object | None = None,
    protagonist_actor_ref: str = "agent:companion",
    counterpart_actor_ref: str | None = None,
) -> ChatDisclosureLedger:
    raw_receipts = getattr(projection, "execution_receipts", None)
    raw_proposal_audits = getattr(projection, "proposal_audits", ()) or ()
    has_asymmetry_sources = bool(
        getattr(projection, "npcs", ())
        or getattr(projection, "facts", ())
        or getattr(projection, "world_occurrences", ())
        or getattr(projection, "relationship_adjustments", ())
    )
    if raw_receipts is None and not raw_proposal_audits and not has_asymmetry_sources:
        return ChatDisclosureLedger()
    receipts = raw_receipts or ()
    delivered_actions = {
        r.action_id
        for r in receipts
        if getattr(r, "observed_state", None) in {"provider_accepted", "delivered", "unknown"}
        and isinstance(getattr(r, "action_id", None), str)
    }
    proj_now = getattr(projection, "logical_time", None)
    receipt_msg_by_action: dict[str, tuple[str, datetime]] = {}
    if isinstance(proj_now, datetime):
        for r in receipts:
            act_id = getattr(r, "action_id", None)
            obs_state = getattr(r, "observed_state", None)
            prov_ref = str(getattr(r, "provider_ref", None) or getattr(r, "provider_receipt_ref", None) or "")
            raw_rec_at = getattr(r, "received_at", None) or getattr(r, "recorded_at", None)
            rec_at = (
                raw_rec_at
                if isinstance(raw_rec_at, datetime) and raw_rec_at.tzinfo is not None
                else _instant(raw_rec_at)
            )
            if (
                not isinstance(act_id, str)
                or obs_state not in {"provider_accepted", "delivered"}
                or rec_at is None
            ):
                continue
            trimmed_ref = prov_ref.removesuffix(":verified")
            parts_ref = trimmed_ref.split(":", 2)
            if len(parts_ref) == 3 and parts_ref[0] == "platform" and parts_ref[1] in {"message_id", "id", "msg_id"} and parts_ref[2]:
                prev_entry = receipt_msg_by_action.get(act_id)
                if prev_entry is None or rec_at < prev_entry[1]:
                    receipt_msg_by_action[act_id] = (parts_ref[2], rec_at)
    raw_stored_payloads = getattr(projection, "stored_message_payloads", ()) or ()
    stored_payloads: dict[str, str] = {}
    if isinstance(raw_stored_payloads, Mapping):
        for k, v in raw_stored_payloads.items():
            if isinstance(k, str) and isinstance(v, str):
                stored_payloads[k] = v
    else:
        for item in raw_stored_payloads:
            pref = getattr(item, "payload_ref", None)
            txt = getattr(item, "text", None)
            if isinstance(pref, str) and isinstance(txt, str):
                stored_payloads[pref] = txt
    proposal_audits = {
        getattr(a, "proposal_id", ""): a
        for a in (getattr(projection, "proposal_audits", ()) or ())
        if getattr(a, "proposal_id", None)
    }
    texts: list[str] = []
    seen_texts: set[str] = set()
    disclosed_by_ref: dict[str, dict[str, str]] = {}
    recalled_own_ids: set[str] = set()
    recent_own_candidates: list[tuple[str, datetime, str]] = []
    for manifest in getattr(projection, "expression_plan_manifests", ()) or ():
        beats = getattr(manifest, "beats", ()) or ()
        delivered_beats = []
        for b in beats:
            act_id = getattr(b, "action_id", None) or getattr(
                getattr(b, "action", None), "action_id", None
            )
            if act_id in delivered_actions or (
                not delivered_actions and getattr(manifest, "acceptance_event_ref", None)
            ):
                delivered_beats.append(b)
        if not delivered_beats:
            continue
        for b in delivered_beats:
            act_id = getattr(b, "action_id", None) or getattr(
                getattr(b, "action", None), "action_id", None
            )
            pref = getattr(b, "payload_ref", None)
            txt = (
                getattr(b, "text", None)
                or (stored_payloads.get(pref) if isinstance(pref, str) else None)
            )
            if isinstance(txt, str) and txt.strip():
                stripped_txt = txt.strip()
                recall_match = re.match(r"^\[CQ:recall,id=([A-Za-z0-9_-]{1,64})\]\Z", stripped_txt)
                if recall_match is not None:
                    recalled_own_ids.add(recall_match.group(1))
                    continue
                if stripped_txt == "[CQ:poke]":
                    if "[戳了戳对方]" not in seen_texts:
                        seen_texts.add("[戳了戳对方]")
                        texts.append("[戳了戳对方]")
                    continue
                if stripped_txt not in seen_texts:
                    seen_texts.add(stripped_txt)
                    texts.append(stripped_txt)
                if isinstance(act_id, str) and act_id in receipt_msg_by_action:
                    msg_id, sent_dt = receipt_msg_by_action[act_id]
                    recent_own_candidates.append((msg_id, sent_dt, stripped_txt))
            elif isinstance(act_id, str) and act_id in receipt_msg_by_action:
                msg_id, sent_dt = receipt_msg_by_action[act_id]
                recent_own_candidates.append((msg_id, sent_dt, "[表情包/图片]"))
        prop_id = getattr(manifest, "proposal_id", None)
        audit = proposal_audits.get(prop_id) if isinstance(prop_id, str) else None
        prop_json = getattr(audit, "proposal_json", None) if audit is not None else None
        if isinstance(prop_id, str) and isinstance(prop_json, str) and prop_json:
            for claim_text, scope, srefs in _extract_proposal_world_claims(prop_id, prop_json):
                entry = {
                    "claim_text": claim_text,
                    "scope": scope,
                    "proposal_id": prop_id,
                }
                for sref in srefs:
                    for expanded in _expand_disclosed_ref_keys(sref):
                        disclosed_by_ref[expanded] = entry
            first_beat_text = next(
                (
                    str(getattr(b, "text", None) or stored_payloads.get(str(getattr(b, "payload_ref", None) or "")) or "").strip()
                    for b in delivered_beats
                    if str(getattr(b, "text", None) or stored_payloads.get(str(getattr(b, "payload_ref", None) or "")) or "").strip()
                ),
                "",
            )
            if first_beat_text:
                for att_ref in _extract_proposal_attended_refs(prop_id, prop_json):
                    for expanded in _expand_disclosed_ref_keys(att_ref):
                        disclosed_by_ref.setdefault(
                            expanded,
                            {
                                "claim_text": first_beat_text[:120],
                                "scope": "attended_disclosure",
                                "proposal_id": prop_id,
                            },
                        )
    for m_reply in getattr(projection, "minimal_reply_manifests", ()) or ():
        act_id = getattr(m_reply, "action_id", None)
        if act_id not in delivered_actions:
            continue
        pref = getattr(m_reply, "payload_ref", None) or getattr(
            m_reply, "message_payload_ref", None
        )
        txt = (
            getattr(m_reply, "text", None)
            or (stored_payloads.get(pref) if isinstance(pref, str) else None)
        )
        if isinstance(txt, str) and txt.strip():
            stripped_txt = txt.strip()
            recall_match = re.match(r"^\[CQ:recall,id=([A-Za-z0-9_-]{1,64})\]\Z", stripped_txt)
            if recall_match is not None:
                recalled_own_ids.add(recall_match.group(1))
                continue
            if stripped_txt == "[CQ:poke]":
                if "[戳了戳对方]" not in seen_texts:
                    seen_texts.add("[戳了戳对方]")
                    texts.append("[戳了戳对方]")
                continue
            if stripped_txt not in seen_texts:
                seen_texts.add(stripped_txt)
                texts.append(stripped_txt)
            if isinstance(act_id, str) and act_id in receipt_msg_by_action:
                msg_id, sent_dt = receipt_msg_by_action[act_id]
                recent_own_candidates.append((msg_id, sent_dt, stripped_txt))
    recallable_tuples: list[dict[str, object]] = []
    if isinstance(proj_now, datetime) and recent_own_candidates:
        seen_recallable_ids: set[str] = set()
        for msg_id, sent_dt, snippet in sorted(
            recent_own_candidates, key=lambda item: item[1], reverse=True
        ):
            if msg_id in recalled_own_ids or msg_id in seen_recallable_ids:
                continue
            elapsed_s = (proj_now - sent_dt).total_seconds()
            if 0.0 <= elapsed_s <= 115.0:
                seen_recallable_ids.add(msg_id)
                recallable_tuples.append(
                    {
                        "message_id": msg_id,
                        "sent_ago_seconds": int(elapsed_s),
                        "text": snippet[:60],
                    }
                )
            if len(recallable_tuples) >= 4:
                break
    event_time_by_id: dict[str, datetime] = {}
    rev_time_by_rev: dict[int, datetime] = {}
    min_window_rev: int | None = None
    min_window_time: datetime | None = None
    if isinstance(proj_now, datetime):
        raw_event_refs = getattr(projection, "committed_world_event_refs", ()) or ()
        for ev in list(raw_event_refs)[-4096:]:
            ev_dt = _instant(getattr(ev, "logical_time", None))
            if ev_dt is None:
                continue
            ev_id = getattr(ev, "event_id", None)
            if isinstance(ev_id, str) and ev_id:
                event_time_by_id[ev_id] = ev_dt
            ev_rev = getattr(ev, "world_revision", None)
            if isinstance(ev_rev, int) and not isinstance(ev_rev, bool):
                rev_time_by_rev[ev_rev] = ev_dt
                if min_window_rev is None or ev_rev < min_window_rev:
                    min_window_rev = ev_rev
                    min_window_time = ev_dt
    inner_stream_rev: list[str] = []
    seen_inner_thoughts: set[str] = set()
    seen_inner_bigrams: list[set[str]] = []
    audit_seq = list(raw_proposal_audits)
    _iso_ts_re = re.compile(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
    )
    for audit_item in reversed(audit_seq[-36:]):
        p_id = getattr(audit_item, "proposal_id", None)
        p_json = getattr(audit_item, "proposal_json", None)
        if not isinstance(p_id, str) or not isinstance(p_json, str) or not p_json:
            continue
        if isinstance(proj_now, datetime):
            ev_ref = getattr(audit_item, "event_ref", None)
            eval_rev = getattr(audit_item, "evaluated_world_revision", None)
            trig_ref = str(getattr(audit_item, "trigger_ref", None) or "")
            audit_dt: datetime | None = None
            if isinstance(ev_ref, str) and ev_ref in event_time_by_id:
                audit_dt = event_time_by_id[ev_ref]
            elif isinstance(eval_rev, int) and not isinstance(eval_rev, bool) and eval_rev in rev_time_by_rev:
                audit_dt = rev_time_by_rev[eval_rev]
            else:
                m_iso = _iso_ts_re.search(trig_ref)
                if m_iso is not None:
                    audit_dt = _instant(m_iso.group(0))
                elif (
                    isinstance(eval_rev, int)
                    and not isinstance(eval_rev, bool)
                    and min_window_rev is not None
                    and eval_rev < min_window_rev
                    and min_window_time is not None
                ):
                    audit_dt = min_window_time
            if audit_dt is not None:
                age_sec = (proj_now - audit_dt).total_seconds()
                if age_sec < -60.0 or age_sec > 4 * 3600:
                    continue
        extracted_thought = _extract_proposal_inner_thought(p_id, p_json)
        if not extracted_thought:
            continue
        stripped_thought = (
            extracted_thought.removeprefix("[未开口]")
            .removeprefix("[独处闪念]")
            .strip()
        )
        dedup_key = stripped_thought[:24]
        if dedup_key in seen_inner_thoughts:
            continue
        cjk_body = "".join(re.findall(r"[\u4e00-\u9fff]+", stripped_thought))
        cur_bg = (
            {cjk_body[idx : idx + 2] for idx in range(len(cjk_body) - 1)}
            if len(cjk_body) >= 12
            else set()
        )
        if cur_bg and any(
            len(cur_bg & prev_bg) / max(1, min(len(cur_bg), len(prev_bg))) >= 0.65
            for prev_bg in seen_inner_bigrams
        ):
            continue
        seen_inner_thoughts.add(dedup_key)
        if cur_bg:
            seen_inner_bigrams.append(cur_bg)
        inner_stream_rev.append(extracted_thought)
        if len(inner_stream_rev) >= 4:
            break
    inner_stream_rev.reverse()
    subject_annotations, unshared_npc_updates = compile_subject_knowledge_asymmetry(
        projection,
        companion_texts=texts,
        disclosed_by_ref=disclosed_by_ref,
        content_store=content_store,
        protagonist_actor_ref=protagonist_actor_ref,
        counterpart_actor_ref=counterpart_actor_ref,
    )
    return ChatDisclosureLedger(
        all_companion_texts=tuple(texts),
        disclosed_claims_by_ref=MappingProxyType(disclosed_by_ref),
        recallable_own_messages=tuple(recallable_tuples),
        enforce_recall_window=isinstance(proj_now, datetime),
        recent_inner_stream=tuple(inner_stream_rev),
        subject_knowledge_annotations=subject_annotations,
        unshared_npc_updates=unshared_npc_updates,
    )
def register_chat_disclosure_ledger(
    projection: object,
    *,
    world_id: str | None = None,
) -> ChatDisclosureLedger:
    ledger = compile_chat_disclosure_ledger(projection)
    w_id = world_id or str(getattr(projection, "world_id", "") or "")
    w_rev = getattr(projection, "world_revision", 0)
    d_rev = getattr(projection, "deliberation_revision", 0)
    l_seq = getattr(projection, "ledger_sequence", 0)
    if (
        isinstance(w_rev, int)
        and isinstance(d_rev, int)
        and isinstance(l_seq, int)
        and w_rev > 0
        and l_seq > 0
    ):
        for key in (
            (w_id, w_rev, d_rev, l_seq),
            ("", w_rev, d_rev, l_seq),
        ):
            _DISCLOSURE_LEDGER_BY_CURSOR.pop(key, None)
            _DISCLOSURE_LEDGER_BY_CURSOR[key] = ledger
        while len(_DISCLOSURE_LEDGER_BY_CURSOR) > 64:
            _DISCLOSURE_LEDGER_BY_CURSOR.popitem(last=False)
    return ledger
def lookup_chat_disclosure_ledger(
    *,
    world_id: str | None = None,
    cursor: object = None,
) -> ChatDisclosureLedger | None:
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None:
        return active
    if cursor is None:
        return None
    if isinstance(cursor, Mapping):
        w_rev = cursor.get("world_revision")
        d_rev = cursor.get("deliberation_revision", 0)
        l_seq = cursor.get("ledger_sequence")
    else:
        w_rev = getattr(cursor, "world_revision", None)
        d_rev = getattr(cursor, "deliberation_revision", 0)
        l_seq = getattr(cursor, "ledger_sequence", None)
    if not (isinstance(w_rev, int) and isinstance(d_rev, int) and isinstance(l_seq, int)):
        return None
    w_id = str(world_id or "")
    return _DISCLOSURE_LEDGER_BY_CURSOR.get((w_id, w_rev, d_rev, l_seq)) or (
        _DISCLOSURE_LEDGER_BY_CURSOR.get(("", w_rev, d_rev, l_seq)) if not w_id else None
    )
@contextmanager
def chat_disclosure_ledger_scope(
    projection_or_ledger: object,
    *,
    world_id: str | None = None,
) -> Iterator[ChatDisclosureLedger | None]:
    if projection_or_ledger is None:
        yield _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
        return
    ledger = (
        projection_or_ledger
        if isinstance(projection_or_ledger, ChatDisclosureLedger)
        else register_chat_disclosure_ledger(projection_or_ledger, world_id=world_id)
    )
    token = _ACTIVE_CHAT_DISCLOSURE_LEDGER.set(ledger)
    try:
        yield ledger
    finally:
        _ACTIVE_CHAT_DISCLOSURE_LEDGER.reset(token)
def _has_disclosure_ledger(materials: Mapping[str, object] | None = None) -> bool:
    if _ACTIVE_CHAT_DISCLOSURE_LEDGER.get() is not None:
        return True
    if isinstance(materials, Mapping) and materials.get("chat_disclosure_ledger") is not None:
        return True
    return False
def _lookup_disclosed_claim(
    refs: Sequence[object],
    materials: Mapping[str, object] | None = None,
    *,
    coordinate_summary: str | None = None,
) -> dict[str, str] | None:
    disclosed_map: Mapping[str, dict[str, str]] | None = None
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None and active.disclosed_claims_by_ref:
        disclosed_map = active.disclosed_claims_by_ref
    elif isinstance(materials, Mapping):
        inline_ledger = materials.get("chat_disclosure_ledger")
        if isinstance(inline_ledger, ChatDisclosureLedger):
            disclosed_map = inline_ledger.disclosed_claims_by_ref
        elif isinstance(inline_ledger, Mapping) and isinstance(
            inline_ledger.get("disclosed_claims_by_ref"), Mapping
        ):
            disclosed_map = inline_ledger["disclosed_claims_by_ref"]
    if not disclosed_map:
        return None
    for raw_ref in refs:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            continue
        for key in _expand_disclosed_ref_keys(raw_ref):
            found = disclosed_map.get(key)
            if isinstance(found, dict) and found.get("claim_text"):
                return found
    if isinstance(coordinate_summary, str) and coordinate_summary.strip():
        for key, entry in disclosed_map.items():
            if (
                isinstance(key, str)
                and key.startswith("biography-coordinate:sha256:")
                and isinstance(entry, dict)
                and isinstance(entry.get("claim_text"), str)
                and not _is_unshared_in_companion_dialogue(
                    coordinate_summary, (entry["claim_text"],)
                )
            ):
                return entry
    return None
def _extract_recent_inner_stream(
    materials: Mapping[str, object] | None = None,
) -> tuple[str, ...]:
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None and active.recent_inner_stream:
        return active.recent_inner_stream
    if isinstance(materials, Mapping):
        inline_ledger = materials.get("chat_disclosure_ledger")
        if isinstance(inline_ledger, ChatDisclosureLedger) and inline_ledger.recent_inner_stream:
            return inline_ledger.recent_inner_stream
        if isinstance(inline_ledger, Mapping) and isinstance(
            inline_ledger.get("recent_inner_stream"), (list, tuple)
        ):
            return tuple(
                str(t).strip()
                for t in inline_ledger["recent_inner_stream"]
                if isinstance(t, str) and str(t).strip()
            )
    return ()
def _extract_companion_chat_texts(materials: Mapping[str, object]) -> tuple[str, ...]:
    texts: list[str] = []
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None and active.all_companion_texts:
        texts.extend(active.all_companion_texts)
    inline_ledger = materials.get("chat_disclosure_ledger")
    if isinstance(inline_ledger, ChatDisclosureLedger) and inline_ledger.all_companion_texts:
        texts.extend(inline_ledger.all_companion_texts)
    elif isinstance(inline_ledger, Mapping) and isinstance(
        inline_ledger.get("all_companion_texts"), (list, tuple)
    ):
        texts.extend(
            str(t).strip()
            for t in inline_ledger["all_companion_texts"]
            if isinstance(t, str) and str(t).strip()
        )
    recent_diag = materials.get("recent_dialogue")
    diag_rows: list[object] = []
    if isinstance(recent_diag, list):
        diag_rows.extend(recent_diag)
    elif isinstance(recent_diag, Mapping):
        for k in ("stable_turns", "volatile_tail", "volatile_last_turn"):
            sub = recent_diag.get(k)
            if isinstance(sub, list):
                diag_rows.extend(sub)
            elif isinstance(sub, Mapping):
                diag_rows.append(sub)
    for row in diag_rows:
        if not isinstance(row, Mapping):
            continue
        spk = str(row.get("speaker") or row.get("speaker_ref") or "")
        if spk == "companion" or spk.startswith(("companion:", "agent:companion")):
            txt = row.get("text") or row.get("content")
            if isinstance(txt, str) and txt.strip():
                texts.append(txt.strip())
    conv = materials.get("conversation")
    conv_lines: list[str] = []
    if isinstance(conv, list):
        conv_lines.extend(line for line in conv if isinstance(line, str))
    elif isinstance(conv, Mapping) and isinstance(conv.get("entries"), list):
        for entry in conv.get("entries", []):
            if isinstance(entry, Mapping) and isinstance(entry.get("line"), str):
                conv_lines.append(entry["line"])
    for line in conv_lines:
        if line.startswith("我") and "：" in line:
            body = line.split("：", 1)[1].strip()
            if body:
                texts.append(body)
    folded = materials.get("folded_dialogue")
    fold_rows = (
        folded.get("episodes")
        if isinstance(folded, Mapping) and isinstance(folded.get("episodes"), list)
        else folded
        if isinstance(folded, list)
        else []
    )
    for ep in fold_rows:
        if not isinstance(ep, Mapping):
            continue
        line_val = ep.get("line")
        if isinstance(line_val, str) and line_val.startswith("companion: "):
            texts.append(line_val.split("companion: ", 1)[1].strip())
        lines_val = ep.get("lines")
        if isinstance(lines_val, list):
            for l_item in lines_val:
                if isinstance(l_item, str):
                    if l_item.startswith("companion: "):
                        texts.append(l_item.split("companion: ", 1)[1].strip())
                    elif l_item.startswith("我") and "：" in l_item:
                        texts.append(l_item.split("：", 1)[1].strip())
        for k in ("summary", "text"):
            val = ep.get(k)
            if isinstance(val, str) and val.strip():
                for seg in val.splitlines():
                    seg_s = seg.strip()
                    if seg_s.startswith("我") and "：" in seg_s:
                        texts.append(seg_s.split("：", 1)[1].strip())
                    elif seg_s.startswith("companion: "):
                        texts.append(seg_s.split("companion: ", 1)[1].strip())
    return tuple(dict.fromkeys(texts))
_CJK_PARTICLES: frozenset[str] = frozenset("的了着过吗呢吧啊呀哦哈嘛呗呐和与跟在把被给向对从往到得地之")
def _is_unshared_in_companion_dialogue(
    summary_text: str, companion_texts: Sequence[str]
) -> bool:
    summary_text = summary_text.split("（当时反应：", 1)[0]
    if not companion_texts or not summary_text.strip():
        return False
    corpus = "\n".join(companion_texts)
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", summary_text)
    bigrams: set[str] = set()
    trigrams: set[str] = set()
    substantive_runs = 0
    matched_runs = 0
    for run in cjk_runs:
        run_bgs: set[str] = set()
        run_tgs: set[str] = set()
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _GENERIC_CHAT_BIGRAMS and not any(ch in _CJK_PARTICLES for ch in bg):
                bigrams.add(bg)
                run_bgs.add(bg)
        for i in range(len(run) - 2):
            tg = run[i : i + 3]
            if tg not in _GENERIC_CHAT_TRIGRAMS and tg[0] not in _CJK_PARTICLES and tg[-1] not in _CJK_PARTICLES:
                trigrams.add(tg)
                run_tgs.add(tg)
        if run_bgs or run_tgs:
            substantive_runs += 1
            if any(tg in corpus for tg in run_tgs) or any(bg in corpus for bg in run_bgs):
                matched_runs += 1
    if not bigrams and not trigrams:
        return False
    matched_trigrams = sum(1 for tg in trigrams if tg in corpus)
    matched_bigrams = sum(1 for bg in bigrams if bg in corpus)
    if substantive_runs >= 3 and matched_runs < 2 and matched_trigrams < 3:
        return True
    if len(trigrams) >= 3:
        shared = matched_trigrams >= 2 or (matched_trigrams >= 1 and matched_bigrams >= 2)
        return not shared
    if trigrams:
        return matched_trigrams == 0 and matched_bigrams == 0
    return matched_bigrams == 0

_STORY_STOP_CHARS: frozenset[str] = frozenset(
    "的了着过吗呢吧啊呀哦嗯哈唔诶是在有把被给让向往从到和与跟对就都也还又再更最很太真只才却并但而或若如虽因所"
    "这那哪谁啥怎几多每各某本原去来回出进上下里外前后左右中高低大小长短新旧好坏快慢早晚先可要会能得想说看听写"
    "做干弄搞走跑拿放带我你他她它咱们自己"
)
def _extract_concrete_story_anchors(text: str) -> set[str]:
    anchors: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        n = len(run)
        for i in range(n - 1):
            bg = run[i : i + 2]
            if (
                bg not in _GENERIC_CHAT_BIGRAMS
                and not any(ch in _STORY_STOP_CHARS for ch in bg)
            ):
                anchors.add(bg)
            if i + 3 <= n:
                tg = run[i : i + 3]
                if (
                    tg not in _GENERIC_CHAT_TRIGRAMS
                    and tg[:2] not in _GENERIC_CHAT_BIGRAMS
                    and tg[1:] not in _GENERIC_CHAT_BIGRAMS
                    and not any(ch in _STORY_STOP_CHARS for ch in tg)
                ):
                    anchors.add(tg)
    return anchors


def _recent_novelty_ratio(text: str, recent_texts: Sequence[str]) -> float:
    """Fraction of substantive 2-gram anchors in `text` that are absent from `recent_texts`.

    Uses 2-gram substring matching against the joined recent corpus (avoiding cross-word
    3-gram boundary artifacts) so stale repetitions score low (< 0.45) while evolving
    developments on the same topic score high (>= 0.45) and are never falsely demoted.
    """
    if not recent_texts or not text.strip():
        return 1.0
    corpus = "\n".join(recent_texts)
    bigrams = {a for a in _extract_concrete_story_anchors(text) if len(a) == 2}
    if not bigrams:
        return 1.0
    novel = sum(1 for bg in bigrams if bg not in corpus)
    return novel / len(bigrams)


def _extract_unshared_npc_updates(
    materials: Mapping[str, object] | None = None,
    *,
    limit: int = 4,
) -> tuple[UnsharedNpcUpdate, ...]:
    if limit <= 0:
        return ()
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None and active.unshared_npc_updates:
        return tuple(
            item
            for item in active.unshared_npc_updates
            if not item.counterpart_aware
            and not item.keep_private_from_counterpart
            and item.privacy_label in _ASYMMETRY_SHAREABLE_PRIVACY
        )[:limit]
    if isinstance(materials, Mapping):
        inline_ledger = materials.get("chat_disclosure_ledger")
        if isinstance(inline_ledger, ChatDisclosureLedger) and inline_ledger.unshared_npc_updates:
            return tuple(
                item
                for item in inline_ledger.unshared_npc_updates
                if not item.counterpart_aware
                and not item.keep_private_from_counterpart
                and item.privacy_label in _ASYMMETRY_SHAREABLE_PRIVACY
            )[:limit]
    return ()


def _extract_subject_knowledge_annotations(
    materials: Mapping[str, object] | None = None,
    *,
    subject_ref: str | None = None,
) -> tuple[SubjectKnowledgeAnnotation, ...]:
    source: tuple[SubjectKnowledgeAnnotation, ...] = ()
    active = _ACTIVE_CHAT_DISCLOSURE_LEDGER.get()
    if active is not None and active.subject_knowledge_annotations:
        source = active.subject_knowledge_annotations
    elif isinstance(materials, Mapping):
        inline_ledger = materials.get("chat_disclosure_ledger")
        if isinstance(inline_ledger, ChatDisclosureLedger) and inline_ledger.subject_knowledge_annotations:
            source = inline_ledger.subject_knowledge_annotations
    if subject_ref is not None:
        return tuple(item for item in source if item.subject_ref == subject_ref)
    return source


def build_npc_asymmetry_context_view(
    ledger_or_projection: object,
    *,
    content_store: object | None = None,
    protagonist_actor_ref: str = "agent:companion",
    counterpart_actor_ref: str | None = None,
    limit: int = 4,
) -> dict[str, object]:
    """Return a compact, zero-leakage read-only view of unshared NPC updates & secrecy markers."""
    ledger = (
        ledger_or_projection
        if isinstance(ledger_or_projection, ChatDisclosureLedger)
        else compile_chat_disclosure_ledger(
            ledger_or_projection,
            content_store=content_store,
            protagonist_actor_ref=protagonist_actor_ref,
            counterpart_actor_ref=counterpart_actor_ref,
        )
    )
    safe_unshared = [
        item
        for item in ledger.unshared_npc_updates
        if not item.counterpart_aware
        and not item.keep_private_from_counterpart
        and item.privacy_label in _ASYMMETRY_SHAREABLE_PRIVACY
    ][: max(0, int(limit))]
    npc_updates = [
        {
            "npc_ref": item.npc_ref,
            "display_name": item.display_name,
            "source_ref": item.source_ref,
            "summary": item.summary,
            "privacy_label": item.privacy_label,
            "known_by_actors": list(item.known_by_actors),
            "counterpart_aware": False,
            "keep_private_from_counterpart": False,
            "occurred_at": item.occurred_at.isoformat() if item.occurred_at else None,
            "arc_status": item.arc_status,
        }
        for item in safe_unshared
    ]
    social_drama_hooks = [
        _clean_asymmetry_text(
            f"{item.display_name}（未在聊天提过）：{item.summary}",
            max_chars=120,
        )
        for item in safe_unshared
    ]
    # Secrecy markers expose metadata ONLY (never dump private prose into a shareable bucket)
    private_subject_markers = [
        {
            "subject_ref": ann.subject_ref,
            "source_ref": ann.source_ref,
            "source_kind": ann.source_kind,
            "privacy_label": ann.privacy_label,
            "known_by_actors": list(ann.known_by_actors),
            "counterpart_aware": ann.counterpart_aware,
            "keep_private_from_counterpart": ann.keep_private_from_counterpart,
        }
        for ann in ledger.subject_knowledge_annotations
        if ann.keep_private_from_counterpart and ann.privacy_label != "withhold"
    ][:12]
    return {
        "npc_updates": npc_updates,
        "social_drama_hooks": social_drama_hooks,
        "private_subject_markers": private_subject_markers,
    }
