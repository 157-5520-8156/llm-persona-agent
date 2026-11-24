from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import date, datetime, timedelta
import hashlib
import json
import logging
import re
from zoneinfo import ZoneInfo

from ..json_wire_repair import loads_one_json_object

logger = logging.getLogger(__name__)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_PROSPECTIVE_WINDOW_MAX_DAYS = 3
_LEADING_TAG_RE = re.compile(r"^(?:\[[^\]]+\]\s*|【[^】]+】\s*)+")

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
    flattening_alpha: float = 0.80,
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
        if len(valid) >= 8:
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


def _mapping_items(container: object) -> list[Mapping[str, object]]:
    if isinstance(container, Mapping) and isinstance(container.get("items"), list):
        return [item for item in container["items"] if isinstance(item, Mapping)]
    if isinstance(container, list):
        return [item for item in container if isinstance(item, Mapping)]
    return []


def _entry_field(item: Mapping[str, object], *keys: str) -> object:
    val = item.get("value")
    val_map = val if isinstance(val, Mapping) else None
    for key in keys:
        if key in item and item[key] is not None:
            return item[key]
        if val_map is not None and key in val_map and val_map[key] is not None:
            return val_map[key]
    return None


def _is_withheld(item: Mapping[str, object]) -> bool:
    val = item.get("value")
    val_map = val if isinstance(val, Mapping) else None
    for src in (item, val_map):
        if src is None:
            continue
        if src.get("privacy_class") == "withhold" or src.get("privacy_ceiling") == "withhold":
            return True
    return False


def _clean_snippet(raw: object, max_chars: int = 110) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = (
        re.sub(r"\s+", " ", raw.replace("\n", " "))
        .replace("「", "“")
        .replace("」", "”")
        .strip()
        .rstrip("。；; ")
    )
    cleaned = cleaned.replace("。", "，").replace("；", "，").replace(";", "，")
    if len(cleaned) > max_chars:
        return cleaned[: max(1, max_chars - 1)].rstrip("，、 ") + "…"
    return cleaned


def _dedup_key(text: str) -> str:
    body = _LEADING_TAG_RE.sub("", text).removeprefix("他：").strip()
    return re.sub(r"\s+", "", body)[:22]


def _parse_local_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None and raw.utcoffset() is not None else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _parse_local_date(raw: object) -> date | None:
    dt = _parse_local_datetime(raw)
    if dt is not None:
        return dt.astimezone(_SHANGHAI_TZ).date()
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and len(raw.strip()) == 10:
        try:
            return date.fromisoformat(raw.strip())
        except ValueError:
            return None
    return None


def _is_counterpart_subject(
    item: Mapping[str, object],
    *,
    actor_ref: str | None = None,
) -> bool:
    def _is_excluded(ref: str) -> bool:
        if not ref:
            return True
        if actor_ref and ref == actor_ref:
            return True
        if ref.startswith(("agent:", "npc:")) or ref == "actor:companion":
            return True
        return False

    subj = _entry_field(item, "subject_ref")
    if isinstance(subj, str) and subj.strip():
        return not _is_excluded(subj.strip())
    subj_refs = _entry_field(item, "subject_refs")
    if isinstance(subj_refs, list) and subj_refs:
        return any(isinstance(r, str) and not _is_excluded(r.strip()) for r in subj_refs)
    return False


def _resolve_prospective_date_window(
    text: str,
    spoken_date: date | None,
    now_date: date | None,
) -> tuple[int, str, date] | None:
    """Resolve prospective date expressions within a [0..3] day follow-up/upcoming window."""
    if not text or spoken_date is None or now_date is None or spoken_date > now_date:
        return None
    from ..plugins.memory_atlas.spontaneous_recall import _resolve_prospective_date_anchor

    # Prevent "大后天" (+3d) from also matching its substring "后天" (+2d).
    norm_text = text.replace("大后天", "3天后") if "大后天" in text else text
    days_ago = (now_date - spoken_date).days
    due_rank, due_tag = _resolve_prospective_date_anchor(norm_text, spoken_date, now_date)
    if due_rank is not None:
        if days_ago == 0:
            due_tag = due_tag.replace("他0天前曾提过", "他今天曾提过")
        return (due_rank, due_tag, now_date)

    when_spoken = "今天" if days_ago == 0 else f"{days_ago}天前"
    for offset, priority in ((-2, 3), (2, 4), (-3, 5), (3, 6)):
        probe_date = now_date + timedelta(days=offset)
        if spoken_date >= probe_date:
            continue
        p_rank, _ = _resolve_prospective_date_anchor(norm_text, spoken_date, probe_date)
        if p_rank == 0:
            if offset < 0:
                tag = f"[{abs(offset)}天前刚过｜他{when_spoken}曾提过]"
            else:
                tag = f"[{offset}天后将至｜他{when_spoken}曾提过]"
            return (priority, tag, probe_date)
    return None


def _round_robin_collect(
    buckets: list[list[str]],
    *,
    limit: int,
) -> list[str]:
    out: list[str] = []
    seen_keys: set[str] = set()
    cursors = [0] * len(buckets)
    while len(out) < limit:
        progressed = False
        for idx, bucket in enumerate(buckets):
            while cursors[idx] < len(bucket):
                cand = bucket[cursors[idx]]
                cursors[idx] += 1
                key = _dedup_key(cand)
                if key and key in seen_keys:
                    continue
                if key:
                    seen_keys.add(key)
                out.append(cand)
                progressed = True
                break
            if len(out) >= limit:
                break
        if not progressed:
            break
    return out


def _extract_counterpart_recent_facts(
    *,
    full_materials: Mapping[str, object],
    core_life_atlas: Mapping[str, object],
    actor_ref: str | None,
    limit: int = 4,
) -> list[str]:
    facts_out: list[str] = []
    seen_keys: set[str] = set()
    atlas_claims = core_life_atlas.get("counterpart_recent_claims_and_facts")
    if isinstance(atlas_claims, list):
        for raw in atlas_claims:
            if not isinstance(raw, str):
                continue
            cleaned = _clean_snippet(raw, 120)
            if not cleaned:
                continue
            key = _dedup_key(cleaned)
            if key and key in seen_keys:
                continue
            if key:
                seen_keys.add(key)
            facts_out.append(cleaned)
            if len(facts_out) >= limit:
                return facts_out

    for item in _mapping_items(full_materials.get("relevant_facts")):
        if _is_withheld(item):
            continue
        status = _entry_field(item, "status")
        if status not in {None, "active"}:
            continue
        if not _is_counterpart_subject(item, actor_ref=actor_ref):
            continue
        raw_text = _entry_field(item, "source_excerpt", "text", "summary")
        cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", str(raw_text or "")), 110)
        if not cleaned:
            continue
        key = _dedup_key(cleaned)
        if key and key in seen_keys:
            continue
        age = _entry_field(item, "occurred_age")
        formatted = f"[{str(age).strip()}] {cleaned}" if isinstance(age, str) and age.strip() else cleaned
        if key:
            seen_keys.add(key)
        facts_out.append(formatted[:120])
        if len(facts_out) >= limit:
            break
    return facts_out


def _extract_prospective_cues(
    *,
    full_materials: Mapping[str, object],
    rd_rows: list[object],
    now_local_date: date | None,
    actor_ref: str | None,
    limit: int = 3,
) -> list[str]:
    from ..plugins.memory_atlas.spontaneous_recall import _extract_prospective_anchor_clause

    ranked: list[tuple[int, int, str]] = []
    seq = 0

    for mu in _mapping_items(full_materials.get("memory_understandings")):
        if _is_withheld(mu):
            continue
        status = _entry_field(mu, "status")
        if status not in {None, "active"}:
            continue
        facet = str(_entry_field(mu, "facet") or "").strip()
        if not (facet == "prospective_concern" or facet.startswith("prospective")):
            continue
        summary = _clean_snippet(_entry_field(mu, "summary") or "", 100)
        if not summary:
            continue
        spoken_date = _parse_local_date(
            _entry_field(mu, "selected_at", "updated_at", "occurred_at", "created_at")
        )
        matched = (
            _resolve_prospective_date_window(summary, spoken_date, now_local_date)
            if now_local_date is not None and spoken_date is not None
            else None
        )
        if matched is not None:
            prio, tag, _probe_date = matched
            ranked.append((prio, seq, f"{tag}{summary}"[:130]))
        else:
            date_tag = (
                f"[前瞻线索·{spoken_date.strftime('%m-%d')}] "
                if spoken_date is not None
                else "[前瞻线索] "
            )
            ranked.append((2, seq, f"{date_tag}{summary}"[:130]))
        seq += 1

    if now_local_date is not None:
        for item in _mapping_items(full_materials.get("relevant_facts")):
            if _is_withheld(item):
                continue
            status = _entry_field(item, "status")
            if status not in {None, "active"}:
                continue
            if not _is_counterpart_subject(item, actor_ref=actor_ref):
                continue
            raw_text = _entry_field(item, "source_excerpt", "text", "summary")
            cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", str(raw_text or "")).removeprefix("他："), 120)
            if not cleaned:
                continue
            spoken_date = _parse_local_date(
                _entry_field(item, "occurred_at", "occurred_to", "occurred_from", "updated_at", "committed_at")
            )
            matched = _resolve_prospective_date_window(cleaned, spoken_date, now_local_date)
            if matched is None:
                continue
            prio, tag, probe_date = matched
            clause = _clean_snippet(
                _extract_prospective_anchor_clause(cleaned, spoken_date, probe_date),
                84,
            )
            ranked.append((prio, seq, f"{tag}{clause}"[:130]))
            seq += 1

        for row in rd_rows:
            if not isinstance(row, Mapping) or _is_withheld(row):
                continue
            if str(row.get("speaker") or "") != "counterpart":
                continue
            raw_txt = str(row.get("text") or "").strip()
            if len(raw_txt) < 3 or raw_txt.startswith("[CQ:"):
                continue
            cleaned = _clean_snippet(raw_txt, 120)
            spoken_date = _parse_local_date(row.get("occurred_at"))
            matched = _resolve_prospective_date_window(cleaned, spoken_date, now_local_date)
            if matched is None:
                continue
            prio, tag, probe_date = matched
            clause = _clean_snippet(
                _extract_prospective_anchor_clause(cleaned, spoken_date, probe_date),
                84,
            )
            ranked.append((prio, seq, f"{tag}{clause}"[:130]))
            seq += 1

    ranked.sort(key=lambda item: (item[0], item[1]))
    out: list[str] = []
    seen_keys: set[str] = set()
    for _, _, cue in ranked:
        key = _dedup_key(cue)
        if key and key in seen_keys:
            continue
        if key:
            seen_keys.add(key)
        out.append(cue)
        if len(out) >= limit:
            break
    return out


_NON_COMMITTED_EPISTEMIC_MODES = frozenset(
    {"daydream", "wishlist", "imagination", "hypothetical", "non_committed"}
)


def _extract_counterpart_and_shared_understandings(
    *,
    full_materials: Mapping[str, object],
    limit: int = 4,
) -> list[str]:
    buckets: dict[str, list[str]] = {
        "counterpart_portrait": [],
        "open_curiosity": [],
        "shared_callback": [],
        "shared_wishlist": [],
        "relational_norms": [],
        "relational_habit": [],
    }
    for mu in _mapping_items(full_materials.get("memory_understandings")):
        if _is_withheld(mu):
            continue
        status = _entry_field(mu, "status")
        if status not in {None, "active"}:
            continue
        facet = str(_entry_field(mu, "facet") or "").strip()
        summary = _clean_snippet(_entry_field(mu, "summary") or "", 96)
        if not facet or not summary:
            continue
        epistemic = str(
            _entry_field(mu, "epistemic_mode", "epistemic_status", "namespace") or ""
        ).strip().lower()
        is_daydream = (
            facet == "shared_wishlist"
            or facet.startswith("shared_wishlist")
            or epistemic in _NON_COMMITTED_EPISTEMIC_MODES
        )
        if facet == "shared_wishlist" or facet.startswith("shared_wishlist"):
            buckets["shared_wishlist"].append(f"[共同畅想/非承诺白日梦] {summary}"[:120])
        elif facet == "counterpart_portrait" or facet.startswith("counterpart"):
            tag = "[对方印象/非承诺白日梦]" if is_daydream else "[对方印象]"
            buckets["counterpart_portrait"].append(f"{tag} {summary}"[:120])
        elif facet == "open_curiosity" or facet.startswith("curiosity"):
            buckets["open_curiosity"].append(f"[悬着的好奇] {summary}"[:120])
        elif facet == "shared_callback" or (
            facet.startswith("shared") and not facet.startswith("shared_wishlist")
        ):
            tag = "[共同畅想/非承诺白日梦]" if is_daydream else "[共同老梗]"
            buckets["shared_callback"].append(f"{tag} {summary}"[:120])
        elif facet == "relational_norms" or facet.startswith("relational_norms"):
            buckets["relational_norms"].append(f"[相处分寸] {summary}"[:120])
        elif facet == "relational_habit" or facet.startswith("relational_habit"):
            buckets["relational_habit"].append(f"[相处习惯] {summary}"[:120])

    non_empty = [items for items in buckets.values() if items]
    return _round_robin_collect(non_empty, limit=limit)


def _extract_personal_taste_and_dilemmas(
    *,
    full_materials: Mapping[str, object],
    now_dt: datetime | None,
    limit: int = 4,
) -> list[str]:
    taste_buckets: dict[str, list[str]] = {
        "personal_taste": [],
        "personal_longing": [],
        "cherished_object": [],
    }
    for mu in _mapping_items(full_materials.get("memory_understandings")):
        if _is_withheld(mu):
            continue
        status = _entry_field(mu, "status")
        if status not in {None, "active"}:
            continue
        facet = str(_entry_field(mu, "facet") or "").strip()
        summary = _clean_snippet(_entry_field(mu, "summary") or "", 96)
        if not facet or not summary:
            continue
        if facet == "personal_taste" or facet.startswith(("personal_taste", "aesthetic", "taste")):
            taste_buckets["personal_taste"].append(f"[个人观点/审美] {summary}"[:120])
        elif facet == "personal_longing" or facet.startswith("personal_longing"):
            taste_buckets["personal_longing"].append(f"[心里小念头] {summary}"[:120])
        elif facet == "cherished_object" or facet.startswith("cherished_object"):
            taste_buckets["cherished_object"].append(f"[留心物件] {summary}"[:120])

    unresolved_items: list[str] = []
    for th in _mapping_items(full_materials.get("unresolved")):
        if _is_withheld(th):
            continue
        status = _entry_field(th, "status")
        if status not in {None, "open", "active", "pending"}:
            continue
        th_text = _entry_field(th, "summary", "topic", "text", "anchor_excerpt", "reason", "description", "title")
        cleaned = _clean_snippet(str(th_text or ""), 96)
        if cleaned:
            unresolved_items.append(f"[未完心事/两难] {cleaned}"[:120])

    pending_choices: list[str] = []
    for plan in _mapping_items(full_materials.get("planned_activities")):
        if _is_withheld(plan):
            continue
        status = _entry_field(plan, "status")
        if status not in {None, "planned", "pending", "tentative", "undecided"}:
            continue
        window = _entry_field(plan, "scheduled_window")
        if isinstance(window, Mapping) and now_dt is not None:
            closes = _parse_local_datetime(window.get("closes_at"))
            if closes is not None and (now_dt - closes).total_seconds() > 2 * 3600:
                continue
        intention = _entry_field(plan, "accepted_intention", "intention", "summary", "title", "activity_kind")
        if isinstance(intention, Mapping):
            intention = intention.get("text") or intention.get("summary") or intention.get("title")
        cleaned = _clean_snippet(str(intention or ""), 96)
        if cleaned:
            pending_choices.append(f"[待定打算] {cleaned}"[:120])

    _PENDING_WP_STATUSES = frozenset({"pending", "tentative", "undecided", "optional", "open"})
    for entry in _mapping_items(full_materials.get("world_planning")):
        if _is_withheld(entry):
            continue
        wp = entry.get("world_planning") if isinstance(entry.get("world_planning"), Mapping) else entry
        if not isinstance(wp, Mapping) or _is_withheld(wp):
            continue
        for choice_key in ("pending_choices", "open_choices", "choices", "options"):
            raw_choices = wp.get(choice_key)
            if isinstance(raw_choices, list):
                for ch in raw_choices:
                    if isinstance(ch, str):
                        ch_clean = _clean_snippet(ch, 96)
                    elif isinstance(ch, Mapping) and not _is_withheld(ch):
                        ch_clean = _clean_snippet(
                            str(
                                ch.get("summary")
                                or ch.get("title")
                                or ch.get("text")
                                or ch.get("description")
                                or ch.get("label")
                                or ""
                            ),
                            96,
                        )
                    else:
                        ch_clean = ""
                    if ch_clean:
                        pending_choices.append(f"[待定小选择] {ch_clean}"[:120])
        upcoming = wp.get("upcoming")
        if isinstance(upcoming, list):
            for inst in upcoming:
                if not isinstance(inst, Mapping) or _is_withheld(inst):
                    continue
                inst_status = str(inst.get("status") or "").strip().lower()
                is_undecided = (
                    inst_status in _PENDING_WP_STATUSES
                    or inst.get("undecided") is True
                    or inst.get("optional") is True
                )
                if not is_undecided:
                    continue
                if now_dt is not None:
                    ends_at = _parse_local_datetime(inst.get("ends_at"))
                    if ends_at is not None and ends_at < now_dt:
                        continue
                inst_text = _clean_snippet(
                    str(inst.get("summary") or inst.get("title") or inst.get("description") or inst.get("text") or ""),
                    96,
                )
                if inst_text:
                    pending_choices.append(f"[待定安排] {inst_text}"[:120])
        wp_status = str(wp.get("status") or "").strip().lower()
        if wp_status in _PENDING_WP_STATUSES:
            wp_text = _clean_snippet(
                str(wp.get("summary") or wp.get("title") or wp.get("description") or wp.get("text") or ""),
                96,
            )
            if wp_text:
                pending_choices.append(f"[待定安排] {wp_text}"[:120])

    taste_combined = _round_robin_collect(
        [sub for sub in taste_buckets.values() if sub],
        limit=limit,
    )
    all_buckets: list[list[str]] = []
    if taste_combined:
        all_buckets.append(taste_combined)
    if unresolved_items:
        all_buckets.append(unresolved_items)
    if pending_choices:
        all_buckets.append(pending_choices)
    return _round_robin_collect(all_buckets, limit=limit)


_NPC_PRIVATE_PRIVACY_VALUES = frozenset(
    {"withhold", "private", "npc_private", "secret", "hidden", "internal"}
)
_NPC_PRIVATE_VISIBILITY_VALUES = frozenset(
    {
        "withhold",
        "private",
        "npc_private",
        "secret",
        "hidden",
        "npc_only",
        "offscreen",
        "unobserved",
        "internal",
    }
)
_NPC_OBSERVABLE_SCOPES = frozenset(
    {
        "public",
        "observable",
        "protagonist_exposed",
        "protagonist_observed",
        "direct_observation",
        "observed",
        "direct",
        "witnessed",
        "told",
        "told_to_protagonist",
        "heard",
        "overheard",
        "shared",
        "in_person",
        "chat",
    }
)
_INACTIVE_NPC_HOOK_STATUSES = frozenset(
    {"resolved", "closed", "cancelled", "withdrawn", "expired", "superseded", "archived"}
)
_STRONG_AFFECT_DEFAULT_THRESHOLD_BP = 3_000
_STRONG_AFFECT_NEGATIVE_THRESHOLD_BP = 2_500
_STRONG_AFFECT_POSITIVE_THRESHOLD_BP = 3_500
_NEGATIVE_RELATIONAL_AFFECT_DIMS = frozenset(
    {
        "hurt",
        "resentment",
        "anger",
        "loneliness",
        "sadness",
        "anxiety",
        "guilt",
        "jealousy",
        "embarrassment",
        "boredom",
    }
)
_AFFECT_FALLBACK_CN_LABELS: dict[str, str] = {
    "hurt": "委屈/受伤",
    "anger": "恼火/生气",
    "sadness": "低落/难过",
    "loneliness": "孤单/想念",
    "anxiety": "悬心/不安",
    "resentment": "郁结/闷气",
    "guilt": "愧疚/过意不去",
    "jealousy": "吃味/介意",
    "embarrassment": "窘迫/不好意思",
    "boredom": "无聊/提不起劲",
    "warmth": "温暖/熨帖",
    "joy": "雀跃/愉快",
    "relief": "松口气/释然",
    "curiosity": "好奇/挂念想看",
}
_SPECIAL_DATE_ADVISORY_TOKENS = (
    "special_date",
    "personal_date",
    "anniversary",
    "birthday",
    "milestone",
    "shared_date",
    "dyadic_date",
    "memorial_date",
)
_SPECIAL_DATE_FACET_PREFIXES = (
    "special_date",
    "personal_date",
    "anniversary",
    "birthday",
    "shared_date",
    "dyadic_date",
    "milestone_date",
)


def _is_protagonist_ref(ref: object, *, actor_ref: str | None = None) -> bool:
    if not isinstance(ref, str):
        return False
    cleaned = ref.strip()
    if not cleaned:
        return False
    if actor_ref and cleaned == actor_ref:
        return True
    return cleaned in {"agent:companion", "actor:companion", "self", "protagonist"}


def _is_npc_secret_or_withheld(item: Mapping[str, object]) -> bool:
    if _is_withheld(item):
        return True
    val = item.get("value")
    val_map = val if isinstance(val, Mapping) else None
    for src in (item, val_map):
        if src is None:
            continue
        for pkey in ("privacy_class", "privacy_ceiling"):
            pval = str(src.get(pkey) or "").strip().lower()
            if pval in _NPC_PRIVATE_PRIVACY_VALUES:
                return True
        for vkey in ("visibility", "visibility_scope", "epistemic_scope", "exposure", "exposure_mode"):
            vval = str(src.get(vkey) or "").strip().lower()
            if vval in _NPC_PRIVATE_VISIBILITY_VALUES:
                return True
        for bkey in ("secret", "is_secret", "withheld", "npc_only"):
            if src.get(bkey) is True:
                return True
        for ekey in (
            "protagonist_exposed",
            "exposed_to_protagonist",
            "protagonist_observed",
            "observable_by_protagonist",
            "visible_to_protagonist",
            "protagonist_participated",
        ):
            if src.get(ekey) is False:
                return True
    return False


def _has_protagonist_npc_exposure(
    item: Mapping[str, object],
    *,
    actor_ref: str | None = None,
) -> bool:
    val = item.get("value")
    val_map = val if isinstance(val, Mapping) else None
    for src in (item, val_map):
        if src is None:
            continue
        for flag in (
            "protagonist_exposed",
            "exposed_to_protagonist",
            "protagonist_observed",
            "observable_by_protagonist",
            "visible_to_protagonist",
            "protagonist_participated",
        ):
            if src.get(flag) is True:
                return True
        for skey in ("visibility", "visibility_scope", "epistemic_scope", "exposure", "exposure_mode"):
            sval = str(src.get(skey) or "").strip().lower()
            if sval in _NPC_OBSERVABLE_SCOPES:
                return True
        for lkey in (
            "participant_refs",
            "participants",
            "witness_refs",
            "exposed_to",
            "exposed_actor_refs",
            "observers",
            "observer_refs",
        ):
            refs = src.get(lkey)
            if isinstance(refs, (list, tuple, set)) and any(
                _is_protagonist_ref(r, actor_ref=actor_ref) for r in refs
            ):
                return True
        for rkey in ("toward_actor_ref", "observer_ref", "witness_ref", "told_to", "target_actor_ref"):
            if _is_protagonist_ref(src.get(rkey), actor_ref=actor_ref):
                return True
    return False


def _involves_npc(item: Mapping[str, object]) -> bool:
    val = item.get("value")
    val_map = val if isinstance(val, Mapping) else None
    for src in (item, val_map):
        if src is None:
            continue
        for nkey in ("npc_ref", "npc_id", "npc_name"):
            if isinstance(src.get(nkey), str) and str(src.get(nkey)).strip():
                return True
        for rkey in ("subject_ref", "owner_actor_ref", "actor_ref"):
            rval = str(src.get(rkey) or "").strip()
            if rval.startswith("npc:"):
                return True
        for lkey in ("participant_refs", "participants", "subject_refs", "actor_refs", "npc_refs"):
            refs = src.get(lkey)
            if isinstance(refs, (list, tuple, set)) and any(
                isinstance(r, str) and r.strip().startswith("npc:") for r in refs
            ):
                return True
    return False


def _extract_nested_experience_text(item: Mapping[str, object]) -> str:
    direct = _entry_field(
        item,
        "hook",
        "drama_hook",
        "observable_summary",
        "update_summary",
        "recent_observable_update",
        "observable_act",
        "summary",
        "description",
        "text",
        "detail",
        "source_excerpt",
        "headline",
        "title",
    )
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    content = _entry_field(item, "content")
    if isinstance(content, Mapping):
        wc = content.get("world_consequence")
        if isinstance(wc, Mapping):
            attempt = wc.get("authorized_attempt_result")
            if isinstance(attempt, Mapping) and isinstance(attempt.get("text"), str) and attempt["text"].strip():
                return attempt["text"].strip()
            env = wc.get("environment")
            if isinstance(env, str) and env.strip() and not env.strip().startswith(("#", "{")):
                return env.strip()
            if isinstance(env, Mapping):
                for ek in ("summary", "text", "setting"):
                    if isinstance(env.get(ek), str) and env[ek].strip():
                        return env[ek].strip()
        cr = content.get("character_response")
        if isinstance(cr, Mapping) and isinstance(cr.get("response_text"), str) and cr["response_text"].strip():
            return cr["response_text"].strip()
        for ck in ("summary", "text", "description"):
            if isinstance(content.get(ck), str) and content[ck].strip():
                return content[ck].strip()
    return ""


def _readable_npc_label(item: Mapping[str, object], fallback_name: str = "") -> str:
    for key in ("npc_name", "display_name", "name"):
        raw = _entry_field(item, key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:20]
    if fallback_name:
        return fallback_name[:20]
    for key in ("stable_identity_ref", "npc_ref", "npc_id"):
        raw = _entry_field(item, key)
        if isinstance(raw, str) and raw.strip():
            cand = raw.strip().removeprefix("npc:")
            if cand and len(cand) <= 20 and not re.fullmatch(r"[0-9a-f-]{16,}", cand):
                return cand
    return ""


def _format_npc_drama_line(text: str, npc_label: str = "") -> str:
    cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", text), 90)
    if not cleaned:
        return ""
    if npc_label and npc_label not in cleaned:
        return f"[身边人·{npc_label}] {cleaned}"[:105]
    return f"[身边人动态] {cleaned}"[:105]


def _extract_npc_recent_drama(
    *,
    full_materials: Mapping[str, object],
    actor_ref: str | None = None,
    limit: int = 3,
) -> list[str]:
    """Extract recent protagonist-observable NPC updates & unfinished drama hooks (never leaking secrets)."""
    hook_fresh: list[str] = []
    hook_shared: list[str] = []
    world_fresh: list[str] = []
    world_shared: list[str] = []
    exp_fresh: list[str] = []
    exp_shared: list[str] = []

    def _append(target_fresh: list[str], target_shared: list[str], item: Mapping[str, object], line: str) -> None:
        if not line:
            return
        if _entry_field(item, "shared_in_chat") is True or _entry_field(item, "already_shared_in_chat") is True:
            target_shared.append(line)
        else:
            target_fresh.append(line)

    for lane in ("social_drama_hooks", "npc_updates"):
        for item in _mapping_items(full_materials.get(lane)):
            if _is_npc_secret_or_withheld(item):
                continue
            status = str(_entry_field(item, "status") or "").strip().lower()
            if status in _INACTIVE_NPC_HOOK_STATUSES:
                continue
            if not _has_protagonist_npc_exposure(item, actor_ref=actor_ref):
                continue
            raw_text = _extract_nested_experience_text(item)
            if not raw_text:
                continue
            _append(hook_fresh, hook_shared, item, _format_npc_drama_line(raw_text, _readable_npc_label(item)))

    for lane in ("world_occurrences", "pending_world_occurrences"):
        for item in _mapping_items(full_materials.get(lane)):
            if _is_npc_secret_or_withheld(item):
                continue
            status = str(_entry_field(item, "status") or "").strip().lower()
            if status in {"cancelled", "withdrawn", "superseded", "expired"}:
                continue
            if not _involves_npc(item) or not _has_protagonist_npc_exposure(item, actor_ref=actor_ref):
                continue
            raw_text = _extract_nested_experience_text(item)
            if not raw_text:
                continue
            _append(world_fresh, world_shared, item, _format_npc_drama_line(raw_text, _readable_npc_label(item)))

    for npc in _mapping_items(full_materials.get("npcs")):
        if _is_npc_secret_or_withheld(npc):
            continue
        npc_status = str(_entry_field(npc, "status") or "").strip().lower()
        if npc_status in {"inactive", "archived", "withdrawn"}:
            continue
        npc_label = _readable_npc_label(npc)
        parent_exposed = _has_protagonist_npc_exposure(npc, actor_ref=actor_ref)
        for sub_key in ("social_drama_hooks", "drama_hooks", "observable_updates", "recent_updates", "public_updates", "updates"):
            sub_items = _mapping_items(_entry_field(npc, sub_key))
            for sub in sub_items:
                if _is_npc_secret_or_withheld(sub):
                    continue
                sub_status = str(_entry_field(sub, "status") or "").strip().lower()
                if sub_status in _INACTIVE_NPC_HOOK_STATUSES:
                    continue
                has_explicit_participants = any(
                    isinstance(_entry_field(sub, k), (list, tuple, set)) and bool(_entry_field(sub, k))
                    for k in ("participant_refs", "participants", "exposed_to", "witness_refs", "observers")
                )
                sub_exposed = _has_protagonist_npc_exposure(sub, actor_ref=actor_ref)
                if not sub_exposed and not (parent_exposed and not has_explicit_participants):
                    continue
                raw_text = _extract_nested_experience_text(sub)
                if raw_text:
                    _append(world_fresh, world_shared, sub, _format_npc_drama_line(raw_text, _readable_npc_label(sub, npc_label)))
        if parent_exposed:
            direct_obs = _entry_field(npc, "observable_summary", "recent_observable_update", "drama_hook")
            if isinstance(direct_obs, str) and direct_obs.strip():
                _append(world_fresh, world_shared, npc, _format_npc_drama_line(direct_obs.strip(), npc_label))

    for lane in ("recent_experiences", "recent_self_experiences"):
        for item in _mapping_items(full_materials.get(lane)):
            if _is_npc_secret_or_withheld(item):
                continue
            if not _involves_npc(item):
                continue
            has_part_list = any(
                isinstance(_entry_field(item, k), (list, tuple, set)) and bool(_entry_field(item, k))
                for k in ("participant_refs", "participants", "exposed_to", "witness_refs")
            )
            exposed = _has_protagonist_npc_exposure(item, actor_ref=actor_ref)
            if not exposed and not (lane == "recent_self_experiences" and not has_part_list):
                continue
            raw_text = _extract_nested_experience_text(item)
            if not raw_text:
                continue
            _append(exp_fresh, exp_shared, item, _format_npc_drama_line(raw_text, _readable_npc_label(item)))

    for adv in _mapping_items(full_materials.get("advisories")):
        if _is_withheld(adv):
            continue
        val = adv.get("value") if isinstance(adv.get("value"), Mapping) else adv
        if _is_withheld(val):
            continue
        if str(val.get("kind") or "").strip().lower() != "npc_drama_hooks":
            continue
        for cand in val.get("candidates") or ():
            if not isinstance(cand, Mapping) or _is_withheld(cand):
                continue
            cval = _clean_snippet(str(cand.get("value") or ""), 130)
            if cval:
                hook_fresh.append(cval)

    for att in _mapping_items(full_materials.get("npc_observable_attitudes")):
        if _is_npc_secret_or_withheld(att):
            continue
        if not _has_protagonist_npc_exposure(att, actor_ref=actor_ref):
            continue
        act = _entry_field(att, "observable_act")
        if isinstance(act, str) and act.strip():
            _append(exp_fresh, exp_shared, att, _format_npc_drama_line(act.strip(), _readable_npc_label(att)))

    buckets = [
        b
        for b in (
            hook_fresh,
            world_fresh,
            exp_fresh,
            hook_shared,
            world_shared,
            exp_shared,
        )
        if b
    ]
    return _round_robin_collect(buckets, limit=limit)


def _is_already_mentioned_in_companion_texts(
    *,
    headline: str,
    summary: str,
    canonical_url: str,
    companion_texts: list[str],
) -> bool:
    if not companion_texts:
        return False
    corpus = "\n".join(companion_texts)
    corpus_lower = corpus.lower()
    if canonical_url and len(canonical_url) >= 6 and canonical_url in corpus:
        return True
    bv_match = re.search(r"BV[A-Za-z0-9]{10}", f"{canonical_url} {headline} {summary}")
    if bv_match and bv_match.group(0) in corpus:
        return True
    clean_head = headline.strip()
    if len(clean_head) >= 4 and clean_head.lower() in corpus_lower:
        return True
    probe = f"{headline} {summary}".strip()
    if not probe:
        return False
    if re.search(r"[\u4e00-\u9fff]{2,}", probe):
        try:
            from ..plugins.memory_atlas.disclosure_ledger import _is_unshared_in_companion_dialogue

            return not _is_unshared_in_companion_dialogue(probe, companion_texts)
        except Exception:
            return False
    ascii_words = [
        w.lower()
        for w in re.findall(r"[A-Za-z0-9]{4,}", clean_head or probe)
        if w.lower() not in {"http", "https", "www", "html", "review", "article", "video"}
    ]
    if len(ascii_words) >= 2:
        hits = sum(1 for w in set(ascii_words) if w in corpus_lower)
        return hits >= 2
    return False


def _infer_world_tidbit_source_tag(item: Mapping[str, object], snap: Mapping[str, object] | None) -> str:
    for src in (item, snap):
        if not isinstance(src, Mapping):
            continue
        custom = src.get("source_label") or src.get("source_name")
        if isinstance(custom, str) and 1 <= len(custom.strip()) <= 12:
            return custom.strip()
    hint_parts = [
        str((src or {}).get(k) or "")
        for src in (item, snap)
        if isinstance(src, Mapping)
        for k in ("category", "domain", "source_kind", "channel_kind", "source_id", "upstream_publisher_ref", "canonical_url")
    ]
    hint = " ".join(hint_parts).lower()
    if "bilibili" in hint or "b23.tv" in hint or "bvid" in hint or "bili" in hint:
        return "B站"
    if any(tok in hint for tok in ("book", "reading", "douban_book", "literature", "novel", "poetry", "书评", "读书")):
        return "书评/读书"
    if any(tok in hint for tok in ("film", "movie", "cinema", "douban_movie", "影视", "电影", "剧评")):
        return "影视"
    if any(tok in hint for tok in ("culture", "essay", "art", "music", "podcast", "opinion", "editorial", "文化", "观点")):
        return "文化/观点"
    if any(tok in hint for tok in ("rss", "feed", "news", "blog", "article", "zhihu", "weibo", "society", "社会")):
        return "外界见闻"
    return "外界见闻"


def _extract_fresh_world_tidbits(
    *,
    full_materials: Mapping[str, object],
    companion_texts: list[str],
    limit: int = 3,
) -> list[str]:
    """Extract up to `limit` unmentioned external perceptions across ANY source (books/film/culture/RSS/Bilibili)."""
    try:
        from ..plugins.memory_atlas.disclosure_ledger import _lookup_disclosed_claim
    except Exception:
        _lookup_disclosed_claim = None
    try:
        from ..plugins.perception_bilibili.walking_in import _extract_raw_netizen_flavor
    except Exception:
        _extract_raw_netizen_flavor = None

    raw_items: list[Mapping[str, object]] = []
    for lane in ("perception", "external_perceptions"):
        raw_items.extend(_mapping_items(full_materials.get(lane)))
    if not raw_items:
        return []

    buckets_by_source: dict[str, list[tuple[float, int, str]]] = {}
    for idx, item in enumerate(raw_items):
        snap_raw = _entry_field(item, "snapshot")
        snap = snap_raw if isinstance(snap_raw, Mapping) else None
        if _is_withheld(item) or (snap is not None and _is_withheld(snap)):
            continue
        if _entry_field(item, "may_expose_to_character_model") is False or (
            snap is not None and snap.get("may_expose_to_character_model") is False
        ):
            continue
        if _entry_field(item, "shared_in_chat") is True or _entry_field(item, "already_shared_in_chat") is True:
            continue

        # Exclude inbound chat media/sticker attachment observations (not external world perception)
        kind_lower = str(
            _entry_field(item, "perception_kind", "source_kind", "kind", "channel") or ""
        ).strip().lower()
        has_external_anchor = bool(
            _entry_field(item, "headline", "title", "influence_id", "source_id", "canonical_url")
            or (snap is not None and (snap.get("headline") or snap.get("source_id") or snap.get("canonical_url")))
            or str(_entry_field(item, "source_ref") or "").startswith("life-influence:external-perception:")
        )
        if (
            _entry_field(item, "attachment_ref", "attachment_id")
            or kind_lower in {"inbound_media", "chat_image", "chat_attachment", "image_attachment", "image_observation", "sticker", "qq_attachment"}
        ) and not has_external_anchor:
            continue

        src_refs = tuple(
            str(r).strip()
            for r in (
                _entry_field(item, "source_ref"),
                _entry_field(item, "influence_id"),
                _entry_field(item, "perception_id"),
                snap.get("snapshot_ref") if snap is not None else None,
            )
            if isinstance(r, str) and r.strip()
        )
        if _lookup_disclosed_claim is not None and src_refs:
            try:
                if _lookup_disclosed_claim(src_refs, materials=full_materials) is not None:
                    continue
            except Exception:
                pass

        headline = str(
            _entry_field(item, "headline", "title")
            or (snap.get("headline") if snap is not None else "")
            or ""
        ).strip()
        licensed_summary = str(
            _entry_field(item, "licensed_summary")
            or (snap.get("licensed_summary") if snap is not None else "")
            or ""
        ).strip()
        summary = str(
            _entry_field(item, "subjective_summary", "summary", "excerpt", "description")
            or licensed_summary
            or ""
        ).strip()
        if not headline and not summary:
            continue
        canonical_url = str(
            _entry_field(item, "canonical_url", "url")
            or (snap.get("canonical_url") if snap is not None else "")
            or ""
        ).strip()
        if _is_already_mentioned_in_companion_texts(
            headline=headline,
            summary=summary,
            canonical_url=canonical_url,
            companion_texts=companion_texts,
        ):
            continue

        source_tag = _infer_world_tidbit_source_tag(item, snap)
        head_clean = _clean_snippet(headline, 36)
        sum_clean = _clean_snippet(summary, 64)
        may_quote = _entry_field(item, "may_quote")
        if may_quote is None and snap is not None:
            may_quote = snap.get("may_quote")
        flavor = ""
        if (
            _extract_raw_netizen_flavor is not None
            and licensed_summary
            and may_quote is not False
            and any(m in licensed_summary for m in ("高赞神评：", "字幕原文实读：", "时间轴弹幕："))
        ):
            try:
                flavor = _clean_snippet(_extract_raw_netizen_flavor(licensed_summary), 42)
            except Exception:
                flavor = ""
        if head_clean and sum_clean and head_clean not in sum_clean:
            body = f"{head_clean}：{sum_clean}"
        else:
            body = sum_clean or head_clean
        if flavor and flavor not in body:
            body = f"{body}（热评：{flavor}）"
        formatted = f"[{source_tag}] {body}"[:115]

        ts_dt = _parse_local_datetime(
            _entry_field(item, "observed_at", "accepted_at", "occurred_at", "published_at", "created_at")
            or (snap.get("observed_at") or snap.get("published_at") if snap is not None else None)
        )
        ts_val = ts_dt.timestamp() if ts_dt is not None else 0.0
        buckets_by_source.setdefault(source_tag, []).append((ts_val, -idx, formatted))

    if not buckets_by_source:
        return []
    ordered_buckets: list[list[str]] = []
    for entries in buckets_by_source.values():
        entries.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        ordered_buckets.append([text for _, _, text in entries])
    return _round_robin_collect(ordered_buckets, limit=limit)


def _extract_private_afterglow(
    *,
    full_materials: Mapping[str, object],
    now_dt: datetime | None = None,
    limit: int = 2,
) -> list[str]:
    """Surface active strong affect, unresolved private impressions, and self-expression aftermath for C10."""
    try:
        from ..plugins.affect_relationship.walking_in import (
            _AFFECT_CN_LABELS,
            _is_corrupted_sampling_text,
            _silence_wait_superseded,
        )
    except Exception:
        _AFFECT_CN_LABELS = _AFFECT_FALLBACK_CN_LABELS
        _is_corrupted_sampling_text = lambda _t: False  # noqa: E731
        _silence_wait_superseded = lambda _t, _ts, **_kw: False  # noqa: E731

    aftermath_items: list[str] = []
    affect_items: list[tuple[int, int, str]] = []
    impression_items: list[tuple[float, int, str]] = []

    # 1. Transient self-expression aftermath (N03)
    raw_aftermath = full_materials.get("self_expression_aftermath_observation")
    if isinstance(raw_aftermath, Mapping) and not _is_withheld(raw_aftermath):
        sent_txt = _clean_snippet(
            str(
                raw_aftermath.get("delivered_text")
                or raw_aftermath.get("text")
                or raw_aftermath.get("summary")
                or ""
            ),
            72,
        )
        if sent_txt:
            recall_hint = "，2分钟撤回窗仍在" if raw_aftermath.get("recall_window_open") is True else ""
            aftermath_items.append(f"[刚发消息余波] 刚发出“{sent_txt}”{recall_hint}"[:105])
    for adv in _mapping_items(full_materials.get("advisories")):
        if _is_withheld(adv):
            continue
        val = adv.get("value") if isinstance(adv.get("value"), Mapping) else adv
        kind = str(val.get("kind") or "").strip().lower()
        if "aftermath" not in kind and "self_expression" not in kind:
            continue
        cands = val.get("candidates")
        if isinstance(cands, list):
            for cand in cands:
                if isinstance(cand, Mapping):
                    ct = _clean_snippet(str(cand.get("value") or cand.get("summary") or ""), 84)
                    if ct:
                        aftermath_items.append(f"[刚发消息余波] {ct}"[:105])
                        break
        else:
            vt = _clean_snippet(str(val.get("summary") or val.get("value") or val.get("text") or ""), 84)
            if vt:
                aftermath_items.append(f"[刚发消息余波] {vt}"[:105])

    # 2. Active strong affect episodes
    raw_affect_entries: list[Mapping[str, object]] = []
    for key in ("affect", "active_affect_heads"):
        raw_affect_entries.extend(_mapping_items(full_materials.get(key)))
    for idx, ep in enumerate(raw_affect_entries):
        if _is_withheld(ep):
            continue
        status = str(_entry_field(ep, "status") or "").strip().lower()
        if status and status not in {"active", "open"}:
            continue
        if _entry_field(ep, "resolved_at", "superseded_at") is not None:
            continue
        comps = _entry_field(ep, "components")
        comp_list: list[Mapping[str, object]] = []
        if isinstance(comps, list):
            comp_list = [c for c in comps if isinstance(c, Mapping)]
        elif _entry_field(ep, "dimension") is not None:
            comp_list = [ep]
        strong_dims: list[tuple[int, str]] = []
        for comp in comp_list:
            dim = str(comp.get("dimension") or "").strip().lower()
            raw_val = comp.get("intensity_bp")
            if raw_val is None:
                raw_val = comp.get("target_intensity_bp")
            if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
                continue
            val_bp = int(raw_val)
            threshold = (
                _STRONG_AFFECT_NEGATIVE_THRESHOLD_BP
                if dim in _NEGATIVE_RELATIONAL_AFFECT_DIMS
                else _STRONG_AFFECT_POSITIVE_THRESHOLD_BP
                if dim in {"warmth", "joy"}
                else _STRONG_AFFECT_DEFAULT_THRESHOLD_BP
            )
            if val_bp >= threshold and dim in _AFFECT_CN_LABELS:
                strong_dims.append((val_bp, _AFFECT_CN_LABELS[dim]))
        if not strong_dims:
            continue
        strong_dims.sort(key=lambda pair: (-pair[0], pair[1]))
        peak_bp = strong_dims[0][0]
        dims_str = "、".join(f"{label}({bp}bp)" for bp, label in strong_dims[:2])
        cause = _clean_snippet(
            str(
                _entry_field(
                    ep, "summary", "cause", "trigger_summary", "reason", "label", "note"
                )
                or ""
            ),
            56,
        )
        line = f"[情绪余波] {dims_str}：{cause}" if cause else f"[情绪余波] {dims_str}"
        affect_items.append((peak_bp, -idx, line[:105]))
    affect_items.sort(key=lambda t: (t[0], t[1]), reverse=True)
    affect_lines = [line for _, _, line in affect_items]

    # 3. Recent unresolved private_impressions
    raw_imps: list[object] = []
    for key in ("private_impressions", "private_impression"):
        container = full_materials.get(key)
        if isinstance(container, Mapping) and isinstance(container.get("items"), list):
            raw_imps.extend(container["items"])
        elif isinstance(container, list):
            raw_imps.extend(container)
        elif isinstance(container, Mapping):
            raw_imps.append(container)
    for idx, raw_imp in enumerate(raw_imps):
        if isinstance(raw_imp, str):
            cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", raw_imp), 90)
            if cleaned and not _is_corrupted_sampling_text(cleaned):
                impression_items.append((0.0, -idx, f"[私下心事] {cleaned}"[:105]))
            continue
        if not isinstance(raw_imp, Mapping) or _is_withheld(raw_imp):
            continue
        status = str(_entry_field(raw_imp, "status") or "").strip().lower()
        if status and status not in {"active", "open", "unresolved"}:
            continue
        raw_txt = str(
            _entry_field(raw_imp, "reflection_summary", "summary", "stuck_with_me", "text") or ""
        ).strip()
        if not raw_txt or _is_corrupted_sampling_text(raw_txt):
            continue
        imp_dt = _parse_local_datetime(
            _entry_field(raw_imp, "last_supported", "updated_at", "recorded_at", "first_seen", "created_at")
        )
        try:
            if _silence_wait_superseded(raw_txt, imp_dt, materials=full_materials, logical_time=now_dt):
                continue
        except Exception:
            pass
        cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", raw_txt), 90)
        if not cleaned:
            continue
        ts_val = imp_dt.timestamp() if imp_dt is not None else 0.0
        impression_items.append((ts_val, -idx, f"[私下心事] {cleaned}"[:105]))
    impression_items.sort(key=lambda t: (t[0], t[1]), reverse=True)
    impression_lines = [line for _, _, line in impression_items]

    buckets = [b for b in (aftermath_items, affect_lines, impression_lines) if b]
    return _round_robin_collect(buckets, limit=limit)


def _format_special_date_entry(entry: object, *, now_local_date: date | None = None) -> str:
    if isinstance(entry, str):
        cleaned = _clean_snippet(_LEADING_TAG_RE.sub("", entry), 84)
        return f"[特别日子] {cleaned}"[:95] if cleaned else ""
    if not isinstance(entry, Mapping) or _is_withheld(entry):
        return ""
    status = str(_entry_field(entry, "status") or "").strip().lower()
    if status in {"expired", "cancelled", "withdrawn", "inactive", "archived"}:
        return ""
    offset_days = _entry_field(entry, "days_until", "offset_days")
    if isinstance(offset_days, (int, float)) and not isinstance(offset_days, bool):
        if abs(int(offset_days)) > 14:
            return ""
        d_int = int(offset_days)
        date_hint = (
            "今天"
            if d_int == 0
            else "明天"
            if d_int == 1
            else "昨天"
            if d_int == -1
            else f"{d_int}天后"
            if d_int > 1
            else f"{abs(d_int)}天前"
        )
    else:
        raw_date = _entry_field(entry, "date", "target_date", "anniversary_date", "occurs_on")
        parsed_d = _parse_local_date(raw_date)
        date_hint = ""
        if parsed_d is not None and now_local_date is not None:
            delta = (parsed_d - now_local_date).days
            if abs(delta) <= 14:
                date_hint = (
                    "今天"
                    if delta == 0
                    else "明天"
                    if delta == 1
                    else "昨天"
                    if delta == -1
                    else f"{delta}天后"
                    if delta > 1
                    else f"{abs(delta)}天前"
                )
            elif parsed_d.month == now_local_date.month and parsed_d.day == now_local_date.day:
                date_hint = "今天"
        elif isinstance(raw_date, str) and raw_date.strip():
            date_hint = raw_date.strip()[:16]

    label = str(
        _entry_field(entry, "label", "title", "name", "summary", "cue", "description", "value", "text")
        or ""
    ).strip()
    detail = str(_entry_field(entry, "detail", "note", "summary") or "").strip()
    cleaned_label = _clean_snippet(_LEADING_TAG_RE.sub("", label), 76)
    if not cleaned_label:
        return ""
    if detail and detail != label:
        cleaned_detail = _clean_snippet(detail, 40)
        if cleaned_detail and cleaned_detail not in cleaned_label:
            cleaned_label = f"{cleaned_label}（{cleaned_detail}）"
    tag = f"[特别日子·{date_hint}]" if date_hint else "[特别日子]"
    return f"{tag} {cleaned_label}"[:95]


def _extract_special_date_cues(
    *,
    full_materials: Mapping[str, object],
    now_local_date: date | None = None,
    now_dt: datetime | None = None,
    limit: int = 2,
) -> list[str]:
    """Surface personal anniversary / birthday / milestone cues from materials, calendar, present_moment, advisories."""
    collected: list[str] = []

    def _consume(raw: object) -> None:
        if raw is None:
            return
        if isinstance(raw, str):
            line = _format_special_date_entry(raw, now_local_date=now_local_date)
            if line:
                collected.append(line)
            return
        if isinstance(raw, list):
            for elem in raw:
                line = _format_special_date_entry(elem, now_local_date=now_local_date)
                if line:
                    collected.append(line)
            return
        if isinstance(raw, Mapping):
            if isinstance(raw.get("items"), list):
                for elem in raw["items"]:
                    line = _format_special_date_entry(elem, now_local_date=now_local_date)
                    if line:
                        collected.append(line)
            else:
                line = _format_special_date_entry(raw, now_local_date=now_local_date)
                if line:
                    collected.append(line)

    _SUBKEYS = (
        "special_date_cues",
        "special_dates",
        "personal_dates",
        "anniversaries",
        "anniversary",
        "birthdays",
        "birthday",
        "milestones",
        "milestone",
        "personal_milestones",
        "special_day",
        "calendar_special_dates",
    )

    for top_key in _SUBKEYS:
        if top_key in full_materials:
            _consume(full_materials.get(top_key))

    cal = full_materials.get("calendar")
    if isinstance(cal, Mapping) and not _is_withheld(cal):
        for sk in (*_SUBKEYS, "cues", "today_cues", "upcoming_cues"):
            if sk in cal:
                _consume(cal.get(sk))
        for list_k in ("items", "events"):
            raw_list = cal.get(list_k)
            if isinstance(raw_list, list):
                for ev in raw_list:
                    if not isinstance(ev, Mapping) or _is_withheld(ev):
                        continue
                    kind_l = str(ev.get("kind") or ev.get("category") or ev.get("type") or "").strip().lower()
                    if any(tok in kind_l for tok in _SPECIAL_DATE_ADVISORY_TOKENS) or ev.get("is_personal") is True:
                        _consume(ev)
    elif isinstance(cal, list):
        for ev in cal:
            if not isinstance(ev, Mapping) or _is_withheld(ev):
                continue
            kind_l = str(ev.get("kind") or ev.get("category") or ev.get("type") or "").strip().lower()
            if any(tok in kind_l for tok in _SPECIAL_DATE_ADVISORY_TOKENS) or ev.get("is_personal") is True:
                _consume(ev)

    pm = full_materials.get("present_moment")
    if isinstance(pm, Mapping) and not _is_withheld(pm):
        for sk in _SUBKEYS:
            if sk in pm:
                _consume(pm.get(sk))
        pm_cal = pm.get("calendar")
        if isinstance(pm_cal, Mapping) and not _is_withheld(pm_cal):
            for sk in (*_SUBKEYS, "cues", "today_cues"):
                if sk in pm_cal:
                    _consume(pm_cal.get(sk))

    for bio in _mapping_items(full_materials.get("biographical_context")):
        if _is_withheld(bio):
            continue
        for sk in _SUBKEYS:
            if sk in bio:
                _consume(bio.get(sk))

    for adv in _mapping_items(full_materials.get("advisories")):
        if _is_withheld(adv):
            continue
        val = adv.get("value") if isinstance(adv.get("value"), Mapping) else adv
        if _is_withheld(val):
            continue
        kind_l = str(val.get("kind") or "").strip().lower()
        if not any(tok in kind_l for tok in _SPECIAL_DATE_ADVISORY_TOKENS):
            continue
        cands = val.get("candidates")
        if isinstance(cands, list) and cands:
            for cand in cands:
                if isinstance(cand, Mapping) and not _is_withheld(cand):
                    _consume(cand)
        else:
            _consume(val)

    for mu in _mapping_items(full_materials.get("memory_understandings")):
        if _is_withheld(mu):
            continue
        status = _entry_field(mu, "status")
        if status not in {None, "active"}:
            continue
        facet = str(_entry_field(mu, "facet") or "").strip().lower()
        if facet and facet.startswith(_SPECIAL_DATE_FACET_PREFIXES):
            _consume(mu)

    if now_dt is not None:
        try:
            from ..plugins.fate_world.walking_in import extract_personal_special_date_cues

            raw_facts = full_materials.get("relevant_facts")
            facts_seq = (
                raw_facts.get("items")
                if isinstance(raw_facts, Mapping) and isinstance(raw_facts.get("items"), list)
                else raw_facts
                if isinstance(raw_facts, (list, tuple))
                else ()
            )
            raw_mus = full_materials.get("memory_understandings")
            mus_seq = (
                raw_mus.get("items")
                if isinstance(raw_mus, Mapping) and isinstance(raw_mus.get("items"), list)
                else raw_mus
                if isinstance(raw_mus, (list, tuple))
                else ()
            )
            grounded_cues = extract_personal_special_date_cues(
                now_dt,
                biographical_context=full_materials.get("biographical_context"),
                facts=facts_seq,
                memory_understandings=mus_seq,
                lookahead_days=2,
            )
            for gc in grounded_cues:
                label = _clean_snippet(f"{gc.label_zh}（{gc.month:02d}-{gc.day:02d}）", 96)
                if label:
                    collected.append(label)
        except Exception:
            pass

    return _round_robin_collect([collected], limit=limit) if collected else []


def _build_latent_impulse_task_prompt(purpose: str) -> str:
    if purpose == "proactive_contact":
        return (
            "此刻是你过自己日常时脑海里掠过念头的瞬间。人面对手机与当下生活，真实可能冒出的念头往往不只一种惯性反应："
            "请先扫一眼上下文里此刻真实存在的材料——此刻真实情绪与心里憋着的未决烦心事（active_affect、unresolved_worries）、"
            "眼前见闻与照片（shareable_visual_moments、just_shared_photo_standalone、fresh_world_tidbits、fresh_browsed_tidbit）、"
            "身边人动态（npc_recent_drama）、已排定回访或可撤回消息（scheduled_come_back、recallable_own_messages）、"
            "对方近况与前瞻线索（prospective_cues、counterpart_recent_facts）、共享旧梗/畅想/常伴物件与特殊日子（counterpart_and_shared_understandings、special_date_cues）、"
            "个人口味观点与未拍板小犹豫（personal_taste_and_dilemmas）、心事余波（private_afterglow），"
            "以及零负担随口闲扯、发图或给刚发出的照片补一句随口的话、悬念吊胃口、想找熟人倒苦水求安慰/显摆乐子，或干脆不想开口的沉默——"
            "只针对眼下确有真实触动的方向，自由写出 2 到 5 个彼此角度明显不同、不换皮重复的自然念头，并按真实直觉标上各自权重 weight（总和约 1.0）。"
            "切忌为了凑数硬编弱念头或无中生有：若此刻平淡犯懒或真没话想说，只写 2 条并把绝大部分权重给沉默完全自然；"
            "若此刻也可能干脆不打扰或先做自己的事，把沉默也作为一个真实选项标上对应权重；无真实对方线索绝不硬凑尬问，白日梦畅想不算既定承诺。"
            "注意分清主体与倾诉：自己的学业、社团、兼职排班、室友与家事属于自己的生活，不要把该找校内人办的事误当成对方是当事人；"
            "但这完全不妨碍在委屈憋闷时找信任的人吐槽垮掉求安慰、开心时显摆乐子、留半句悬念吊胃口或抛日常小纠结让他参谋，也不必在结尾强行拐回关系敲打或说教。"
            "严格基于上下文真实事实，绝不无中生有虚构上下文之外的新物品、新场景或新经历（纯假设脑洞与无目的轻闲扯不构成虚构世界事实）。"
            "每条一句平实第一人称大白话，不写心理学术语或格言口号，"
            '只返回严格 JSON：{"candidates":[{"id":"c1","weight":0.50,"impulse":"..."},...]}'
        )
    return (
        "此刻是你自己独处发呆、或刚忙完一阵闲下来的放空时刻。"
        "人在这种时候脑海里飘过的念头原本就以自己的生活和心绪为主——眼前的课业、校园与兼职日常、身边室友和熟人的动静、心里没放下的小烦恼或松快感；"
        "只有当某个人真的顺理成章浮现在你脑海里时，思绪才会自然漂到对方身上（想起近期的相处、改观、心软、距离感、惦记，或单纯没怎么想到他）。"
        "注意分清主体：把身边室友、同学和现实生活里的事与聊天对象分清，不要张冠李戴，也绝不脱离上下文硬凑感情或强行围绕对方做盘点。"
        "请站在“我”的真实处境里，只针对此刻确实可能浮现的方向，自由写出 2 到 4 个彼此明显不同的自然内心念头（若此刻心思完全在自己日常里、内心平静无波，把大部分权重留给顺其自然不作变动完全自然）。"
        "每条用一句平实第一人称大白话，不写心理学术语或格言口号，并标上你直觉中各自的概率权重 weight（总和约 1.0）。"
        '只返回严格 JSON：{"candidates":[{"id":"c1","weight":0.50,"impulse":"..."},...]}'
    )


def _compact_sampling_context(
    *,
    purpose: str,
    full_materials: Mapping[str, object],
    inner_continuity_narrative: str,
    core_life_atlas: Mapping[str, object],
    logical_time_iso: str,
    actor_ref: str | None = None,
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

    now_dt = _parse_local_datetime(logical_time_iso)
    now_local_date = _parse_local_date(logical_time_iso)

    counterpart_recent_facts = _extract_counterpart_recent_facts(
        full_materials=full_materials,
        core_life_atlas=core_life_atlas,
        actor_ref=actor_ref,
        limit=4,
    )
    prospective_cues = _extract_prospective_cues(
        full_materials=full_materials,
        rd_rows=rd_rows,
        now_local_date=now_local_date,
        actor_ref=actor_ref,
        limit=3,
    )
    counterpart_and_shared = _extract_counterpart_and_shared_understandings(
        full_materials=full_materials,
        limit=4,
    )
    personal_taste_and_dilemmas = _extract_personal_taste_and_dilemmas(
        full_materials=full_materials,
        now_dt=now_dt,
        limit=4,
    )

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
    npc_recent_drama: list[str] = []
    fresh_world_tidbits: list[str] = []
    private_afterglow: list[str] = []
    special_date_cues: list[str] = []
    active_affect_cues: list[str] = []
    unresolved_worries: list[str] = []
    just_shared_photo_standalone: str | None = None

    raw_affect = full_materials.get("affect")
    affect_items = (
        raw_affect
        if isinstance(raw_affect, list)
        else raw_affect.get("active_episodes")
        if isinstance(raw_affect, Mapping) and isinstance(raw_affect.get("active_episodes"), list)
        else raw_affect.get("items")
        if isinstance(raw_affect, Mapping) and isinstance(raw_affect.get("items"), list)
        else ()
    )
    for af in affect_items:
        if not isinstance(af, Mapping):
            continue
        comps = af.get("components")
        if isinstance(comps, list) and comps:
            for c in comps:
                if not isinstance(c, Mapping):
                    continue
                dim = str(c.get("dimension") or "").strip()
                val = c.get("intensity_bp") or c.get("current_intensity_bp")
                if dim and isinstance(val, (int, float)) and val >= 1500:
                    active_affect_cues.append(f"{dim}({int(val)}bp)")
        else:
            dim = str(af.get("dimension") or "").strip()
            val = af.get("intensity_bp") or af.get("current_intensity_bp")
            if dim and isinstance(val, (int, float)) and val >= 1500:
                active_affect_cues.append(f"{dim}({int(val)}bp)")
    active_affect_cues = active_affect_cues[:4]

    raw_unres = full_materials.get("unresolved")
    unres_items = (
        raw_unres
        if isinstance(raw_unres, list)
        else raw_unres.get("items")
        if isinstance(raw_unres, Mapping) and isinstance(raw_unres.get("items"), list)
        else ()
    )
    for u_item in unres_items[:3]:
        if isinstance(u_item, str) and u_item.strip():
            unresolved_worries.append(u_item.strip()[:120])
        elif isinstance(u_item, Mapping):
            utxt = str(u_item.get("summary") or u_item.get("text") or u_item.get("label") or "").strip()
            if utxt:
                unresolved_worries.append(utxt[:120])

    if purpose == "proactive_contact":
        raw_shared_photos = full_materials.get("photos_i_shared")
        photo_rows = (
            raw_shared_photos
            if isinstance(raw_shared_photos, list)
            else raw_shared_photos.get("items")
            if isinstance(raw_shared_photos, Mapping) and isinstance(raw_shared_photos.get("items"), list)
            else ()
        )
        if photo_rows and now_dt is not None:
            latest_photo = next(
                (p for p in reversed(photo_rows) if isinstance(p, Mapping)),
                None,
            )
            if latest_photo is not None and latest_photo.get("he_spoke_after") is False:
                shared_at_dt = _parse_local_datetime(
                    str(latest_photo.get("shared_at") or latest_photo.get("occurred_at") or "")
                )
                if shared_at_dt is not None:
                    age_sec = (now_dt - shared_at_dt).total_seconds()
                    if 0 <= age_sec <= 1_800:
                        about = str(
                            latest_photo.get("photo_about")
                            or latest_photo.get("about")
                            or latest_photo.get("caption")
                            or "一张刚拍的照片"
                        ).strip()[:80]
                        mins = max(1, int(age_sec // 60))
                        just_shared_photo_standalone = (
                            f"{mins}分钟前刚发出照片“{about}”（未附带文字，对方暂未回；可保持纯图不补话，也可随口补一两句）"
                        )
        from .fuzzy_trace_hygiene import prettify_dialogue_history_text

        comp_texts = [
            cleaned_ct
            for row in rd_rows[-30:]
            if isinstance(row, Mapping)
            and str(row.get("speaker") or "") == "companion"
            and str(row.get("text") or "").strip()
            for cleaned_ct in (prettify_dialogue_history_text(str(row.get("text") or "")),)
            if cleaned_ct and not cleaned_ct.startswith("[")
        ]
        if not comp_texts:
            comp_texts = [d["text"] for d in recent_dialogue if d.get("speaker") == "companion"]
        try:
            from ..plugins.perception_bilibili.walking_in import _walking_in_recent_browsed_tidbit

            tidbit = _walking_in_recent_browsed_tidbit(
                perception=full_materials.get("perception"),
                companion_texts=comp_texts,
                materials=full_materials,
            )
            if tidbit and "此前已在聊天提过" not in tidbit:
                fresh_browsed = tidbit[:180]
        except Exception:
            fresh_browsed = None
        npc_recent_drama = _extract_npc_recent_drama(
            full_materials=full_materials,
            actor_ref=actor_ref,
            limit=3,
        )
        fresh_world_tidbits = _extract_fresh_world_tidbits(
            full_materials=full_materials,
            companion_texts=comp_texts,
            limit=3,
        )
        private_afterglow = _extract_private_afterglow(
            full_materials=full_materials,
            now_dt=now_dt,
            limit=2,
        )
        special_date_cues = _extract_special_date_cues(
            full_materials=full_materials,
            now_local_date=now_local_date,
            now_dt=now_dt,
            limit=2,
        )

    local_time_note = ""
    if now_dt is not None:
        local_now = now_dt.astimezone(_SHANGHAI_TZ)
        lh = local_now.hour
        period = (
            "凌晨"
            if lh < 5
            else "早上"
            if lh < 9
            else "上午"
            if lh < 11
            else "中午"
            if lh < 13
            else "下午"
            if lh < 18
            else "晚上"
        )
        local_time_note = f"{local_now.strftime('%Y-%m-%d %H:%M')}（{period}）"

    ctx_payload: dict[str, object] = {
        "purpose": purpose,
        "logical_time": logical_time_iso,
        **({"local_time_note": local_time_note} if local_time_note else {}),
        "relationship": rel_summary,
        "inner_continuity_narrative": inner_continuity_narrative[:900],
        "recent_dialogue": recent_dialogue,
        "salient_memories": arcs[:4],
    }
    if counterpart_recent_facts:
        ctx_payload["counterpart_recent_facts"] = counterpart_recent_facts
    if prospective_cues:
        ctx_payload["prospective_cues"] = prospective_cues
    if counterpart_and_shared:
        ctx_payload["counterpart_and_shared_understandings"] = counterpart_and_shared
    if personal_taste_and_dilemmas:
        ctx_payload["personal_taste_and_dilemmas"] = personal_taste_and_dilemmas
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
    if npc_recent_drama:
        ctx_payload["npc_recent_drama"] = npc_recent_drama
    if fresh_world_tidbits:
        ctx_payload["fresh_world_tidbits"] = fresh_world_tidbits
    if active_affect_cues:
        ctx_payload["active_affect"] = active_affect_cues
    if unresolved_worries:
        ctx_payload["unresolved_worries"] = unresolved_worries
    if just_shared_photo_standalone:
        ctx_payload["just_shared_photo_standalone"] = just_shared_photo_standalone
    if private_afterglow:
        ctx_payload["private_afterglow"] = private_afterglow
    if special_date_cues:
        ctx_payload["special_date_cues"] = special_date_cues
    return ctx_payload


async def sample_latent_impulse_spotlight(
    *,
    model: object,
    living_frame_json: str | None,
    request: object,
    temperature: float,
    timeout_seconds: float = 25.0,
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

    task_prompt = _build_latent_impulse_task_prompt(purpose)

    snap_actor = str(getattr(snapshot, "actor_ref", "") or "").strip() or None
    compact_ctx = _compact_sampling_context(
        purpose=purpose,
        full_materials=full_mats,
        inner_continuity_narrative=narrative,
        core_life_atlas=atlas,
        logical_time_iso=lt_iso,
        actor_ref=snap_actor,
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
        logger.warning(
            "latent impulse sampling fell back cleanly: %s: %s",
            type(exc).__name__,
            exc,
        )
        return None
