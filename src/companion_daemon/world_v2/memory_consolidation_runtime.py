from __future__ import annotations
import asyncio
from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from typing import Literal
from .character_interior.audit import recorded_character_interior_model_result
from .character_interior.life_memory import _decision_payload, _memory_opportunity
from .character_interior.purpose_context import InteriorPurposeContext
from .character_interior.run_result import CausalOpportunityRuntime
from .delayed_trigger_policies import TECHNICAL_RETRY_BACKOFF_SECONDS
from .errors import ConcurrencyConflict, IdempotencyConflict
from .proposal_audit_schemas import ModelResultRecordedPayload
from .life_content_store import StoredLifeContent
from .memory_consolidation_contract import CONTRACT, PURPOSE, HOST_SOURCE_BINDING, UNDERSTANDING_CONTRACT, MemoryReviewBatch, validate_payload
from .memory_understanding import MemoryUnderstandingReader, support_fingerprint, related_understandings
from .memory_events import MemoryCandidateChangedPayload, MemoryDeliberativeForgetAuthority, memory_candidate_mutation_hash, memory_source_evidence
from .memory_reducers import MEMORY_POLICY_DIGEST, MEMORY_POLICY_REFS, MEMORY_POLICY_VERSION
from .memory_retrieval import MemoryRetrievalCompiler
from .memory_review_lease import MemoryReviewLease
from .private_impression_events import collect_user_channel_limited_impression_ids
from .projection_lookup import lookup_last
from .recent_dialogue import RecentDialogueCompiler
from .schema_core import FrozenModel
from .schemas import MemoryCandidateOrigin, MemoryCandidateProjection, MemoryCandidateProposalProjection, MemoryCandidateProposedMutation, TriggerProcess, memory_candidate_semantic_fingerprint
CONSOLIDATION_CONTEXT_IMPRESSION_LIMIT = 6
CONSOLIDATION_CONTEXT_DIALOGUE_EPISODE_LIMIT = 4
CONSOLIDATION_DIALOGUE_MAX_LINES_PER_EPISODE = 6
CONSOLIDATION_DIALOGUE_MAX_CHARS_PER_EPISODE = 1000
CONSOLIDATION_DIALOGUE_SESSION_GAP = timedelta(minutes=45)
MAX_CONSOLIDATION_SOURCE_REFS = 64
def _bounded_consolidation_source_refs(
    *,
    clock_event_ref: str,
    candidates: Sequence[MemoryCandidateProjection],
    context_candidates: Sequence[MemoryCandidateProjection],
    context_impressions: Sequence[Mapping[str, object]],
    context_dialogues: Sequence[Mapping[str, object]],
    understanding_refs: Sequence[str],
    limit: int = MAX_CONSOLIDATION_SOURCE_REFS,
) -> tuple[str, ...]:
    primary_dialogue_refs: list[str] = []
    secondary_dialogue_refs: list[str] = []
    for item in context_dialogues:
        claims = item.get("authority_claims") or ()
        for idx, claim in enumerate(claims):
            if not isinstance(claim, Mapping):
                continue
            ref = claim.get("authority_event_ref")
            if not isinstance(ref, str) or not ref:
                continue
            if idx == 0:
                primary_dialogue_refs.append(ref)
            else:
                secondary_dialogue_refs.append(ref)
    impression_refs = [
        item["authority_event_ref"]
        for item in context_impressions
        if isinstance(item, Mapping)
        and isinstance(item.get("authority_event_ref"), str)
        and item["authority_event_ref"]
    ]
    ordered = dict.fromkeys(
        ref
        for ref in (
            clock_event_ref,
            *(c.origin.accepted_event_ref for c in candidates),
            *(c.origin.accepted_event_ref for c in context_candidates),
            *impression_refs,
            *primary_dialogue_refs,
            *(u for u in understanding_refs if isinstance(u, str) and u),
            *secondary_dialogue_refs,
        )
        if ref
    )
    return tuple(ordered)[: max(1, limit)]
def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()
class MemoryReviewTechnicalFailure(RuntimeError):
    pass
class MemoryConsolidationRunResult(FrozenModel):
    trigger_id: str
    status: Literal["idle", "owned_elsewhere", "processed", "joined"]
    work_status: Literal["reviewed", "technical_failure"] | None = None
UNDERSTANDING_INSTRUCTION = (
    "复核本批候选记忆（m*/k*）以及一并提供的只读私下印象（p*，来自related_impressions）和近期双人对话片段（d*，来自related_dialogues）时，"
    "把其中真正沉淀下来的第一人称长期体会与心智印象记进 understandings（整批最多3条，不设任何方向的强制配额）。"
    "不要只盯着修订已有旧切面；只要所给材料（m/k/p/d）里真实出现了值得记住的双人共同默契与生活印记——包括共同小梗与随口约定（shared_callback）、共同白日梦与轻畅想（shared_wishlist）、有来历的礼物或常伴旧物与小动物（cherished_object）、对对方仍悬着的好奇（open_curiosity）、自然磨出的相处习惯与默契分寸（relational_habit/relational_norms）——它们与自我状态、关系理解处于完全平等的第一梯队，均可直接新建或更新，facet 可随真实感触自然落位（例如但不限于）："
    "① private_self：自身近况与阶段心气（因家里、经济、学业或亲历小事养成的具体阶段习惯、自我要求或心绪体会，按各自脉络独立记录，不把多件无关近事拼成综合工作汇报）；"
    "② counterpart_portrait：眼中的他（从他的事实与往来里看出的性格脾气、说话与作息习惯、喜好雷区、反复提过的习惯说法与最近在忙的主线）；"
    "③ prospective_concern：心头记挂的近况安排（他提过的近期重要日程、考试、答辩、出门或还没落定的后续事项，记着以便之后自然问一句进展）；"
    "④ open_curiosity：对他还悬着的好奇（对他日常经历、想法或生活角落还没怎么听他展开过、心里有点好奇想找机会闲聊问问的事）；"
    "⑤ relational_habit：两人之间的相处底色与分寸边界（彼此熟到什么程度、聊什么舒服、什么话题或做法会踩雷；注意把「他（聊天对象）」与室友、同学等身边人的相处体会分开单立，不要混在同一个理解里或让身边人挤掉对方的印象；切勿把某一次偶然拌嘴、随口追问或斗嘴桥段概括成固定行为剧本）；"
    "⑥ shared_callback：两人聊出来的共同小梗、专属玩笑、互起的趣称、共聊过的作品食物或随口提过的轻约定（只要真实发生过且之后聊到能顺手接茬，就值得简短记一条）；"
    "⑦ personal_taste：个人审美与观点偏好（从读过的书、刷到的内容或日常经历里沉淀下的个人好恶、口味偏好、槽点与真实态度）；"
    "⑧ shared_wishlist：两人一起聊出来的共同白日梦与轻畅想（以后想一起去哪逛、吃什么或做什么的轻松念头——明确属想象与轻心愿，严禁当成已定日程或硬承诺，也不把梦境、假设或玩笑混成已经发生过的事实）；"
    "⑨ personal_longing：从近期经历里悄悄萌芽、惦记一阵或可能悄悄淡掉的个人小念头与小愿望（属未落定的个人向往，非已定计划，淡掉了可随时release）；"
    "⑩ cherished_object：重要礼物、陪伴身边的旧物或常遇小动物的跨月延续记忆与来历；"
    "⑪ relational_norms：两人自然长出的相处分寸、默认称呼、互损尺度与隐性小仪式（与 relational_habit 自然衔接，不写成僵硬条文）。"
    "单次事件的具体金额、具体日期或编号已保存在底层来源并由evidence_quotes绑定；"
    "当某个方面（如对某位身边人或聊天对象的信任、你们的相处默契、或因具体事件演变出的个人处事习惯）随时间经历了多个阶段的真实转折变化时，"
    "使用 revise 或 merge 修订 standing_understandings 时，若前情仍与当前真实处境相连，可简明串成一两句连续的第一人称来龙去脉（以前怎么看、后来哪件具体事起了变化、现在怎么想），像随手给自己记的备忘，不必写成散文随笔。"
    "但 standing_understandings 只是过去某一刻的易失主观猜想，并非不可推翻的铁证——请以【原始对话与近期真实经历】及【当前客观关系阶段】为事实基准进行再巩固自检："
    "若发现某条旧理解属于多条彼此高度克隆的重复副本、过时已翻篇的旧账、把单次拌嘴写成固定回话规则的行为剧本、与真实相处节奏和关系阶段明显脱节的过度脑补或造词生僻语句错乱，请果断选 release（直接放下作废）或基于原始事实用平实大白话重新改写，切勿把已经失真或过时的旧基线硬背进新总结里。"
    "已有方面若已准确表达且无实质变化就不更新；同一方面的重复记录选merge或release冗余项；retain用于此前没有的新方面；已完全失去影响的琐碎旧事或过时执念选release放下。"
    "summary用自然平实的纯中文日常第一人称大白话，像给自己记备忘一样一两句写清具体事和当下看法即可，不夹杂英文单词，不自造生僻词或四字怪词，不写成散文抒情、心理独白、空泛格言、排比口号或客服分析报告。"
    "不要通过另起名字重复旧观点，只有有意义的差异才分别留下。"
    "可以把新经历与旧记忆连起来、加强或修正已有理解；选择revise更新同一方面，"
    "merge只合并你认为同一方面的重复理解，不要把不同人和不同事情压成一条总心得。"
    "retain建立独立理解，release搁下旧理解。facet由你命名，summary可以很短。"
    "predecessor_tokens只选择要更新的u令牌。用evidence_quotes选实际支撑这次理解的m/k/p/d来源（其中p*来自related_impressions、d*来自related_dialogues，均为只读背景来源，不放进choices），"
    "并摘原文；无需重复source_tokens列表。引文必须逐字出现在对应reading正文中，可从同一来源摘多段。"
    "理解与信心是你的，可犹豫、偏心、保留个人好恶或改变；不代表新增外部经历或强制当前情绪。"
    "不需要重复已有原文，更不能新增来源里没有的人物、行动、对话和结果。"
    "事实摘录的subject_ref和speaker_ref表示主体与说话者，不要把对方的‘我’当成你自己的经历。"
    "不要把与身边人的经历混淆成与聊天对象的事。"
    "若本批全部材料（含m/k/p/d）确实都已准确涵盖且无值得记录的新增或修订理解，understandings=[] 同样合法。"
)
_COUNTERPART_DYADIC_SOURCE_KINDS: frozenset[str] = frozenset(
    {"fact", "observation", "dialogue", "relationship", "expression"}
)
WINDOW_SLIDEOUT_HORIZON_HOURS = 18.0
WINDOW_SLIDEOUT_APPROACH_HOURS = 12.0
def _as_utc_dt(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
def _candidate_source_kinds(candidate) -> frozenset[str]:
    values = getattr(candidate, "values", None)
    if values is None:
        return frozenset()
    source_bindings = (
        values.get("source_bindings", ())
        if isinstance(values, Mapping)
        else getattr(values, "source_bindings", ())
    ) or ()
    kinds: set[str] = set()
    for binding in source_bindings:
        kind = (
            binding.get("source_kind")
            if isinstance(binding, Mapping)
            else getattr(binding, "source_kind", None)
        )
        if isinstance(kind, str) and kind:
            kinds.add(kind)
    return frozenset(kinds)
def _is_counterpart_subject_ref(ref: object) -> bool:
    return isinstance(ref, str) and ref.startswith(("user:", "counterpart"))
def _is_counterpart_dyadic_candidate(candidate) -> bool:
    values = getattr(candidate, "values", None)
    if values is None:
        return False
    if _candidate_source_kinds(candidate) & _COUNTERPART_DYADIC_SOURCE_KINDS:
        return True
    subject_ref = (
        values.get("subject_ref")
        if isinstance(values, Mapping)
        else getattr(values, "subject_ref", None)
    )
    if _is_counterpart_subject_ref(subject_ref):
        return True
    subject_refs = (
        values.get("subject_refs")
        if isinstance(values, Mapping)
        else getattr(values, "subject_refs", None)
    )
    if isinstance(subject_refs, (list, tuple, set, frozenset)):
        if any(_is_counterpart_subject_ref(ref) for ref in subject_refs):
            return True
    return False
def _is_window_slideout_candidate(candidate) -> bool:
    """True for live dialogue, counterpart, or lived-experience candidates (excludes archival prehistory)."""
    if _is_counterpart_dyadic_candidate(candidate):
        return True
    kinds = _candidate_source_kinds(candidate)
    if not kinds:
        return False
    return kinds != frozenset({"prehistory"})
def _candidate_age_hours(candidate, *, now: datetime) -> float | None:
    now_utc = _as_utc_dt(now)
    if now_utc is None:
        return None
    updated_utc = _as_utc_dt(getattr(candidate, "updated_at", None))
    values = getattr(candidate, "values", None)
    reviewed_utc = _as_utc_dt(
        values.get("reviewed_at")
        if isinstance(values, Mapping)
        else getattr(values, "reviewed_at", None)
    ) if values is not None else None
    anchor = updated_utc or reviewed_utc
    if anchor is None:
        return None
    return max(0.0, (now_utc - anchor).total_seconds() / 3600.0)
def _is_window_slideout_at_risk(
    candidate,
    *,
    now: datetime,
    acknowledged: bool,
    approach_hours: float = WINDOW_SLIDEOUT_APPROACH_HOURS,
) -> bool:
    if acknowledged:
        return False
    values = getattr(candidate, "values", None)
    status = (
        values.get("status")
        if isinstance(values, Mapping)
        else getattr(values, "status", None)
    ) if values is not None else None
    if status != "active":
        return False
    if not _is_window_slideout_candidate(candidate):
        return False
    age_hours = _candidate_age_hours(candidate, now=now)
    return age_hours is not None and age_hours >= approach_hours
@dataclass(frozen=True, slots=True)
class WindowSlideoutDigestionAudit:
    evaluated_at: datetime
    horizon_hours: float
    approach_hours: float
    total_active_candidates: int
    live_window_active_candidates: int
    counterpart_dyadic_active: int
    acknowledged_count: int
    unacknowledged_count: int
    counterpart_unacknowledged_count: int
    approaching_slideout_unacknowledged_ids: tuple[str, ...]
    past_horizon_unacknowledged_ids: tuple[str, ...]
    past_horizon_counterpart_unacknowledged_ids: tuple[str, ...]
    digestion_coverage_ratio: float
    counterpart_digestion_coverage_ratio: float
    invariant_satisfied: bool
def audit_window_slideout_digestion_coverage(
    candidates: Sequence[object],
    *,
    acknowledged_fingerprints: AbstractSet[str],
    now: datetime,
    horizon_hours: float = WINDOW_SLIDEOUT_HORIZON_HOURS,
    approach_hours: float = WINDOW_SLIDEOUT_APPROACH_HOURS,
    fingerprint_fn: Callable[[object], str] = support_fingerprint,
) -> WindowSlideoutDigestionAudit:
    """Strictly read-only diagnostic for the N11 Window Slide-Out Seamless Digestion Invariant.

    Reports whether any meaningful dialogue, counterpart, or lived-experience candidate
    has aged past (or is approaching) the live verbatim context window horizon without
    having been acknowledged by a MemoryConsolidation / MemoryUnderstanding review batch.
    """
    if approach_hours < 0 or horizon_hours <= 0 or approach_hours > horizon_hours:
        raise ValueError("slide-out audit requires 0 <= approach_hours <= horizon_hours and horizon_hours > 0")
    total_active = 0
    live_active = 0
    cp_active = 0
    ack_count = 0
    unack_count = 0
    cp_unack_count = 0
    approaching_ids: list[str] = []
    past_ids: list[str] = []
    past_cp_ids: list[str] = []
    for candidate in candidates:
        values = getattr(candidate, "values", None)
        status = (
            values.get("status")
            if isinstance(values, Mapping)
            else getattr(values, "status", None)
        ) if values is not None else None
        if status != "active":
            continue
        total_active += 1
        is_live = _is_window_slideout_candidate(candidate)
        is_cp = _is_counterpart_dyadic_candidate(candidate)
        if is_live:
            live_active += 1
        if is_cp:
            cp_active += 1
        is_ack = fingerprint_fn(candidate) in acknowledged_fingerprints
        if is_ack:
            ack_count += 1
            continue
        unack_count += 1
        if is_cp:
            cp_unack_count += 1
        if not is_live:
            continue
        age_hours = _candidate_age_hours(candidate, now=now)
        if age_hours is None:
            continue
        cid = str(getattr(candidate, "candidate_id", ""))
        if age_hours >= horizon_hours:
            past_ids.append(cid)
            if is_cp:
                past_cp_ids.append(cid)
        elif age_hours >= approach_hours:
            approaching_ids.append(cid)
    approaching_sorted = tuple(sorted(approaching_ids))
    past_sorted = tuple(sorted(past_ids))
    past_cp_sorted = tuple(sorted(past_cp_ids))
    coverage = round(ack_count / total_active, 4) if total_active > 0 else 1.0
    cp_coverage = round((cp_active - cp_unack_count) / cp_active, 4) if cp_active > 0 else 1.0
    return WindowSlideoutDigestionAudit(
        evaluated_at=now,
        horizon_hours=horizon_hours,
        approach_hours=approach_hours,
        total_active_candidates=total_active,
        live_window_active_candidates=live_active,
        counterpart_dyadic_active=cp_active,
        acknowledged_count=ack_count,
        unacknowledged_count=unack_count,
        counterpart_unacknowledged_count=cp_unack_count,
        approaching_slideout_unacknowledged_ids=approaching_sorted,
        past_horizon_unacknowledged_ids=past_sorted,
        past_horizon_counterpart_unacknowledged_ids=past_cp_sorted,
        digestion_coverage_ratio=coverage,
        counterpart_digestion_coverage_ratio=cp_coverage,
        invariant_satisfied=(len(past_cp_sorted) == 0),
    )
def _memory_review_due_sort_key(
    candidate,
    *,
    now,
    due_at_value,
    acknowledged: bool,
    approach_hours: float = WINDOW_SLIDEOUT_APPROACH_HOURS,
):
    is_counterpart = _is_counterpart_dyadic_candidate(candidate)
    at_risk = _is_window_slideout_at_risk(
        candidate,
        now=now,
        acknowledged=acknowledged,
        approach_hours=approach_hours,
    )
    return (
        due_at_value > now,
        not (is_counterpart and at_risk),
        not is_counterpart,
        not at_risk,
        acknowledged,
        due_at_value,
        candidate.candidate_id,
    )
def _round_robin_by_source_kinds(
    candidates,
    *,
    limit: int,
    priority_ids: AbstractSet[str] = frozenset(),
):
    if limit <= 0 or not candidates:
        return []
    selected = []
    if priority_ids:
        urgent = [c for c in candidates if getattr(c, "candidate_id", None) in priority_ids]
        rest = [c for c in candidates if getattr(c, "candidate_id", None) not in priority_ids]
        if urgent:
            selected.extend(urgent[:limit])
            if len(selected) >= limit:
                return selected[:limit]
            candidates = rest
    lanes = {}
    for candidate in candidates:
        key = tuple(sorted({b.source_kind for b in candidate.values.source_bindings}))
        lanes.setdefault(key, []).append(candidate)
    while len(selected) < limit and any(lanes.values()):
        for lane in lanes.values():
            if lane and len(selected) < limit:
                selected.append(lane.pop(0))
    return selected
def review_due(candidate):
    if candidate.values.status != "active":
        return None
    return candidate.values.review_due_at or (candidate.values.reviewed_at + timedelta(days=1))
def balanced_memory_batch(
    ordered,
    *,
    limit=8,
    slideout_urgent_ids: AbstractSet[str] = frozenset(),
):
    if limit <= 0 or not ordered:
        return []
    counterpart_dyadic = [c for c in ordered if _is_counterpart_dyadic_candidate(c)]
    self_world = [c for c in ordered if not _is_counterpart_dyadic_candidate(c)]
    if not counterpart_dyadic:
        return _round_robin_by_source_kinds(
            self_world,
            limit=limit,
            priority_ids=slideout_urgent_ids,
        )
    if not self_world:
        return _round_robin_by_source_kinds(
            counterpart_dyadic,
            limit=limit,
            priority_ids=slideout_urgent_ids,
        )
    if limit == 1:
        return _round_robin_by_source_kinds(
            counterpart_dyadic,
            limit=1,
            priority_ids=slideout_urgent_ids,
        )
    self_floor = min(len(self_world), limit // 2)
    cp_floor = min(len(counterpart_dyadic), limit - self_floor)
    leftover = limit - (cp_floor + self_floor)
    cp_quota = cp_floor
    self_quota = self_floor
    if leftover > 0:
        extra_cp = min(len(counterpart_dyadic) - cp_quota, leftover)
        cp_quota += extra_cp
        leftover -= extra_cp
    if leftover > 0:
        extra_self = min(len(self_world) - self_quota, leftover)
        self_quota += extra_self
    selected_cp = _round_robin_by_source_kinds(
        counterpart_dyadic,
        limit=cp_quota,
        priority_ids=slideout_urgent_ids,
    )
    selected_self = _round_robin_by_source_kinds(
        self_world,
        limit=self_quota,
        priority_ids=slideout_urgent_ids,
    )
    return [*selected_cp, *selected_self]
class MemoryConsolidationRuntime(MemoryReviewLease):
    PROCESS_KIND = "memory_consolidation_review"
    def __init__(self, *, content_store, understanding_embedding=None, **kwargs):
        super().__init__(source="world-v2:memory-consolidation", **kwargs)
        self._content = content_store
        self._understanding_embedding = understanding_embedding
        self._understandings = MemoryUnderstandingReader(
            ledger=self._ledger, content_store=content_store, actor_ref=self._actor_ref)
    def _incremental_due(self, candidate, snapshot):
        if (candidate.values.status == "active"
                and support_fingerprint(candidate) not in snapshot.acknowledged):
            return candidate.updated_at + timedelta(hours=4)
        return None
    def _cooldown_until(self, projection):
        raw = os.environ.get("WORLD_V2_MEMORY_CONSOLIDATION_MIN_INTERVAL_SECONDS", "").strip()
        if not raw:
            return None
        try:
            min_interval = int(raw)
        except ValueError:
            return None
        if min_interval <= 0:
            return None
        candidates_ts = [
            ref.logical_time
            for ref in projection.committed_world_event_refs
            if ref.event_id.startswith((
                "event:memory-consolidation:open:",
                "event:memory-consolidation:effect:",
            ))
            and ref.logical_time is not None
        ]
        for proc in getattr(projection, "trigger_processes", ()):
            if getattr(proc, "process_kind", None) == self.PROCESS_KIND:
                lease = getattr(proc, "claim_lease", None)
                if lease is not None and getattr(lease, "acquired_at", None) is not None:
                    candidates_ts.append(lease.acquired_at)
        last_opened = max(candidates_ts, default=None)
        if last_opened is None:
            return None
        return last_opened + timedelta(seconds=min_interval)
    async def next_due(self, *, future_only=False):
        projection = await self._project()
        pending = [p for p in projection.trigger_processes
                   if p.process_kind == self.PROCESS_KIND and p.state != "terminal"]
        if pending:
            return min(p.claim_lease.expires_at if p.claim_lease else projection.logical_time for p in pending)
        snapshot = await asyncio.to_thread(self._understandings.schedule, projection)
        due = min((at for c in projection.memory_candidates
                   for at in (review_due(c), self._incremental_due(c, snapshot))
                   if at is not None and (not future_only or projection.logical_time is None
                                          or at > projection.logical_time)), default=None)
        if due is None:
            return None
        cooldown_until = self._cooldown_until(projection)
        if cooldown_until is not None and cooldown_until > due:
            return cooldown_until
        return due
    async def _open(self, projection):
        now = projection.logical_time
        cooldown_until = self._cooldown_until(projection)
        if cooldown_until is not None and now is not None and now < cooldown_until:
            return None
        snapshot = await asyncio.to_thread(self._understandings.schedule, projection)
        def due_at(c):
            return min((at for at in (review_due(c), self._incremental_due(c, snapshot)) if at is not None), default=None)
        if not any((d := due_at(c)) is not None and d <= now for c in projection.memory_candidates):
            return None
        coalesce_until = now + timedelta(hours=4)
        due = sorted(
            (c for c in projection.memory_candidates if (d := due_at(c)) is not None and d <= coalesce_until),
            key=lambda c: _memory_review_due_sort_key(
                c,
                now=now,
                due_at_value=due_at(c),
                acknowledged=support_fingerprint(c) in snapshot.acknowledged,
            ),
        )
        clocks = [e for e in projection.committed_world_event_refs if e.event_type == "ClockAdvanced"]
        if not due or not clocks:
            return None
        clock, _ = await self._lookup(clocks[-1].event_id)
        compiler = MemoryRetrievalCompiler(ledger=self._ledger, life_content_store=self._content,
                                           max_excerpt_characters=1200)
        slideout_urgent_ids = frozenset(
            c.candidate_id
            for c in due
            if _is_window_slideout_at_risk(
                c,
                now=now,
                acknowledged=support_fingerprint(c) in snapshot.acknowledged,
            )
        )
        def select_batch(pool):
            batch = balanced_memory_batch(pool, slideout_urgent_ids=slideout_urgent_ids)
            if batch and not any((d := due_at(c)) is not None and d <= now for c in batch):
                due_now_pool = [c for c in pool if (d := due_at(c)) is not None and d <= now]
                if due_now_pool:
                    return balanced_memory_batch(
                        due_now_pool,
                        slideout_urgent_ids=slideout_urgent_ids,
                    )
            return batch
        readable = {}
        unreadable_seen = set()
        while due:
            first_batch = tuple(select_batch(due))
            unread = tuple(c for c in first_batch if c.candidate_id not in readable)
            if not unread:
                break
            view = await asyncio.to_thread(
                compiler.compile, cursor=self._cursor(projection), candidates=unread,
                projection=projection, actor_ref=self._actor_ref, viewer_privacy_ceiling="private",
            )
            readable.update((item.candidate_id, item) for item in view.items)
            unreadable_ids = {c.candidate_id for c in unread} - readable.keys()
            if not unreadable_ids:
                break
            unreadable_seen.update(unreadable_ids)
            due = [c for c in due if c.candidate_id not in unreadable_ids]
        else:
            return None
        due = select_batch([c for c in due if c.candidate_id in readable])
        if not due or not any((d := due_at(c)) is not None and d <= now for c in due):
            return None
        snapshot = await asyncio.to_thread(self._understandings.read, projection)
        related = self._understandings.context_candidates(projection, due, snapshot, exclude_ids=unreadable_seen)
        context_view = await asyncio.to_thread(
            MemoryRetrievalCompiler(ledger=self._ledger, life_content_store=self._content,
                                    max_excerpt_characters=1200).compile,
            cursor=self._cursor(projection), candidates=related, projection=projection,
            actor_ref=self._actor_ref, viewer_privacy_ceiling="private",
        )
        context_readings = {r.candidate_id: r for r in context_view.items}
        related = tuple(c for c in related if c.candidate_id in context_readings)
        context_impressions = await asyncio.to_thread(self._collect_context_impressions, projection)
        context_dialogues = await asyncio.to_thread(self._collect_context_dialogues, projection)
        standing_query_readings = [
            *(readable[c.candidate_id].model_dump(mode="json") for c in due),
            *(item["reading"] for item in context_impressions),
            *(item["reading"] for item in context_dialogues),
        ]
        standing, selection = await asyncio.to_thread(related_understandings,
            snapshot.active, standing_query_readings,
            embedding=self._understanding_embedding)
        job = {"contract": "memory-review-job.2", "world_id": projection.world_id,
               "actor_ref": self._actor_ref, "clock_event_ref": clock.event_id,
               "opening_world_revision": projection.world_revision,
               "candidates": [c.model_dump(mode="json") for c in due],
               "readings": [readable[c.candidate_id].model_dump(mode="json") for c in due],
               "context_candidates": [c.model_dump(mode="json") for c in related],
               "context_readings": [context_readings[c.candidate_id].model_dump(mode="json") for c in related],
               "understanding_refs": [u.version_ref for u in standing],
               "standing_selection": selection,
               "understanding_readings": [u.model_view(pending_count=snapshot.pending_count) for u in standing]}
        if context_impressions:
            job["context_impressions"] = context_impressions
        if context_dialogues:
            job["context_dialogues"] = context_dialogues
        token = digest(job)
        ref = "memory-review-job:" + token
        await asyncio.to_thread(self._content.put_if_absent, StoredLifeContent(
            content_ref=ref, content_kind="capability_manifest_audit",
            content_payload_hash=hashlib.sha256(canonical(job).encode()).hexdigest(), text=canonical(job),
        ))
        process = TriggerProcess(schema_version="world-v2.1", trigger_id="trigger:memory-consolidation:" + token,
                                 trigger_ref=ref, process_kind=self.PROCESS_KIND,
                                 source_evidence_ref=clock.event_id, state="open")
        existing = next((p for p in projection.trigger_processes if p.trigger_id == process.trigger_id), None)
        if existing is not None:
            return existing if existing.state != "terminal" else None
        event = self._event(event_id="event:memory-consolidation:open:" + token,
                            event_type="TriggerProcessOpened", payload={"process": process.model_dump(mode="json")},
                            logical_time=now, created_at=clock.created_at, trace_id=clock.trace_id,
                            causation_id=clock.event_id, correlation_id=clock.correlation_id)
        await self._commit_at_cursor((event,), cursor=self._cursor(projection), commit_id="commit:memory-consolidation:open:" + token)
        return process
    def _collect_context_impressions(
        self,
        projection,
        *,
        limit: int = CONSOLIDATION_CONTEXT_IMPRESSION_LIMIT,
    ) -> list[dict[str, object]]:
        if limit <= 0:
            return []
        impressions = getattr(projection, "private_impressions", ()) or ()
        if not impressions:
            return []
        committed = getattr(projection, "committed_world_event_refs", ()) or ()
        if not committed:
            return []
        limited_ids = (
            collect_user_channel_limited_impression_ids(ledger=self._ledger, projection=projection)
            if callable(getattr(self._ledger, "lookup_event_commit", None))
            else frozenset()
        )
        eligible = []
        for imp in impressions:
            if getattr(imp, "status", None) != "active":
                continue
            imp_id = getattr(imp, "impression_id", None)
            if not isinstance(imp_id, str) or not imp_id or imp_id in limited_ids:
                continue
            origin = getattr(imp, "origin", None)
            event_id = getattr(origin, "accepted_event_ref", None) if origin is not None else None
            if not isinstance(event_id, str) or not event_id:
                continue
            summary = str(getattr(imp, "reflection_summary", None) or "").strip()
            if not summary:
                continue
            ev_ref = lookup_last(committed, "event_id", event_id)
            if ev_ref is None:
                continue
            payload_hash = getattr(ev_ref, "payload_hash", None)
            world_rev = getattr(ev_ref, "world_revision", None)
            if not isinstance(payload_hash, str) or not payload_hash or not isinstance(world_rev, int) or world_rev < 1:
                continue
            eligible.append((imp, ev_ref, summary))
        if not eligible:
            return []
        counterpart = sorted(
            (row for row in eligible if _is_counterpart_subject_ref(getattr(row[0], "subject_ref", None))),
            key=lambda row: (row[0].last_supported, row[0].impression_id),
            reverse=True,
        )
        other = sorted(
            (row for row in eligible if not _is_counterpart_subject_ref(getattr(row[0], "subject_ref", None))),
            key=lambda row: (row[0].last_supported, row[0].impression_id),
            reverse=True,
        )
        cp_cap = max(1, (limit * 2) // 3)
        chosen = list(counterpart[:cp_cap])
        rem_slots = limit - len(chosen)
        if rem_slots > 0:
            chosen.extend(other[:rem_slots])
        rem_slots = limit - len(chosen)
        if rem_slots > 0 and len(counterpart) > cp_cap:
            chosen.extend(counterpart[cp_cap:cp_cap + rem_slots])
        chosen.sort(key=lambda row: (row[0].last_supported, row[0].impression_id), reverse=True)
        result: list[dict[str, object]] = []
        for imp, ev_ref, summary in chosen[:limit]:
            clipped = summary[:1200]
            result.append(
                {
                    "impression_id": imp.impression_id,
                    "subject_ref": imp.subject_ref,
                    "authority_event_ref": ev_ref.event_id,
                    "authority_world_revision": ev_ref.world_revision,
                    "authority_payload_hash": ev_ref.payload_hash,
                    "last_supported": imp.last_supported.isoformat(),
                    "reading": {
                        "source_kind": "private_impression",
                        "impression_id": imp.impression_id,
                        "subject_ref": imp.subject_ref,
                        "last_supported": imp.last_supported.isoformat(),
                        "source_excerpts": [
                            {
                                "source_kind": "private_impression",
                                "source_id": imp.impression_id,
                                "authority_event_ref": ev_ref.event_id,
                                "subject_ref": imp.subject_ref,
                                "text": clipped,
                                "truncated": len(summary) > len(clipped),
                            }
                        ],
                    },
                }
            )
        return result
    def _collect_context_dialogues(
        self,
        projection,
        *,
        max_episodes: int = CONSOLIDATION_CONTEXT_DIALOGUE_EPISODE_LIMIT,
        max_lines: int = CONSOLIDATION_DIALOGUE_MAX_LINES_PER_EPISODE,
        max_chars: int = CONSOLIDATION_DIALOGUE_MAX_CHARS_PER_EPISODE,
    ) -> list[dict[str, object]]:
        if max_episodes <= 0 or max_lines < 2 or max_chars <= 0:
            return []
        observations = getattr(projection, "message_observations", ()) or ()
        if not observations or not callable(getattr(self._ledger, "lookup_event_commit", None)):
            return []
        required_attrs = (
            "committed_world_event_refs",
            "expression_plans",
            "expression_plan_manifests",
            "minimal_reply_manifests",
            "actions",
            "stored_message_payloads",
            "expression_payload_descriptors",
            "execution_receipts",
            "proposal_audits",
        )
        if not all(hasattr(projection, attr) for attr in required_attrs):
            return []
        counterpart_actors = {
            obs.actor
            for obs in observations
            if isinstance(getattr(obs, "actor", None), str)
            and obs.actor
            and obs.actor != self._actor_ref
        }
        if not counterpart_actors:
            return []
        compiled = RecentDialogueCompiler(
            ledger=self._ledger,
            expression_payload_store=None,
            max_user_items=24,
            max_companion_items=24,
        ).compile(
            projection=projection,
            actor_ref=self._actor_ref,
            subject_refs=frozenset({self._actor_ref, *counterpart_actors}),
        )
        turns = sorted(
            (item for item in compiled if item.privacy_class != "withhold"),
            key=lambda item: (item.occurred_at, item.sequence, item.dialogue_id),
        )
        if len(turns) < 2:
            return []
        sessions: list[list[object]] = []
        current: list[object] = []
        for turn in turns:
            if current and (turn.occurred_at - current[-1].occurred_at) >= CONSOLIDATION_DIALOGUE_SESSION_GAP:
                sessions.append(current)
                current = [turn]
            else:
                current.append(turn)
        if current:
            sessions.append(current)
        chunks: list[list[object]] = []
        for session in sessions:
            if len(session) < 2 or not any(item.speaker == "counterpart" for item in session):
                continue
            if len(session) <= max_lines:
                chunks.append(session)
                continue
            num_chunks = (len(session) + max_lines - 1) // max_lines
            base, rem = divmod(len(session), num_chunks)
            offset = 0
            for idx in range(num_chunks):
                size = base + (1 if idx < rem else 0)
                sub = session[offset:offset + size]
                offset += size
                if len(sub) >= 2 and any(item.speaker == "counterpart" for item in sub):
                    chunks.append(sub)
        if not chunks:
            return []
        committed = projection.committed_world_event_refs
        episodes: list[dict[str, object]] = []
        for chunk in reversed(chunks[-max_episodes:]):
            verified_turns = []
            authority_claims: list[dict[str, object]] = []
            seen_claim_refs: set[str] = set()
            for turn in chunk:
                picked = None
                for claim in turn.source_claims:
                    ev_ref = lookup_last(committed, "event_id", claim.authority_event_ref)
                    if ev_ref is not None and ev_ref.payload_hash == claim.authority_payload_hash:
                        picked = ev_ref
                        break
                if picked is None:
                    continue
                verified_turns.append(turn)
                if picked.event_id not in seen_claim_refs:
                    seen_claim_refs.add(picked.event_id)
                    authority_claims.append(
                        {
                            "authority_event_ref": picked.event_id,
                            "authority_world_revision": picked.world_revision,
                            "authority_payload_hash": picked.payload_hash,
                        }
                    )
            if (
                len(verified_turns) < 2
                or not authority_claims
                or not any(item.speaker == "counterpart" for item in verified_turns)
            ):
                continue
            lines = [
                ("我：" if item.speaker == "companion" else "他：")
                + " ".join(item.text.split())[:220]
                for item in verified_turns
            ]
            full_text = "\n".join(lines).strip()
            if not full_text:
                continue
            clipped = full_text[:max_chars]
            episode_id = "dialogue-episode:" + digest([item.dialogue_id for item in verified_turns])[:16]
            ep_subjects = tuple(
                sorted(
                    {
                        self._actor_ref,
                        *(
                            item.speaker_ref
                            for item in verified_turns
                            if isinstance(item.speaker_ref, str) and item.speaker_ref
                        ),
                    }
                )
            )
            primary_subject = next(
                (ref for ref in ep_subjects if ref != self._actor_ref),
                self._actor_ref,
            )
            episodes.append(
                {
                    "episode_id": episode_id,
                    "subject_refs": list(ep_subjects),
                    "occurred_from": verified_turns[0].occurred_at.isoformat(),
                    "occurred_to": verified_turns[-1].occurred_at.isoformat(),
                    "authority_claims": authority_claims,
                    "reading": {
                        "source_kind": "dialogue_episode",
                        "episode_id": episode_id,
                        "subject_refs": list(ep_subjects),
                        "occurred_from": verified_turns[0].occurred_at.isoformat(),
                        "occurred_to": verified_turns[-1].occurred_at.isoformat(),
                        "source_excerpts": [
                            {
                                "source_kind": "dialogue_episode",
                                "source_id": episode_id,
                                "authority_event_ref": authority_claims[0]["authority_event_ref"],
                                "subject_ref": primary_subject,
                                "text": clipped,
                                "truncated": len(full_text) > len(clipped),
                            }
                        ],
                    },
                }
            )
        return episodes
    async def drain_one(self):
        projection = await self._project()
        process = next((p for p in projection.trigger_processes if p.process_kind == self.PROCESS_KIND and p.state != "terminal"), None)
        if process is None:
            try:
                process = await self._open(projection)
            except (ConcurrencyConflict, IdempotencyConflict):
                return MemoryConsolidationRunResult(trigger_id="", status="joined")
            if process is None:
                return MemoryConsolidationRunResult(trigger_id="", status="idle")
            projection = await self._project()
        stored = await asyncio.to_thread(self._content.read_exact, content_ref=process.trigger_ref)
        if stored is None:
            raise MemoryReviewTechnicalFailure("memory_review_job_unavailable")
        job = json.loads(stored.text)
        if (digest(job) != process.trigger_ref.removeprefix("memory-review-job:")
                or job["world_id"] != projection.world_id or job["actor_ref"] != self._actor_ref
                or job["clock_event_ref"] != process.source_evidence_ref):
            raise MemoryReviewTechnicalFailure("memory_review_job_binding_invalid")
        source_event, _ = await self._lookup(job["clock_event_ref"])
        decision_ref = "memory-review-decision:" + digest(process.trigger_id)
        saved = await asyncio.to_thread(self._content.read_exact, content_ref=decision_ref)
        if saved is None and process.claim_lease and projection.logical_time < process.claim_lease.expires_at:
            return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="owned_elsewhere")
        self._lease_seconds = TECHNICAL_RETRY_BACKOFF_SECONDS[min(len(process.attempt_ids), len(TECHNICAL_RETRY_BACKOFF_SECONDS) - 1)]
        active = await self._claim_or_reclaim(process=process, source_event=source_event, projection=projection)
        if active is None:
            return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="owned_elsewhere")
        candidates = tuple(MemoryCandidateProjection.model_validate_json(canonical(c)) for c in job["candidates"])
        projection = await self._project()
        if saved is not None:
            decision = json.loads(saved.text)
            if decision.get("job_hash") != digest(job):
                raise MemoryReviewTechnicalFailure("memory_review_decision_binding_invalid")
            return await asyncio.to_thread(self._settle_decision, active, source_event, candidates, decision)
        current = {c.candidate_id: c for c in projection.memory_candidates}
        context_candidates = tuple(MemoryCandidateProjection.model_validate_json(canonical(c))
                                   for c in job.get("context_candidates", []))
        context_impressions = tuple(job.get("context_impressions", ()))
        context_dialogues = tuple(job.get("context_dialogues", ()))
        standing_view = await asyncio.to_thread(self._understandings.read, projection)
        active_refs = {v.version_ref for v in standing_view.active}
        current_impressions = {
            imp.impression_id: imp for imp in getattr(projection, "private_impressions", ())
        }
        limited_impressions = (
            await asyncio.to_thread(
                collect_user_channel_limited_impression_ids,
                ledger=self._ledger,
                projection=projection,
            )
            if context_impressions and callable(getattr(self._ledger, "lookup_event_commit", None))
            else frozenset()
        )
        stale_impressions = any(
            (cur := current_impressions.get(item.get("impression_id"))) is None
            or cur.status != "active"
            or cur.origin is None
            or cur.origin.accepted_event_ref != item.get("authority_event_ref")
            or cur.impression_id in limited_impressions
            for item in context_impressions
        )
        stale_dialogues = any(
            (
                ev := lookup_last(
                    projection.committed_world_event_refs,
                    "event_id",
                    claim.get("authority_event_ref"),
                )
            ) is None
            or ev.payload_hash != claim.get("authority_payload_hash")
            for item in context_dialogues
            for claim in item.get("authority_claims", ())
        )
        if (any(current.get(c.candidate_id) != c for c in (*candidates, *context_candidates))
                or not set(job.get("understanding_refs", [])).issubset(active_refs)
                or stale_impressions
                or stale_dialogues):
            await self._complete(process=active, source_event=source_event, outcome_ref="memory-consolidation:stale")
            return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="joined")
        try:
            sources = _bounded_consolidation_source_refs(
                clock_event_ref=source_event.event_id,
                candidates=candidates,
                context_candidates=context_candidates,
                context_impressions=context_impressions,
                context_dialogues=context_dialogues,
                understanding_refs=job.get("understanding_refs", ()),
            )
            context = InteriorPurposeContext(
                inner_turn_ref="memory-consolidation:" + digest(process.trigger_id),
                trigger_ref=process.trigger_ref,
                cursor=self._cursor(projection),
                logical_time=projection.logical_time,
                source_refs=sources,
            )
            capability = {
                "source_binding": HOST_SOURCE_BINDING,
                "offered_tokens": [f"m{i}" for i in range(len(candidates))],
                "memories": [{"token": f"m{i}", "candidate": c.model_dump(mode="json"), "reading": job["readings"][i]}
                             for i, c in enumerate(candidates)],
                "instruction": "这只是到期复核机会，时间久不代表应该忘记。结合原始来源及当下生活，逐条决定继续保留或退出日常提取。保留时选择24至720小时后的下次复核。忘记不会删除原事实和经历。旧意图、未完成标签不自动是当前义务。不要改写任何来源或捏造新的经历。",
            }
            if job["contract"] == "memory-review-job.2":
                attention_token_map = {
                    **{f"m{i}": c.origin.accepted_event_ref for i, c in enumerate(candidates)},
                    **{f"k{i}": c.origin.accepted_event_ref for i, c in enumerate(context_candidates)},
                    **{f"p{i}": item["authority_event_ref"] for i, item in enumerate(context_impressions)},
                    **{
                        f"d{i}": item["authority_claims"][0]["authority_event_ref"]
                        for i, item in enumerate(context_dialogues)
                        if item.get("authority_claims")
                    },
                    **{f"u{i}": ref for i, ref in enumerate(job["understanding_refs"])},
                }
                capability.update(
                    understanding_contract=UNDERSTANDING_CONTRACT,
                    understanding_tokens=[f"u{i}" for i in range(len(job["understanding_refs"]))],
                    understanding_source_tokens=[
                        *(f"m{i}" for i in range(len(candidates))),
                        *(f"k{i}" for i in range(len(context_candidates))),
                        *(f"p{i}" for i in range(len(context_impressions))),
                        *(f"d{i}" for i in range(len(context_dialogues))),
                    ],
                    attention_token_map=attention_token_map,
                    attention_instruction="attended_source_refs也可使用本轮已给出的m/k/p/d/u令牌；宿主只还原这些精确身份，不替你选择关注什么。",
                    standing_understandings=[{"token": f"u{i}", **value}
                                            for i, value in enumerate(job["understanding_readings"])],
                    related_memories=[{"token": f"k{i}", "reading": r}
                                      for i, r in enumerate(job["context_readings"])],
                    understanding_instruction=UNDERSTANDING_INSTRUCTION,
                )
                if context_impressions:
                    capability["related_impressions"] = [
                        {"token": f"p{i}", "reading": item["reading"]}
                        for i, item in enumerate(context_impressions)
                    ]
                if context_dialogues:
                    capability["related_dialogues"] = [
                        {"token": f"d{i}", "reading": item["reading"]}
                        for i, item in enumerate(context_dialogues)
                    ]
            opportunity = _memory_opportunity(
                world_id=projection.world_id,
                actor_ref=self._actor_ref,
                purpose=PURPOSE,
                context=context,
                capability_payload=capability,
            )
            result = await self._character_interior.consider(opportunity)
            payload = _decision_payload(result=result, opportunity=opportunity, purpose=PURPOSE,
                                        technical_failure=MemoryReviewTechnicalFailure)
            validate_payload({"contract": CONTRACT, **payload}, frozenset(capability["offered_tokens"]),
                             source_tokens=set(capability.get("understanding_source_tokens", [])),
                             predecessor_tokens=set(capability.get("understanding_tokens", [])),
                             readings={
                                 **{f"m{i}": r for i, r in enumerate(job["readings"])},
                                 **{f"k{i}": r for i, r in enumerate(job.get("context_readings", []))},
                                 **{f"p{i}": item["reading"] for i, item in enumerate(context_impressions)},
                                 **{f"d{i}": item["reading"] for i, item in enumerate(context_dialogues)},
                             })
            batch = MemoryReviewBatch.model_validate_json(canonical({"contract": CONTRACT, **payload}))
            if job["contract"] == "memory-review-job.2" and batch.understandings is None:
                raise ValueError("explicit understanding updates or [] required")
        except (MemoryReviewTechnicalFailure, ValueError) as exc:
            logging.getLogger(__name__).warning(
                "memory consolidation failed trigger=%s cause=%s detail=%s",
                process.trigger_id, type(exc).__name__, str(exc)[:512],
            )
            return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="processed", work_status="technical_failure")
        fresh = await self._project()
        if fresh.world_revision != projection.world_revision or fresh.logical_time != projection.logical_time:
            await self._complete(process=active, source_event=source_event, outcome_ref="memory-consolidation:stale")
            return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="joined")
        audit = recorded_character_interior_model_result(result, purpose=PURPOSE,
            subject_ref=result.opportunity_ref, trigger_ref=opportunity.trigger_ref,
            capability_ref=opportunity.capability_manifest.capability_ref, route_tier="flash",
            route_reason_code="memory.periodic_character_review", router_version="memory-periodic-review.1",
            proposal_hash="sha256:" + digest(batch.model_dump(mode="json")),
            causal_opportunity=CausalOpportunityRuntime(world_id=projection.world_id, actor_ref=self._actor_ref,
                purpose=PURPOSE).identity_for_refs(opportunity.source_refs, epoch=opportunity.trigger_ref))
        decision = {"job_hash": digest(job), "world_revision": fresh.world_revision,
                    "batch": batch.model_dump(mode="json"), "audit": audit.model_dump(mode="json")}
        await asyncio.to_thread(self._content.put_if_absent, StoredLifeContent(
            content_ref=decision_ref, content_kind="capability_manifest_audit",
            content_payload_hash=hashlib.sha256(canonical(decision).encode()).hexdigest(), text=canonical(decision)))
        return await asyncio.to_thread(self._settle_decision, active, source_event, candidates, decision)
    def _settle_decision(self, process, source_event, candidates, decision):
        batch = MemoryReviewBatch.model_validate_json(canonical(decision["batch"]))
        audit = ModelResultRecordedPayload.model_validate_json(canonical(decision["audit"]))
        if audit.proposal_hash != "sha256:" + digest(batch.model_dump(mode="json")):
            raise MemoryReviewTechnicalFailure("memory_review_saved_author_binding_invalid")
        keys = {c.candidate_id: digest([process.trigger_id, c.candidate_id]) for c in candidates}
        allowed = {name for key in keys.values() for name in (
            "event:memory-consolidation:effect:" + key,
            "event:acceptance:transition:memory-consolidation:" + key)}
        with self._ledger.serialized_commit_sequence():
            projection = self._ledger.project()
            if any(p.trigger_id == process.trigger_id and p.state == "terminal" for p in projection.trigger_processes):
                return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="joined")
            if process.claim_lease.expires_at < projection.logical_time:
                return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="joined")
            stale = any(e.world_revision > decision["world_revision"] and e.event_id not in allowed
                        for e in projection.committed_world_event_refs)
            if not stale:
                for choice in batch.choices:
                    original = candidates[int(choice.candidate_token[1:])]
                    projection = self._ledger.project()
                    current = next((c for c in projection.memory_candidates if c.candidate_id == original.candidate_id), None)
                    effect_id = "event:memory-consolidation:effect:" + keys[original.candidate_id]
                    if current is not None and current.origin.accepted_event_ref == effect_id:
                        continue
                    if current != original:
                        stale = True
                        break
                    mutation = self._mutation(original, choice, process, projection, audit)
                    proposal = self._proposal(mutation)
                    self._persist_choice(projection, proposal, mutation, source_event)
            projection = self._ledger.project()
            completion = self._completion_event(process=process, source_event=source_event, at=projection.logical_time,
                outcome_ref="memory-consolidation:" + ("stale:" if stale else "reviewed:") + digest(decision["batch"]),
                causation_id=source_event.event_id, model_result_audit=audit)
            self._ledger.commit_at_cursor((completion,), expected_cursor=self._cursor(projection),
                                          commit_id="commit:memory-consolidation:complete:" + digest(process.trigger_id))
        return MemoryConsolidationRunResult(trigger_id=process.trigger_id, status="processed",
                                               work_status=None if stale else "reviewed")
    @staticmethod
    def _proposal(mutation):
        return MemoryCandidateProposalProjection(proposal_id=mutation.proposal_id,
            proposal_encoding="typed-authority-v1", authority_contract_ref="proposal-contract:memory-candidate.1",
            transition_kind=mutation.operation, change_id=mutation.change_id, transition_id=mutation.transition_id,
            evaluated_world_revision=mutation.evaluated_world_revision, expected_entity_revision=mutation.expected_entity_revision,
            proposed_change_hash=mutation.accepted_change_hash, evidence_refs=mutation.evidence_refs, policy_refs=MEMORY_POLICY_REFS,
            proposed_mutation=MemoryCandidateProposedMutation(event_type="MemoryCandidateForgotten" if mutation.operation == "forget" else "MemoryCandidateReviewed",
                payload_json=canonical(mutation.model_dump(mode="json"))))
    def _persist_choice(self, projection, proposal, mutation, source):
        def event(event_id, kind, payload, cause):
            return self._event(event_id=event_id, event_type=kind, payload=payload, logical_time=projection.logical_time,
                created_at=source.created_at, trace_id=source.trace_id, causation_id=cause, correlation_id=source.correlation_id)
        proposal_id = "event:proposal:" + mutation.transition_id
        previous = next((p for p in projection.memory_candidate_proposals if p.proposal_id == proposal.proposal_id), None)
        if previous is None:
            self._ledger.commit_at_cursor((event(proposal_id, "ProposalRecorded", proposal.model_dump(mode="json"), source.event_id),),
                expected_cursor=self._cursor(projection), commit_id="commit:" + proposal_id)
        elif previous != proposal:
            raise MemoryReviewTechnicalFailure("memory_review_recovery_proposal_mismatch")
        projection = self._ledger.project()
        acceptance = event("event:acceptance:" + mutation.transition_id, "AcceptanceRecorded", {
            "acceptance_id": mutation.acceptance_id, "status": "accepted", "proposal_id": mutation.proposal_id,
            "evaluated_world_revision": mutation.evaluated_world_revision, "accepted_change_id": mutation.change_id,
            "accepted_change_hash": mutation.accepted_change_hash}, proposal_id)
        effect = event(mutation.candidate_after.origin.accepted_event_ref, proposal.proposed_mutation.event_type,
                       mutation.model_dump(mode="json"), acceptance.event_id)
        self._ledger.commit_at_cursor((acceptance, effect), expected_cursor=self._cursor(projection), commit_id="commit:" + effect.event_id)
    @staticmethod
    def _mutation(candidate, choice, process, projection, audit):
        key = digest([process.trigger_id, candidate.candidate_id])
        at = projection.logical_time
        forgotten = choice.disposition == "forget"
        values = candidate.values.model_copy(update=(
            {"status": "forgotten", "retrieval_strength_bp": 0, "reviewed_at": at, "forgotten_at": at}
            if forgotten else {"reviewed_at": at, "review_due_at": at + timedelta(hours=choice.next_review_hours)}))
        origin = MemoryCandidateOrigin(change_id="change:memory-consolidation:" + key,
            transition_id="transition:memory-consolidation:" + key, policy_refs=MEMORY_POLICY_REFS,
            accepted_event_ref="event:memory-consolidation:effect:" + key)
        after = candidate.model_copy(update={"values": values, "entity_revision": candidate.entity_revision + 1,
            "origin": origin, "updated_at": at,
            "semantic_fingerprint": memory_candidate_semantic_fingerprint(values=values, policy_refs=MEMORY_POLICY_REFS)})
        raw = {"change_id": origin.change_id, "transition_id": origin.transition_id,
            "expected_entity_revision": candidate.entity_revision, "evidence_refs": tuple(memory_source_evidence(b) for b in values.source_bindings),
            "policy_refs": MEMORY_POLICY_REFS, "acceptance_id": "acceptance:memory-consolidation:" + key,
            "proposal_id": "proposal:memory-consolidation:" + key, "evaluated_world_revision": projection.world_revision,
            "accepted_change_hash": "0" * 64, "operation": "forget" if forgotten else "review",
            "candidate_before": candidate, "candidate_after": after, "character_interior_model_result": audit}
        if forgotten:
            raw.update(forget_authority=MemoryDeliberativeForgetAuthority(), strength_before_bp=candidate.values.retrieval_strength_bp,
                strength_after_bp=0, reinforcement_count_before=candidate.values.reinforcement_count,
                reinforcement_count_after=values.reinforcement_count, policy_version=MEMORY_POLICY_VERSION, policy_digest=MEMORY_POLICY_DIGEST)
        for key in ("revise_kind", "reinforcement_reason", "rejection_reason", "forget_authority", "strength_before_bp",
                    "strength_after_bp", "reinforcement_count_before", "reinforcement_count_after", "policy_version", "policy_digest"):
            raw.setdefault(key, None)
        raw["accepted_change_hash"] = memory_candidate_mutation_hash(raw)
        return MemoryCandidateChangedPayload.model_validate(raw)
