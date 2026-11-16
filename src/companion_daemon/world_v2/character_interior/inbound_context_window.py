from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import re
from zoneinfo import ZoneInfo
from ..shared_string_view import unpack_shared_strings
CONTRACT = "inbound-narrative-window.1"
MAX_COMPANION_UTTERANCES = 2
MAX_OVERLAP_COMPANION_UTTERANCES = 8
_DEFAULT_LOCAL_TZ = ZoneInfo("Asia/Shanghai")
_TRANSIENT_FACT_PREDICATES = frozenset(
    {
        "situation.recent",
        "activity.current",
        "location.current",
        "schedule.commitment",
        "health.condition",
    }
)
_APPRAISAL_ENUM_SUFFIX_RE = re.compile(
    r"\s*/\s*(?:user|companion|npc|situation|third_party|unknown|world|self)"
    r"\s*/\s*(?:controllable|partly_controllable|uncontrollable|unknown)"
    r"\s*/\s*(?:low|moderate|high|severe|unknown)"
)
def _has_substantive_word_chars(text: str) -> bool:
    return any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text)
def _clean_prefetch_appraisal_text(text: str) -> str:
    cleaned = text.removeprefix("Remembered private interpretation — ").strip()
    cleaned = _APPRAISAL_ENUM_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned or text
def _episode_line_bodies(text: str) -> list[str]:
    if not text.startswith("一段聊天："):
        return []
    bodies: list[str] = []
    for raw_line in text.splitlines()[1:]:
        line = raw_line.strip()
        if not line:
            continue
        if "]: " in line:
            bodies.append(line.split("]: ", 1)[1].strip())
        else:
            bodies.append(line)
    return bodies
def _enrich_relevant_facts_temporal_scope(facts: object, logical_time: object) -> None:
    if not isinstance(facts, list):
        return
    now_dt = _recorded_second(logical_time)
    if now_dt is None:
        return
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date()
    for f_item in facts:
        if not isinstance(f_item, dict):
            continue
        pred = f_item.get("predicate_code")
        occ_raw = f_item.get("occurred_at")
        if not isinstance(pred, str) or not pred or not isinstance(occ_raw, str):
            continue
        occ_dt = _recorded_second(occ_raw)
        if occ_dt is None:
            continue
        day_diff = (now_local_date - occ_dt.astimezone(_DEFAULT_LOCAL_TZ).date()).days
        if day_diff <= 0:
            occurred_age = "今天"
        elif day_diff == 1:
            occurred_age = "昨天"
        elif day_diff < 30:
            occurred_age = f"{day_diff}天前"
        else:
            occurred_age = f"{day_diff // 30}个月前（{day_diff}天前）"
        f_item["occurred_age"] = occurred_age
        if pred in _TRANSIENT_FACT_PREDICATES:
            f_item["temporal_scope"] = "point_in_time_situation"
            if day_diff >= 1:
                f_item["temporal_note"] = f"{occurred_age}当时的动态/处境，非今日现状"
        else:
            f_item["temporal_scope"] = "durable_trait_or_identity"
def _recorded_second(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if instant.utcoffset() is None:
        return None
    return instant.replace(microsecond=0)
def _local_hour(instant: datetime) -> int:
    if instant.utcoffset() == timedelta(0):
        return instant.astimezone(_DEFAULT_LOCAL_TZ).hour
    return instant.hour
def _format_duration_human(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}分{sec}秒" if sec else f"{minutes}分钟"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}小时{mins}分" if mins else f"{hours}小时"
    days, rem_hours = divmod(hours, 24)
    return f"{days}天{rem_hours}小时" if rem_hours else f"{days}天"
def _dialogue_observation_timing(dialogue):
    if isinstance(dialogue, list):
        turns = [item for item in dialogue if isinstance(item, dict)]
        attention = {}
    elif isinstance(dialogue, dict):
        stable = dialogue.get("stable_turns")
        turns = [item for item in stable if isinstance(item, dict)] if isinstance(stable, list) else []
        volatile = dialogue.get("volatile_last_turn")
        if isinstance(volatile, dict):
            turns.append(volatile)
        attention = dialogue.get("per_turn_attention")
    else:
        turns, attention = [], {}
    attention = attention if isinstance(attention, dict) else {}
    def current_marker(item):
        ref = item.get("dialogue_id")
        reasons = item.get("continuity_reasons", ())
        mapped = attention.get(ref, ()) if isinstance(ref, str) else ()
        return ((isinstance(reasons, (list, tuple)) and "current_turn" in reasons)
                or (isinstance(mapped, (list, tuple)) and "current_turn" in mapped))
    candidates = [item for item in turns if item.get("speaker") == "counterpart" and current_marker(item)]
    current = candidates[0] if len(candidates) == 1 else None
    current_ref = current.get("dialogue_id") if current else None
    if not isinstance(current_ref, str) or not current_ref:
        current_ref = None
        current = None
    observed_at = current.get("occurred_at") if current else None
    current_second = _recorded_second(observed_at)
    comparisons = []
    unidentified_count = 0
    previous_counterpart_seconds: list[datetime] = []
    earlier_companion_seconds: list[datetime] = []
    counterpart_local_hours: set[int] = set()
    for item in turns:
        if item.get("speaker") == "counterpart":
            peer_second = _recorded_second(item.get("occurred_at"))
            if peer_second is not None:
                counterpart_local_hours.add(_local_hour(peer_second))
                if item is not current and current_second is not None and peer_second <= current_second:
                    previous_counterpart_seconds.append(peer_second)
            continue
        if item.get("speaker") != "companion":
            continue
        ref = item.get("dialogue_id")
        if not isinstance(ref, str) or not ref:
            unidentified_count += 1
            continue
        state = item.get("delivery_state")
        receipt_second = (_recorded_second(item.get("occurred_at"))
                          if isinstance(state, str) and state in {"provider_accepted", "delivered"}
                          else None)
        if receipt_second is not None and current_second is not None and receipt_second < current_second:
            earlier_companion_seconds.append(receipt_second)
        if current_second is None or receipt_second is None:
            relation = "timestamp_unknown"
        elif receipt_second == current_second:
            relation = "same_second_uncertain"
        elif receipt_second >= current_second + timedelta(seconds=1):
            relation = "role_receipt_recorded_after_observation_second"
        else:
            continue
        comparisons.append({"dialogue_ref": ref, "relation": relation})
    seconds_since_previous_counterpart_turn = (
        int((current_second - max(previous_counterpart_seconds)).total_seconds())
        if current_second is not None and previous_counterpart_seconds
        else None
    )
    seconds_since_latest_companion_turn = (
        int((current_second - max(earlier_companion_seconds)).total_seconds())
        if current_second is not None and earlier_companion_seconds
        else None
    )
    timing_view = {
        "contract": "dialogue-observation-timing.1",
        "current_ref": current_ref,
        "observation_recorded_at": observed_at if current_second is not None else None,
        "comparison_precision": "one_second_conservative" if current_second is not None else "unknown",
        "relation_scope": "observation_and_provider_receipt_only",
        "comparisons": comparisons,
        "unidentified_companion_records": unidentified_count,
        "instruction": (
            "这里比较的是消息观察时间与角色消息的平台回执时间，统一按秒保守比较；"
            "展示顺序或回执不能证明对方在写当前消息时已经看到、读到或回应过这些话。"
            "同秒、时钟差异和缺失时间均可能使先后不确定；角色话语及其记录的投递状态均保留。"
        ),
    }
    if current_second is not None:
        timing_view["counterpart_turn_local_hour"] = _local_hour(current_second)
        if seconds_since_previous_counterpart_turn is not None:
            timing_view["seconds_since_previous_counterpart_turn"] = (
                seconds_since_previous_counterpart_turn
            )
            timing_view["since_his_previous_message_human"] = _format_duration_human(
                seconds_since_previous_counterpart_turn
            )
        if seconds_since_latest_companion_turn is not None:
            timing_view["seconds_since_latest_companion_turn"] = (
                seconds_since_latest_companion_turn
            )
            timing_view["since_my_last_message_human"] = _format_duration_human(
                seconds_since_latest_companion_turn
            )
        if previous_counterpart_seconds:
            cp_sorted = sorted(set(previous_counterpart_seconds))
            if (current_second - cp_sorted[-1]).total_seconds() <= 300:
                burst_idx = len(cp_sorted) - 1
                while (
                    burst_idx > 0
                    and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() <= 300
                ):
                    burst_idx -= 1
                burst_start = cp_sorted[burst_idx]
                if (
                    burst_idx > 0
                    and (burst_start - cp_sorted[burst_idx - 1]).total_seconds() >= 1800
                ):
                    pre_burst_cp = cp_sorted[burst_idx - 1]
                    pre_silence_sec = int((burst_start - pre_burst_cp).total_seconds())
                    timing_view["silence_before_return_human"] = _format_duration_human(
                        pre_silence_sec
                    )
        if len(counterpart_local_hours) >= 2:
            timing_view["observed_counterpart_local_hours"] = sorted(
                counterpart_local_hours
            )
        all_turn_seconds = [*previous_counterpart_seconds, *earlier_companion_seconds, current_second]
        recent_30m = sum(
            1 for ts in all_turn_seconds if 0 <= int((current_second - ts).total_seconds()) <= 1800
        )
        if recent_30m >= 4:
            timing_view["recent_30m_turn_count"] = recent_30m
    return timing_view
def present_dialogue_observation_timing(packet):
    result = dict(packet)
    snapshot = packet.get("inner_life_snapshot")
    materials = snapshot.get("materials") if isinstance(snapshot, dict) else None
    if isinstance(materials, dict) and materials.get("contract") == "shared-string-view.1":
        materials = unpack_shared_strings(materials)
    dialogue = materials.get("recent_dialogue") if isinstance(materials, dict) else None
    correction = result.pop("role_result_correction", None)
    had_correction = "role_result_correction" in packet
    result["dialogue_observation_timing"] = _dialogue_observation_timing(dialogue)
    if had_correction:
        result["role_result_correction"] = correction
    return result
def bounded_inbound_context(
    packet,
    *,
    include_delivery_overlap=False,
    spoken_style_anchors=None,
    recent_jargon=None,
):
    result = deepcopy(packet)
    snapshot = result.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return result
    materials = snapshot.get("materials")
    if isinstance(materials, dict) and materials.get("contract") == "shared-string-view.1":
        materials = unpack_shared_strings(materials)
        snapshot["materials"] = materials
    if not isinstance(materials, dict):
        return result
    omitted = {}
    dialogue = materials.get("recent_dialogue")
    dialogue_seconds: list[datetime] = []
    settled_counterpart_seconds: list[datetime] = []
    companion_seconds: list[datetime] = []
    seq_companion_after_cp: dict[datetime, int] = {}
    all_texts_by_id: dict[str, str] = {}
    if isinstance(dialogue, list):
        all_texts_by_id = {
            ref_id: row["text"].strip()
            for row in dialogue
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dialogue_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict)
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        settled_counterpart_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict)
            and r.get("speaker") == "counterpart"
            and "current_turn" not in (r.get("continuity_reasons") or ())
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        companion_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict) and r.get("speaker") == "companion"
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        for idx_r, r in enumerate(dialogue):
            if (
                isinstance(r, dict)
                and r.get("speaker") == "counterpart"
                and "current_turn" not in (r.get("continuity_reasons") or ())
            ):
                ts = _recorded_second(r.get("occurred_at"))
                if ts is not None:
                    seq_companion_after_cp[ts] = sum(
                        1
                        for later_r in dialogue[idx_r + 1 :]
                        if isinstance(later_r, dict) and later_r.get("speaker") == "companion"
                    )
    if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list):
        rows = dialogue["stable_turns"]
        own = [i for i, row in enumerate(rows) if isinstance(row, dict) and row.get("speaker") == "companion"]
        max_own = (
            MAX_OVERLAP_COMPANION_UTTERANCES
            if include_delivery_overlap
            else MAX_COMPANION_UTTERANCES
        )
        keep = set(own[-max_own:])
        own_indices = set(own)
        volatile_turn = dialogue.get("volatile_last_turn")
        all_dialogue_rows = [*rows, volatile_turn] if isinstance(volatile_turn, dict) else list(rows)
        all_texts_by_id = {
            ref_id: row["text"].strip()
            for row in all_dialogue_rows
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dropped_texts_by_id = {
            row["dialogue_id"]: row["text"].strip()
            for i, row in enumerate(rows)
            if i in own_indices
            and i not in keep
            and isinstance(row.get("dialogue_id"), str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dialogue["stable_turns"] = [row for i, row in enumerate(rows) if i not in own_indices or i in keep]
        omitted["older_companion_utterances"] = len(own) - len(keep)
        if all_texts_by_id:
            conversation = materials.get("conversation")
            if isinstance(conversation, dict) and isinstance(conversation.get("entries"), list):
                restored_entries = []
                for entry in conversation["entries"]:
                    if (
                        isinstance(entry, dict)
                        and entry.get("source_ref") in all_texts_by_id
                        and isinstance(entry.get("display_prefix"), str)
                    ):
                        ref_id = entry["source_ref"]
                        prefix = entry["display_prefix"]
                        text_val = all_texts_by_id[ref_id]
                        if re.match(r"^\[CQ:recall,id=[A-Za-z0-9_-]{1,64}\]\Z", text_val.strip()):
                            text_val = "[撤回了刚才发的一条消息]"
                        elif text_val.strip() == "[CQ:poke]":
                            text_val = "[戳了戳对方]"
                        line_text = prefix + text_val
                        if ref_id in dropped_texts_by_id:
                            m_days = re.search(r"(\d+)\s*天前", prefix)
                            if (
                                m_days
                                and int(m_days.group(1)) > 14
                                and not (
                                    text_val.startswith("[一张") or text_val.startswith("[发了")
                                )
                            ):
                                continue
                            restored_entries.append({"line": line_text})
                        else:
                            restored_entries.append({"source_ref": ref_id, "line": line_text})
                    elif (
                        isinstance(entry, dict)
                        and "source_ref" not in entry
                        and isinstance(entry.get("line"), str)
                        and entry["line"].startswith("我（")
                        and "天前）：" in entry["line"]
                        and (m_line_days := re.search(r"我（(\d+)\s*天前）：", entry["line"])) is not None
                        and int(m_line_days.group(1)) > 14
                        and not ("）：[一张" in entry["line"] or "）：[发了" in entry["line"])
                    ):
                        continue
                    else:
                        if isinstance(entry, dict) and isinstance(entry.get("line"), str):
                            cleaned_line = re.sub(
                                r"\[CQ:recall,id=[A-Za-z0-9_-]{1,64}\]",
                                "[撤回了刚才发的一条消息]",
                                entry["line"],
                            ).replace("[CQ:poke]", "[戳了戳对方]")
                            if cleaned_line != entry["line"]:
                                entry = {**entry, "line": cleaned_line}
                        restored_entries.append(entry)
                conversation["entries"] = restored_entries
                live_lines = [
                    e["line"]
                    for e in restored_entries
                    if isinstance(e, dict) and isinstance(e.get("line"), str)
                ][-24:]
                cur_msg = result.get("current_trigger_message")
                if isinstance(cur_msg, dict) and live_lines:
                    result["current_trigger_message"] = {
                        "live_chat_window": live_lines,
                        **cur_msg,
                    }
        volatile_turn = dialogue.get("volatile_last_turn")
        all_dialogue_rows = [*rows, volatile_turn] if isinstance(volatile_turn, dict) else list(rows)
        dialogue_seconds = [
            ts
            for r in all_dialogue_rows
            if isinstance(r, dict)
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        settled_counterpart_seconds = [
            ts
            for r in rows
            if isinstance(r, dict)
            and r.get("speaker") == "counterpart"
            and "current_turn" not in (r.get("continuity_reasons") or ())
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        companion_seconds = [
            ts
            for r in all_dialogue_rows
            if isinstance(r, dict) and r.get("speaker") == "companion"
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        for idx_r, r in enumerate(all_dialogue_rows):
            if (
                isinstance(r, dict)
                and r.get("speaker") == "counterpart"
                and "current_turn" not in (r.get("continuity_reasons") or ())
            ):
                ts = _recorded_second(r.get("occurred_at"))
                if ts is not None:
                    seq_companion_after_cp[ts] = sum(
                        1
                        for later_r in all_dialogue_rows[idx_r + 1 :]
                        if isinstance(later_r, dict) and later_r.get("speaker") == "companion"
                    )
    cur_msg_check = result.get("current_trigger_message")
    if isinstance(cur_msg_check, dict) and "live_chat_window" not in cur_msg_check:
        raw_diag_rows = (
            all_dialogue_rows
            if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list)
            else dialogue
            if isinstance(dialogue, list)
            else []
        )
        if raw_diag_rows:
            from .contracts import _instant as _contract_instant, _rendered_conversation

            raw_lt_val = (
                (snapshot.get("cursor") or {}).get("logical_time")
                if isinstance(snapshot.get("cursor"), dict)
                else snapshot.get("logical_time")
            )
            fallback_lines = _rendered_conversation(
                {"recent_dialogue": raw_diag_rows[-24:]},
                _contract_instant(raw_lt_val),
            )
            if fallback_lines:
                result["current_trigger_message"] = {
                    "live_chat_window": fallback_lines[-24:],
                    **cur_msg_check,
                }
    def _companion_turns_after(cp_ts: datetime) -> int:
        ts_count = sum(1 for c_ts in companion_seconds if c_ts > cp_ts)
        seq_count = seq_companion_after_cp.get(cp_ts, 0)
        return max(ts_count, seq_count)
    impressions = materials.get("private_impressions")
    if isinstance(impressions, list):
        uncorrupted_impressions = [
            imp
            for imp in impressions
            if not (
                isinstance(imp, dict)
                and len(
                    re.findall(
                        r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]",
                        str(imp.get("reflection_summary") or ""),
                    )
                )
                >= 2
            )
        ]
        if len(uncorrupted_impressions) < len(impressions):
            omitted["superseded_private_impressions"] = omitted.get(
                "superseded_private_impressions", 0
            ) + (len(impressions) - len(uncorrupted_impressions))
            impressions = uncorrupted_impressions
            materials["private_impressions"] = impressions
    if settled_counterpart_seconds and isinstance(impressions, list):
        latest_settled_counterpart_at = max(settled_counterpart_seconds)
        latest_dialogue_at = (
            max(dialogue_seconds) if dialogue_seconds else latest_settled_counterpart_at
        )
        earliest_dialogue_at = min(dialogue_seconds) if dialogue_seconds else None
        kept_impressions = []
        for imp in impressions:
            if not isinstance(imp, dict):
                kept_impressions.append(imp)
                continue
            expiry = imp.get("expiry_condition")
            imp_time = _recorded_second(imp.get("last_supported") or imp.get("first_seen"))
            subject_ref = imp.get("subject_ref")
            conf_bp = imp.get("confidence_bp") if isinstance(imp.get("confidence_bp"), int) else 0
            matters_bp = (
                imp.get("matters_bp")
                if isinstance(imp.get("matters_bp"), int)
                else (imp.get("salience_bp") if isinstance(imp.get("salience_bp"), int) else 0)
            )
            is_high_salience = conf_bp >= 7500 or matters_bp >= 6500
            refl_text = str(imp.get("reflection_summary") or "")
            if len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", refl_text)) >= 2:
                continue
            cur_trig_txt = str(
                (result.get("current_trigger_message") or {}).get("text") or ""
                if isinstance(result.get("current_trigger_message"), dict)
                else ""
            )
            has_substantive_trigger = (
                sum(1 for ch in cur_trig_txt if "\u4e00" <= ch <= "\u9fff") >= 4
            )
            if (
                expiry == "until_counter_evidence"
                and imp_time is not None
                and (
                    imp_time < latest_settled_counterpart_at
                    or imp_time < latest_dialogue_at
                    or has_substantive_trigger
                )
                and any(k in refl_text for k in ("没下文", "没人接", "没他消息", "没回消息"))
            ):
                continue
            if (
                expiry == "until_appraisal_contradicted"
                and not is_high_salience
                and imp_time is not None
                and imp_time < latest_settled_counterpart_at
                and (latest_settled_counterpart_at - imp_time).total_seconds() >= 180
                and (
                    (isinstance(subject_ref, str) and subject_ref != "agent:companion")
                    or (earliest_dialogue_at is not None and imp_time >= earliest_dialogue_at)
                )
            ):
                continue
            if (
                len(impressions) > 1
                and expiry == "until_appraisal_contradicted"
                and not is_high_salience
                and imp_time is not None
                and (latest_dialogue_at - imp_time).total_seconds() >= 12 * 3600
            ):
                continue
            kept_impressions.append(imp)
        if len(kept_impressions) > 2:
            by_subject_counter_ev: dict[str, list[tuple[datetime, int]]] = {}
            for idx_imp, imp_entry in enumerate(kept_impressions):
                if (
                    isinstance(imp_entry, dict)
                    and imp_entry.get("expiry_condition") in {
                        "until_counter_evidence",
                        "until_appraisal_contradicted",
                    }
                    and isinstance(imp_entry.get("subject_ref"), str)
                ):
                    t_imp = _recorded_second(
                        imp_entry.get("last_supported") or imp_entry.get("first_seen")
                    ) or datetime.min.replace(tzinfo=_DEFAULT_LOCAL_TZ)
                    by_subject_counter_ev.setdefault(imp_entry["subject_ref"], []).append(
                        (t_imp, idx_imp)
                    )
            drop_counter_ev_indices: set[int] = set()
            for subj_items in by_subject_counter_ev.values():
                if len(subj_items) > 1:
                    ordered_subj = sorted(subj_items, key=lambda pair: (pair[0], pair[1]))
                    for _, drop_idx in ordered_subj[:-1]:
                        drop_counter_ev_indices.add(drop_idx)
            if drop_counter_ev_indices:
                kept_impressions = [
                    imp_entry
                    for idx_imp, imp_entry in enumerate(kept_impressions)
                    if idx_imp not in drop_counter_ev_indices
                ]
        if len(kept_impressions) < len(impressions):
            materials["private_impressions"] = kept_impressions
            omitted["superseded_private_impressions"] = omitted.get(
                "superseded_private_impressions", 0
            ) + (len(impressions) - len(kept_impressions))
    appraisals = materials.get("appraisals")
    if isinstance(appraisals, dict) and isinstance(appraisals.get("stable_rows"), list):
        columns = appraisals.get("columns", [])
        rows = list(appraisals["stable_rows"])
        volatile_last = appraisals.get("volatile_last_row")
        has_volatile = isinstance(volatile_last, list)
        if "since" in columns:
            index = columns.index("since")
            readings_idx = columns.index("readings") if "readings" in columns else None
            excerpts_idx = columns.index("excerpts") if "excerpts" in columns else None
            chat_cutoff = (
                max(dialogue_seconds)
                if dialogue_seconds
                else (max(settled_counterpart_seconds) if settled_counterpart_seconds else None)
            )
            settled_counterpart_cutoff = (
                max(settled_counterpart_seconds) if settled_counterpart_seconds else chat_cutoff
            )
            silence_appraisal_cutoff = settled_counterpart_cutoff
            if chat_cutoff is not None and settled_counterpart_seconds:
                cp_sorted = sorted(set(settled_counterpart_seconds))
                if (chat_cutoff - cp_sorted[-1]).total_seconds() <= 300:
                    burst_idx = len(cp_sorted) - 1
                    while (
                        burst_idx > 0
                        and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                        <= 300
                        and _companion_turns_after(cp_sorted[burst_idx - 1]) <= 1
                    ):
                        burst_idx -= 1
                    if (
                        burst_idx > 0
                        and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                        >= 1800
                        and _companion_turns_after(cp_sorted[burst_idx]) <= 1
                    ):
                        silence_appraisal_cutoff = cp_sorted[burst_idx - 1]
            def _is_superseded_chat_appraisal(row_item: object) -> bool:
                if chat_cutoff is None or not isinstance(row_item, list) or len(row_item) <= index:
                    return False
                since_sec = _recorded_second(row_item[index])
                if since_sec is None or since_sec >= chat_cutoff:
                    return False
                if (
                    excerpts_idx is not None
                    and len(row_item) > excerpts_idx
                    and isinstance(row_item[excerpts_idx], list)
                    and len(row_item[excerpts_idx]) > 0
                ):
                    return True
                if (
                    readings_idx is not None
                    and len(row_item) > readings_idx
                    and isinstance(row_item[readings_idx], list)
                    and row_item[readings_idx]
                ):
                    attributions = [
                        r[1]
                        for r in row_item[readings_idx]
                        if isinstance(r, list) and len(r) > 1 and isinstance(r[1], str)
                    ]
                    if (
                        attributions
                        and all(a in {"user", "unknown"} for a in attributions)
                        and silence_appraisal_cutoff is not None
                        and since_sec <= silence_appraisal_cutoff
                    ):
                        return True
                return False
            def _is_offline_only_appraisal(row_item: object) -> bool:
                if (
                    not isinstance(row_item, list)
                    or readings_idx is None
                    or len(row_item) <= readings_idx
                    or not isinstance(row_item[readings_idx], list)
                    or not row_item[readings_idx]
                ):
                    return False
                attributions = [
                    r[1]
                    for r in row_item[readings_idx]
                    if isinstance(r, list) and len(r) > 1 and isinstance(r[1], str)
                ]
                return bool(attributions) and all(a in {"npc", "world", "self"} for a in attributions)
            combined = rows + ([volatile_last] if has_volatile else [])
            try:
                ordered = sorted(
                    range(len(combined)),
                    key=lambda i: datetime.fromisoformat(str(combined[i][index])),
                )
            except (TypeError, ValueError, IndexError):
                ordered = list(range(len(combined)))
            kept_ordered = [
                i for i in ordered if not _is_superseded_chat_appraisal(combined[i])
            ]
            offline_indices = [i for i in kept_ordered if _is_offline_only_appraisal(combined[i])]
            user_indices = [i for i in kept_ordered if not _is_offline_only_appraisal(combined[i])]
            if user_indices and len(offline_indices) > 2:
                drop_offline = set(offline_indices[:-2])
                kept_ordered = [i for i in kept_ordered if i not in drop_offline]
            if has_volatile:
                if kept_ordered:
                    newest_idx = kept_ordered[-1]
                    appraisals["volatile_last_row"] = combined[newest_idx]
                    keep = set(kept_ordered[:-1][-4:])
                    appraisals["stable_rows"] = [
                        combined[i] for i in range(len(combined)) if i != newest_idx and i in keep
                    ]
                else:
                    appraisals.pop("volatile_last_row", None)
                    appraisals["stable_rows"] = []
                omitted["older_appraisal_narratives"] = max(
                    0, len(combined) - (1 if "volatile_last_row" in appraisals else 0) - len(appraisals["stable_rows"])
                )
            else:
                keep = set(kept_ordered[-4:])
                appraisals["stable_rows"] = [row for i, row in enumerate(rows) if i in keep]
                omitted["older_appraisal_narratives"] = len(rows) - len(keep)
    elif isinstance(appraisals, list) and len(appraisals) > 2:
        chat_cutoff_list = (
            max(dialogue_seconds)
            if dialogue_seconds
            else (max(settled_counterpart_seconds) if settled_counterpart_seconds else None)
        )
        filtered_appraisals = []
        for app_item in appraisals:
            if not isinstance(app_item, dict):
                filtered_appraisals.append(app_item)
                continue
            acc_sec = _recorded_second(app_item.get("accepted_at"))
            hyps = app_item.get("hypotheses") if isinstance(app_item.get("hypotheses"), list) else []
            attrs = [
                h.get("attribution")
                for h in hyps
                if isinstance(h, dict) and isinstance(h.get("attribution"), str)
            ]
            if (
                chat_cutoff_list is not None
                and acc_sec is not None
                and acc_sec < chat_cutoff_list
                and (
                    bool(app_item.get("stimulus_excerpts"))
                    or (attrs and all(a in {"user", "unknown"} for a in attrs))
                )
            ):
                continue
            filtered_appraisals.append(app_item)
        filtered_appraisals.sort(
            key=lambda a: _recorded_second(a.get("accepted_at"))
            if isinstance(a, dict) and _recorded_second(a.get("accepted_at")) is not None
            else datetime.min.replace(tzinfo=_DEFAULT_LOCAL_TZ)
        )
        materials["appraisals"] = filtered_appraisals[-2:]
    stable_self = materials.get("stable_self")
    if isinstance(stable_self, list):
        for item in stable_self:
            if isinstance(item, dict):
                slow = item.get("slow_evolving")
                if isinstance(slow, dict) and (
                    "coordinate_catalog_digest" in slow or "coordinate_catalog_version" in slow
                ):
                    item["slow_evolving"] = {
                        k: v
                        for k, v in slow.items()
                        if k not in {"coordinate_catalog_digest", "coordinate_catalog_version"}
                    }
    affect = materials.get("affect")
    if isinstance(affect, dict):
        entries = list(affect.get("stable_entries", []))
        if isinstance(affect.get("volatile_last_entry"), dict):
            entries.append(affect["volatile_last_entry"])
        for entry in entries:
            if isinstance(entry, dict):
                for component in entry.get("components", []):
                    if isinstance(component, dict):
                        component.pop("appraisal_refs", None)
    preserved_rel_authored_signals: list[object] = []
    relationships = materials.get("relationship")
    if isinstance(relationships, list):
        for rel in relationships:
            if isinstance(rel, dict):
                popped_sigs = rel.pop("recent_authored_signals", None)
                if not preserved_rel_authored_signals and isinstance(popped_sigs, list):
                    preserved_rel_authored_signals = list(popped_sigs)
                rel.pop("hysteresis", None)
    npc_relationships = materials.get("protagonist_npc_relationships")
    if isinstance(npc_relationships, list):
        for npc_rel in npc_relationships:
            if isinstance(npc_rel, dict):
                npc_rel.pop("recent_authored_signals", None)
                npc_rel.pop("variables", None)
                npc_rel.pop("temperature", None)
                npc_rel.pop("hysteresis", None)
    since_spoke = materials.get("since_he_last_spoke")
    if isinstance(since_spoke, dict):
        prior_sec = since_spoke.get("prior_silence_seconds")
        if isinstance(prior_sec, int) and not isinstance(prior_sec, bool) and prior_sec >= 60:
            since_spoke["prior_silence_human"] = _format_duration_human(prior_sec)
        if (
            isinstance(prior_sec, int)
            and not isinstance(prior_sec, bool)
            and prior_sec <= 300
            and len(settled_counterpart_seconds) >= 2
        ):
            cp_sorted = sorted(set(settled_counterpart_seconds))
            burst_idx = len(cp_sorted) - 1
            while (
                burst_idx > 0
                and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() <= 300
                and _companion_turns_after(cp_sorted[burst_idx - 1]) <= 1
            ):
                burst_idx -= 1
            if (
                burst_idx > 0
                and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() >= 1800
                and _companion_turns_after(cp_sorted[burst_idx]) <= 1
            ):
                pre_silence_sec = int(
                    (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                )
                since_spoke["silence_before_return_human"] = _format_duration_human(
                    pre_silence_sec
                )
    from ..model_context_reading import split_lived_moment_clauses
    lived_moment = materials.get("lived_moment")
    _INNER_MOMENT_PREFIXES = (
        "今天已经过的：",
        "此刻身边正发生：",
        "此前个人打算：",
        "刚经历：",
        "近期连续状态轨迹：",
        "近日亲历的具体经过：",
        "当下环境：",
        "眼前环境余光：",
        "近期活法与心气：",
        "我们平时的相处默契：",
        "心里悬着的好奇/未挑明念头：",
        "接下来自己的安排：",
        "心里记挂的个人心愿/打算：",
        "近期身上悬着的处境：",
        "脑海顺带闪过的旧事：",
        "心里记挂他的近况：",
        "平时对他的了解与喜好印象：",
        "平时自己的审美偏见与看法：",
        "手边刚刷到的闲事：",
        "被勾起的你们旧话头/小梗：",
        "今日近期课表/日程：",
        "刚刚延续的心绪：",
        "此刻情绪余波：",
        "此刻心里的关系拉扯：",
        "关系底色与近期相处：",
        "当前状态负荷：",
        "已连续清醒",
    )
    has_backed_current_activity = bool(materials.get("current_activities"))
    if isinstance(lived_moment, str):
        raw_clauses = split_lived_moment_clauses(lived_moment)
        all_clauses = [
            f"接下来自己的安排：{clause.removeprefix('此刻正在：').strip()}（当前时段个人打算，仅意图未作既成事实）"
            if has_backed_current_activity
            and clause.startswith("此刻正在：")
            and clause.removeprefix("此刻正在：").strip()
            else clause
            for clause in raw_clauses
        ]
        moment_parts = [
            clause
            for clause in all_clauses
            if clause.startswith(_INNER_MOMENT_PREFIXES)
        ]
        if moment_parts:
            materials["lived_moment"] = "。".join(moment_parts) + "。"
            inner_parts = [
                p for p in all_clauses if p.startswith(_INNER_MOMENT_PREFIXES)
            ]
            cur_msg = result.get("current_trigger_message")
            if isinstance(cur_msg, dict) and inner_parts:
                result["current_trigger_message"] = {
                    **cur_msg,
                    "current_inner_moment": "；".join(inner_parts),
                }
        else:
            materials.pop("lived_moment", None)
    elif isinstance(lived_moment, dict):
        cur_mom = lived_moment.get("current_moment")
        if isinstance(cur_mom, str):
            raw_clauses = split_lived_moment_clauses(cur_mom)
            all_clauses = [
                f"接下来自己的安排：{clause.removeprefix('此刻正在：').strip()}（当前时段个人打算，仅意图未作既成事实）"
                if has_backed_current_activity
                and clause.startswith("此刻正在：")
                and clause.removeprefix("此刻正在：").strip()
                else clause
                for clause in raw_clauses
            ]
            embodied_clauses = [
                clause
                for clause in all_clauses
                if not clause.startswith(("此刻正在：", "手头正忙：", "心里还搁着"))
            ]
            if embodied_clauses:
                joined_moment = "；".join(embodied_clauses)
                lived_moment["current_moment"] = joined_moment
                inner_parts = [
                    p for p in all_clauses if p.startswith(_INNER_MOMENT_PREFIXES)
                ]
                cur_msg = result.get("current_trigger_message")
                if isinstance(cur_msg, dict) and inner_parts:
                    result["current_trigger_message"] = {
                        **cur_msg,
                        "current_inner_moment": "；".join(inner_parts),
                    }
            else:
                lived_moment.pop("current_moment", None)
        else:
            lived_moment.pop("current_moment", None)
    photos_shared = materials.get("photos_i_shared")
    if isinstance(photos_shared, list):
        deictic_fixed_photos = []
        for p_item in photos_shared:
            if (
                isinstance(p_item, dict)
                and isinstance(p_item.get("when"), str)
                and p_item["when"].endswith("天前")
            ):
                p_copy = dict(p_item)
                for p_field in ("about", "line"):
                    p_val = p_copy.get(p_field)
                    if isinstance(p_val, str) and "昨天" in p_val:
                        p_copy[p_field] = p_val.replace("昨天", f"{p_item['when']}之前的")
                deictic_fixed_photos.append(p_copy)
            else:
                deictic_fixed_photos.append(p_item)
        materials["photos_i_shared"] = deictic_fixed_photos
    perception_items = materials.get("perception")
    if isinstance(perception_items, list):
        latest_chat_sec = max(dialogue_seconds) if dialogue_seconds else None
        kept_perception = []
        fallback_external_perception = []
        for p_item in perception_items:
            if not isinstance(p_item, dict):
                kept_perception.append(p_item)
                continue
            acc_sec = _recorded_second(p_item.get("accepted_at"))
            if (
                latest_chat_sec is not None
                and acc_sec is not None
                and (latest_chat_sec - acc_sec).total_seconds() > 6 * 3600
            ):
                if (
                    len(fallback_external_perception) < 2
                    and (latest_chat_sec - acc_sec).total_seconds() <= 48 * 3600
                    and (
                        p_item.get("headline")
                        or p_item.get("subjective_summary")
                        or p_item.get("licensed_summary")
                    )
                ):
                    fallback_external_perception.append(p_item)
                continue
            kept_perception.append(p_item)
        if not kept_perception and fallback_external_perception:
            kept_perception = fallback_external_perception
        if kept_perception:
            materials["perception"] = kept_perception
        else:
            materials.pop("perception", None)
    raw_logical_time = (
        (snapshot.get("cursor") or {}).get("logical_time")
        if isinstance(snapshot.get("cursor"), dict)
        else snapshot.get("logical_time")
    )
    _enrich_relevant_facts_temporal_scope(materials.get("relevant_facts"), raw_logical_time)
    auto_pre = materials.get("automatic_prefetch")
    if isinstance(auto_pre, dict) and isinstance(auto_pre.get("items"), list):
        latest_settled_cp = max(settled_counterpart_seconds) if settled_counterpart_seconds else None
        visible_dialogue_refs = set(all_texts_by_id.keys())
        visible_dialogue_texts = set(all_texts_by_id.values())
        live_tail_rows = (
            [*(dialogue.get("stable_turns") or [])[-6:], *([dialogue["volatile_last_turn"]] if isinstance(dialogue.get("volatile_last_turn"), dict) else [])]
            if isinstance(dialogue, dict)
            else []
        )
        live_tail_dialogue_refs = {
            ref_id
            for row in live_tail_rows
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str) and ref_id
        }
        live_tail_dialogue_texts = {
            row["text"].strip()
            for row in live_tail_rows
            if isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"].strip()
        }
        visible_fact_refs = {
            ref
            for f in (materials.get("relevant_facts") or ())
            if isinstance(f, dict)
            for ref in (f.get("source_ref") or f.get("fact_id"),)
            if isinstance(ref, str) and ref
        }
        visible_appraisal_refs: set[str] = set()
        cur_appraisals = materials.get("appraisals")
        if isinstance(cur_appraisals, dict) and isinstance(cur_appraisals.get("columns"), list):
            app_cols = cur_appraisals["columns"]
            if "ref" in app_cols:
                r_idx = app_cols.index("ref")
                app_rows = list(cur_appraisals.get("stable_rows") or [])
                if isinstance(cur_appraisals.get("volatile_last_row"), list):
                    app_rows.append(cur_appraisals["volatile_last_row"])
                visible_appraisal_refs = {
                    row[r_idx]
                    for row in app_rows
                    if isinstance(row, list) and len(row) > r_idx and isinstance(row[r_idx], str)
                }
        elif isinstance(cur_appraisals, list):
            visible_appraisal_refs = {
                a["source_ref"]
                for a in cur_appraisals
                if isinstance(a, dict) and isinstance(a.get("source_ref"), str)
            }
        visible_impression_refs = {
            imp["source_ref"]
            for imp in (materials.get("private_impressions") or ())
            if isinstance(imp, dict) and isinstance(imp.get("source_ref"), str)
        }
        visible_understanding_refs = {
            u["source_ref"]
            for u in (materials.get("memory_understandings") or ())
            if isinstance(u, dict) and isinstance(u.get("source_ref"), str)
        }
        recalled_boost_refs = _collect_recalled_boost_refs(materials)
        kept_auto_items = []
        non_dup_auto_items = []
        for item in auto_pre["items"]:
            if not isinstance(item, dict):
                kept_auto_items.append(item)
                non_dup_auto_items.append(item)
                continue
            src_ref = item.get("source_ref")
            is_read_boosted = (
                (isinstance(src_ref, str) and src_ref in recalled_boost_refs)
                or (isinstance(item.get("recall_count"), int) and item["recall_count"] > 0)
            )
            occ_to = _recorded_second(item.get("occurred_to") or item.get("occurred_from"))
            if item.get("source_slice") == "private_impressions" and latest_settled_cp is not None:
                imp_bp = item.get("importance_bp") if isinstance(item.get("importance_bp"), int) else 0
                raw_txt = str(item.get("text") or "")
                if (
                    occ_to is not None
                    and occ_to < latest_settled_cp
                    and any(c_ts > occ_to for c_ts in companion_seconds)
                    and any(
                        kw in raw_txt
                        for kw in ("没下文", "没人接", "还没回", "晾了一整天", "回了个眼睛表情")
                    )
                ):
                    continue
                if (
                    not is_read_boosted
                    and occ_to is not None
                    and occ_to < latest_settled_cp
                    and (latest_settled_cp - occ_to).total_seconds() >= 180
                    and imp_bp < 6500
                ):
                    continue
            text_val = item.get("text")
            src_slice = item.get("source_slice")
            if (
                not is_read_boosted
                and src_slice == "recalled_emotional_associations"
                and latest_settled_cp is not None
                and occ_to is not None
                and occ_to <= latest_settled_cp
                and (latest_settled_cp - occ_to).total_seconds() <= 6 * 3600
                and isinstance(src_ref, str)
                and src_ref not in visible_appraisal_refs
            ):
                continue
            if isinstance(text_val, str) and (
                src_slice == "recalled_emotional_associations"
                or text_val.startswith("Remembered private interpretation — ")
            ):
                text_val = _clean_prefetch_appraisal_text(text_val)
                item["text"] = text_val
            if isinstance(text_val, str) and (
                (isinstance(src_ref, str) and src_ref.startswith("dialogue-episode:"))
                or text_val.startswith("一段聊天：")
            ):
                ep_bodies = _episode_line_bodies(text_val)
                if ep_bodies and not any(_has_substantive_word_chars(b) for b in ep_bodies):
                    continue
            else:
                ep_bodies = []
            is_working_mem_dup = False
            if isinstance(src_ref, str) and (
                src_ref in visible_fact_refs
                or src_ref in visible_appraisal_refs
                or src_ref in visible_dialogue_refs
                or src_ref in visible_impression_refs
                or src_ref in visible_understanding_refs
                or (
                    src_ref.startswith("dialogue-episode:")
                    and src_ref.removeprefix("dialogue-episode:") in live_tail_dialogue_refs
                )
            ):
                is_working_mem_dup = True
            elif (
                src_slice == "recent_dialogue"
                and isinstance(text_val, str)
                and (
                    text_val.strip() in live_tail_dialogue_texts
                    or (ep_bodies and all(b in live_tail_dialogue_texts for b in ep_bodies))
                )
            ):
                is_working_mem_dup = True
            kept_auto_items.append(item)
            if not is_working_mem_dup:
                non_dup_auto_items.append(item)
        final_auto_items = non_dup_auto_items if non_dup_auto_items else kept_auto_items[:1]
        if recalled_boost_refs:
            boosted_front = [
                it
                for it in final_auto_items
                if isinstance(it, dict)
                and (
                    (isinstance(it.get("source_ref"), str) and it["source_ref"] in recalled_boost_refs)
                    or (isinstance(it.get("recall_count"), int) and it["recall_count"] > 0)
                )
            ]
            rest_auto = [it for it in final_auto_items if it not in boosted_front]
            final_auto_items = boosted_front + rest_auto
        auto_pre["items"] = final_auto_items
    from .contracts import chat_disclosure_ledger_scope, lookup_chat_disclosure_ledger
    recallable_own_messages: list[dict[str, object]] = []
    with chat_disclosure_ledger_scope(
        lookup_chat_disclosure_ledger(
            world_id=snapshot.get("world_id") if isinstance(snapshot, dict) else None,
            cursor=snapshot.get("cursor") if isinstance(snapshot, dict) else None,
        )
    ) as active_disclosure_ledger:
        if active_disclosure_ledger is not None and active_disclosure_ledger.recallable_own_messages:
            recallable_own_messages = [
                dict(item) for item in active_disclosure_ledger.recallable_own_messages
            ]
        elif isinstance(materials.get("recallable_own_messages"), list):
            recallable_own_messages = [
                dict(item)
                for item in materials["recallable_own_messages"]
                if isinstance(item, dict) and item.get("message_id")
            ]
        shortcuts = _citable_memory_shortcuts(
            materials,
            result.get("expression_hard_boundaries"),
            logical_time=(
                (snapshot.get("cursor") or {}).get("logical_time")
                if isinstance(snapshot.get("cursor"), dict)
                and (snapshot.get("cursor") or {}).get("logical_time")
                else snapshot.get("logical_time") or materials.get("logical_time")
            ),
        )
        memory_tree = _build_memory_tree_index(
            materials,
            shortcuts,
            boundaries=result.get("expression_hard_boundaries"),
            logical_time=raw_logical_time,
        )
        core_life_atlas = _build_core_life_atlas(
            materials,
            shortcuts,
            boundaries=result.get("expression_hard_boundaries"),
            logical_time=raw_logical_time,
            preserved_rel_authored_signals=preserved_rel_authored_signals,
        )
        inner_continuity_narrative = _build_inner_continuity_narrative(
            materials,
            core_life_atlas=core_life_atlas,
        )
        _annotate_unshared_materials_and_trigger(result, materials)
        attention_spotlight = _build_attention_spotlight(
            snapshot=snapshot if isinstance(snapshot, Mapping) else None,
            result=result,
            materials=materials,
            shortcuts=shortcuts,
            core_life_atlas=core_life_atlas,
        )
        from .contracts import INNER_RETENTION_MATERIAL_KEY, _instant, _rendered_inner_retention
        if INNER_RETENTION_MATERIAL_KEY in materials:
            refreshed_retention = _rendered_inner_retention(
                materials, _instant(raw_logical_time)
            )
            if refreshed_retention is not None:
                materials[INNER_RETENTION_MATERIAL_KEY] = refreshed_retention
            else:
                materials.pop(INNER_RETENTION_MATERIAL_KEY, None)
    _apply_faded_grain_to_prefetch_materials(materials, logical_time=raw_logical_time)
    from ..plugins import default_plugin_registry
    default_plugin_registry().run_present_hooks(result, materials)
    conv_obj = materials.get("conversation") if isinstance(materials, dict) else None
    if isinstance(conv_obj, dict) and isinstance(conv_obj.get("entries"), list):
        conv_obj["entries"] = [
            {
                **entry,
                "line": re.sub(
                    r"\[CQ:recall,id=[A-Za-z0-9_-]{1,64}\]",
                    "[撤回了刚才发的一条消息]",
                    entry["line"],
                ).replace("[CQ:poke]", "[戳了戳对方]"),
            }
            if isinstance(entry, dict)
            and isinstance(entry.get("line"), str)
            and ("[CQ:recall," in entry["line"] or "[CQ:poke]" in entry["line"])
            else entry
            for entry in conv_obj["entries"]
        ]
    has_correction = "role_result_correction" in result
    correction = result.pop("role_result_correction", None)
    if include_delivery_overlap:
        timing = _dialogue_observation_timing(materials.get("recent_dialogue"))
        result["dialogue_observation_timing"] = timing
    result["context_window"] = {
        "contract": "inbound-narrative-window.2" if include_delivery_overlap else CONTRACT,
        "scope": "model_presentation_only_not_deletion_or_complete_history",
        "omitted": omitted,
        **({"citable_memory_shortcuts": shortcuts} if shortcuts else {}),
        **({"memory_tree": memory_tree} if memory_tree else {}),
        **({"core_life_atlas": core_life_atlas} if core_life_atlas else {}),
        **({"inner_continuity_narrative": inner_continuity_narrative} if inner_continuity_narrative else {}),
        **({"attention_spotlight": attention_spotlight} if attention_spotlight else {}),
        **(
            {"recallable_own_messages": recallable_own_messages}
            if recallable_own_messages
            else {}
        ),
        "instruction": (
            "这是本轮展示窗口，只呈现近期片段；更早的发言和旧解释仍可检索，未在本窗口出现也不代表没发生。"
            "当前情绪、关系、事实和未完成事项仍保留，如何回应由你决定。"
        ),
    }
    if has_correction:
        result["role_result_correction"] = correction
    anchors_list = [dict(item) for item in (spoken_style_anchors or ()) if item]
    jargon_list = [dict(item) for item in (recent_jargon or ()) if item]
    if anchors_list:
        result["context_window"]["spoken_style_anchors"] = anchors_list
    if jargon_list:
        result["context_window"]["recent_jargon"] = jargon_list
    if anchors_list or jargon_list:
        result["context_window"]["style_memory_note"] = (
            "仅作平时的语感痕迹参考，不必复述原句或硬往当下塞词。"
        )
    return result
def _annotate_unshared_materials_and_trigger(result: dict, materials: dict) -> None:
    from .contracts import (
        _CJK_PARTICLES,
        _GENERIC_CHAT_BIGRAMS,
        _extract_companion_chat_texts,
        _has_disclosure_ledger,
        _is_unshared_in_companion_dialogue,
        _lookup_disclosed_claim,
    )
    companion_texts = _extract_companion_chat_texts(materials)
    has_inline_ledger = bool(materials.get("chat_disclosure_ledger"))
    if not companion_texts and not has_inline_ledger:
        return
    unshared_texts: list[str] = []
    bio = materials.get("biographical_context")
    bio_dict = (
        next((item for item in bio if isinstance(item, dict)), None)
        if isinstance(bio, list)
        else bio
        if isinstance(bio, dict)
        else None
    )
    if isinstance(bio_dict, dict):
        coords = bio_dict.get("settled_biographical_coordinates")
        if isinstance(coords, list):
            for coord in coords:
                if not isinstance(coord, dict):
                    continue
                summary = str(coord.get("summary") or "").strip()
                if not summary:
                    continue
                disclosed = _lookup_disclosed_claim(
                    (
                        coord.get("coordinate_ref"),
                        coord.get("settlement_event_ref"),
                        coord.get("source_ref"),
                    ),
                    materials=materials,
                    coordinate_summary=summary,
                )
                if disclosed is not None:
                    coord["shared_in_chat"] = True
                    coord["previously_shared_claim"] = disclosed["claim_text"][:72]
                    coord.pop("counterpart_prior_knowledge", None)
                    disclosed_corpus = [*companion_texts, disclosed["claim_text"]]
                    for sub_clause in re.split(r"[，。；！？—]+", summary):
                        sub_c = sub_clause.strip()
                        if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(sub_c, disclosed_corpus):
                            unshared_texts.append(sub_c)
                elif coord.get("shared_in_chat") is False or (
                    coord.get("shared_in_chat") is None
                    and _is_unshared_in_companion_dialogue(summary, companion_texts)
                ):
                    coord["shared_in_chat"] = False
                    coord["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
                    unshared_texts.append(summary)
                elif coord.get("shared_in_chat") is None and companion_texts:
                    for sub_clause in re.split(r"[，。；！？—]+", summary):
                        sub_c = sub_clause.strip()
                        if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(sub_c, companion_texts):
                            unshared_texts.append(sub_c)
    rse = materials.get("recent_self_experiences")
    rse_items = (
        rse.get("items")
        if isinstance(rse, dict) and isinstance(rse.get("items"), list)
        else rse
        if isinstance(rse, list)
        else []
    )
    for exp in rse_items:
        if not isinstance(exp, dict):
            continue
        exp_text = str(
            exp.get("text")
            or exp.get("what_happened")
            or exp.get("summary")
            or ""
        ).strip()
        if not exp_text and isinstance(exp.get("content"), dict):
            wc_obj = exp["content"].get("world_consequence")
            if isinstance(wc_obj, dict) and wc_obj.get("contract") != "world-consequence.3":
                env_obj = wc_obj.get("environment")
                att_obj = wc_obj.get("authorized_attempt_result")
                out_obj = wc_obj.get("intention_outcome")
                exp_text = str(
                    (env_obj.get("text") if isinstance(env_obj, dict) else "")
                    or (att_obj.get("text") if isinstance(att_obj, dict) else "")
                    or (out_obj.get("outcome_text") if isinstance(out_obj, dict) else "")
                    or ""
                ).strip()
        if not exp_text or exp_text.startswith(("华东师大校园学期日常安排", "嘉兴家里书店经营季安排")):
            continue
        disclosed = _lookup_disclosed_claim(
            (exp.get("source_ref"), exp.get("experience_id"), exp.get("occurrence_id")),
            materials=materials,
        )
        if disclosed is not None:
            exp["shared_in_chat"] = True
            exp["previously_shared_claim"] = disclosed["claim_text"][:72]
            exp.pop("counterpart_prior_knowledge", None)
            disclosed_corpus = [*companion_texts, disclosed["claim_text"]]
            for sub_clause in re.split(r"[，。；！？—]+", exp_text):
                sub_c = sub_clause.strip()
                if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(sub_c, disclosed_corpus):
                    unshared_texts.append(sub_c)
        elif exp.get("shared_in_chat") is False or (
            exp.get("shared_in_chat") is None
            and _is_unshared_in_companion_dialogue(exp_text, companion_texts)
        ):
            exp["shared_in_chat"] = False
            exp["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
            unshared_texts.append(exp_text)
        elif exp.get("shared_in_chat") is None and companion_texts:
            unshared_sub_clauses = [
                sub_c
                for sub_clause in re.split(r"[，。；！？—]+", exp_text)
                if len(sub_c := sub_clause.strip()) >= 4
                and _is_unshared_in_companion_dialogue(sub_c, companion_texts)
            ]
            if unshared_sub_clauses:
                unshared_texts.extend(unshared_sub_clauses)
    for recall_slice in (
        (materials.get("automatic_prefetch") or {}).get("items")
        if isinstance(materials.get("automatic_prefetch"), dict)
        else None,
        materials.get("remembered_material")
        if isinstance(materials.get("remembered_material"), list)
        else None,
    ):
        if not isinstance(recall_slice, list):
            continue
        for rec_item in recall_slice:
            if not isinstance(rec_item, dict):
                continue
            ref_candidates: list[object] = [
                rec_item.get("source_ref"),
                rec_item.get("candidate_id"),
            ]
            pre_meta = rec_item.get("prehistory")
            if isinstance(pre_meta, dict) and isinstance(pre_meta.get("story"), dict):
                ref_candidates.append(pre_meta["story"].get("record_ref"))
            excerpts = rec_item.get("source_excerpts")
            if isinstance(excerpts, list):
                for ex in excerpts:
                    if isinstance(ex, dict):
                        ref_candidates.extend(
                            (ex.get("source_id"), ex.get("authority_event_ref"), ex.get("source_ref"))
                        )
            rec_text = str(
                rec_item.get("text")
                or rec_item.get("source_excerpt")
                or (
                    excerpts[0].get("text")
                    if isinstance(excerpts, list) and excerpts and isinstance(excerpts[0], dict)
                    else excerpts[0]
                    if isinstance(excerpts, list) and excerpts and isinstance(excerpts[0], str)
                    else ""
                )
                or ""
            ).strip()
            is_prehistory_rec = (
                "prehistory-record:" in str(rec_item.get("source_ref") or "")
                or isinstance(pre_meta, dict)
            )
            disclosed = _lookup_disclosed_claim(ref_candidates, materials=materials)
            if disclosed is not None:
                rec_item["shared_in_chat"] = True
                rec_item["previously_shared_claim"] = disclosed["claim_text"][:72]
                rec_item.pop("counterpart_prior_knowledge", None)
            elif rec_text and (
                rec_item.get("shared_in_chat") is False
                or (
                    rec_item.get("shared_in_chat") is None
                    and (
                        (is_prehistory_rec and _has_disclosure_ledger(materials))
                        or _is_unshared_in_companion_dialogue(rec_text, companion_texts)
                    )
                )
            ):
                rec_item["shared_in_chat"] = False
                rec_item["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
    understandings = materials.get("memory_understandings")
    if isinstance(understandings, list):
        for mu in understandings:
            if not isinstance(mu, dict):
                continue
            mu_sum = str(mu.get("summary") or "").strip()
            if not mu_sum:
                continue
            if mu.get("facet") == "subjective_relationship" and any(
                k in mu_sum for k in ("Geoff", "他回我", "回我消息", "守着别人消息")
            ):
                continue
            if _is_unshared_in_companion_dialogue(mu_sum, companion_texts):
                unshared_texts.append(mu_sum)
            else:
                for sub_s in re.split(r"[。；;！？\n]+", mu_sum):
                    if len(sub_s.strip()) >= 8 and _is_unshared_in_companion_dialogue(
                        sub_s.strip(), companion_texts
                    ):
                        unshared_texts.append(sub_s.strip())
    cur_msg = result.get("current_trigger_message")
    if not isinstance(cur_msg, dict) or not unshared_texts:
        return
    trigger_text = str(cur_msg.get("text") or "").strip()
    if not trigger_text:
        return
    from .contracts import _STORY_STOP_CHARS

    companion_corpus = "\n".join(companion_texts)
    unshared_corpus = "\n".join(unshared_texts)
    matched_terms: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", trigger_text):
        i = 0
        while i < len(run) - 1:
            if i + 4 <= len(run):
                fg = run[i : i + 4]
                if (
                    fg in unshared_corpus
                    and fg not in companion_corpus
                    and fg[:2] not in _GENERIC_CHAT_BIGRAMS
                    and sum(1 for ch in fg if ch not in _STORY_STOP_CHARS) >= 2
                ):
                    if fg not in matched_terms:
                        matched_terms.append(fg)
                    i += 4
                    continue
            if i + 3 <= len(run):
                tg = run[i : i + 3]
                if (
                    tg in unshared_corpus
                    and tg not in companion_corpus
                    and tg[:2] not in _GENERIC_CHAT_BIGRAMS
                    and tg[1:] not in _GENERIC_CHAT_BIGRAMS
                    and sum(1 for ch in tg if ch not in _STORY_STOP_CHARS) >= 2
                ):
                    if tg not in matched_terms:
                        matched_terms.append(tg)
                    i += 3
                    continue
            bg = run[i : i + 2]
            if (
                bg not in _GENERIC_CHAT_BIGRAMS
                and not any(ch in _CJK_PARTICLES for ch in bg)
                and not any(ch in _STORY_STOP_CHARS for ch in bg)
                and bg in unshared_corpus
                and bg not in companion_corpus
            ):
                if bg not in matched_terms:
                    matched_terms.append(bg)
                i += 2
                continue
            i += 1
    if not matched_terms:
        return
    terms_str = "、".join(matched_terms[:4])
    notice = (
        f"信息差提醒：对方这句直接问起的「{terms_str}」属于你私下经历、"
        "从未在过往聊天里跟他说过的事（shared_in_chat=false），他按理原本无从知晓"
    )
    cur_msg["epistemic_prior_knowledge_mismatch"] = notice
    cur_inner = cur_msg.get("current_inner_moment")
    if isinstance(cur_inner, str) and cur_inner:
        cur_msg["current_inner_moment"] = f"{notice}；{cur_inner}"
    else:
        cur_msg["current_inner_moment"] = notice
_PREHISTORY_GENESIS_HEADER_RE = re.compile(
    r"^\s*\[该经历或信息在World启动前已为该角色所知[^\]]*\]\s*"
)
_PREHISTORY_RECORD_SPAN_RE = re.compile(
    r"^\s*\[记录时段\s+(\d{4})-(\d{2})-\d{2}[^\]]*?至\s+(\d{4})-(\d{2})-\d{2}[^\]]*\]\s*"
)
_PREHISTORY_EVENT_SPAN_RE = re.compile(
    r"\[事件发生时间\s+(\d{4})(?:-(\d{2}))?[^\]]*\]\s*"
)
_BUREAUCRATIC_JARGON_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("共用提交权限注销，不再处于待确认状态", "合写权限已经关了，不用再等确认"),
    ("不再处于待确认状态", "已经定下来了"),
    ("出具确认单", "给个准信"),
)
def _strip_memory_boilerplate_prefix(
    text: str,
    *,
    first_person_prehistory: bool = False,
) -> str:
    _ = first_person_prehistory
    cleaned = _PREHISTORY_GENESIS_HEADER_RE.sub("", text).strip()
    rec_tag = ""
    m_rec = _PREHISTORY_RECORD_SPAN_RE.match(cleaned)
    if m_rec:
        y1, m1, y2, m2 = m_rec.groups()
        rec_tag = y1 if (y1 == y2 and m1 == "01" and m2 == "12") else f"{y1}-{m1}"
        cleaned = cleaned[m_rec.end() :].strip()
    evt_tags: list[str] = []
    def _replace_evt(match: re.Match[str]) -> str:
        yr, mo = match.group(1), match.group(2)
        tag = f"{yr}-{mo}" if mo else yr
        evt_tags.append(tag)
        return f"[{tag}] "
    cleaned = _PREHISTORY_EVENT_SPAN_RE.sub(_replace_evt, cleaned).strip()
    if cleaned:
        cleaned = cleaned.replace("沈知栀", "我").replace("知栀", "我")
        for old_jargon, new_phrasing in _BUREAUCRATIC_JARGON_REPLACEMENTS:
            if old_jargon in cleaned:
                cleaned = cleaned.replace(old_jargon, new_phrasing)
    if rec_tag and not evt_tags and cleaned and not cleaned.startswith("["):
        cleaned = f"[{rec_tag}] {cleaned}"
    return cleaned
def _extract_dialogue_counterpart_excerpt(text: str, *, max_chars: int = 190) -> str:
    if "他：" not in text:
        return ""
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("他：")]
    if not raw_lines:
        return ""
    substantive = [ln for ln in raw_lines if len(ln.removeprefix("他：").strip()) >= 6]
    chosen = substantive or raw_lines
    return " / ".join(dict.fromkeys(chosen))[:max_chars]
def _citable_memory_shortcuts(
    materials: dict,
    boundaries: object,
    *,
    logical_time: object = None,
) -> list[dict[str, object]]:
    if not isinstance(boundaries, dict):
        return []
    aliases = boundaries.get("source_ref_aliases")
    claim_refs = boundaries.get("world_claim_source_refs")
    if not isinstance(aliases, dict) or not isinstance(claim_refs, dict) or not aliases or not claim_refs:
        return []
    now_dt = _recorded_second(logical_time)
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date() if now_dt is not None else None
    ref_to_alias = {
        canonical: alias
        for alias, canonical in aliases.items()
        if isinstance(alias, str) and isinstance(canonical, str)
    }
    alias_to_scopes: dict[str, list[str]] = {}
    for scope, refs in claim_refs.items():
        if isinstance(scope, str) and isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, str):
                    alias_to_scopes.setdefault(ref, []).append(scope)
    shortcuts: list[dict[str, object]] = []
    seen_aliases: set[str] = set()
    from .contracts import (
        _extract_companion_chat_texts,
        _has_disclosure_ledger,
        _is_unshared_in_companion_dialogue,
        _lookup_disclosed_claim,
    )
    companion_texts = _extract_companion_chat_texts(materials)
    recalled_boost_refs_preload = _collect_recalled_boost_refs(materials)
    alias_to_canonical = {
        alias: canonical
        for alias, canonical in aliases.items()
        if isinstance(alias, str) and isinstance(canonical, str)
    }
    rd_mat = materials.get("recent_dialogue")
    stable_rd_list = (
        list(rd_mat.get("stable_turns") or [])
        if isinstance(rd_mat, dict) and isinstance(rd_mat.get("stable_turns"), list)
        else []
    )
    live_tail_set = {
        id(r)
        for r in stable_rd_list[-2:]
        if isinstance(r, dict)
        and not r.get("recall_injected")
        and isinstance(r.get("occurred_at"), str)
        and now_local_date is not None
        and _recorded_second(r["occurred_at"]) is not None
        and (now_local_date - _recorded_second(r["occurred_at"]).astimezone(_DEFAULT_LOCAL_TZ).date()).days == 0
    }
    older_counterpart_turns = (
        [
            {
                **row,
                "source_ref": row.get("dialogue_id") or row.get("source_ref"),
            }
            for row in stable_rd_list
            if isinstance(row, dict)
            and id(row) not in live_tail_set
            and row.get("speaker") == "counterpart"
            and isinstance(row.get("occurred_at"), str)
            and now_local_date is not None
            and (_recorded_second(row["occurred_at"]) is not None)
            and (
                row.get("recall_injected") is True
                or (now_local_date - _recorded_second(row["occurred_at"]).astimezone(_DEFAULT_LOCAL_TZ).date()).days >= 1
            )
        ]
        if stable_rd_list
        else None
    )
    slices = (
        ("automatic_prefetch", (materials.get("automatic_prefetch") or {}).get("items") if isinstance(materials.get("automatic_prefetch"), dict) else None),
        ("selected_recall", (materials.get("selected_recall") or {}).get("items") if isinstance(materials.get("selected_recall"), dict) else None),
        ("remembered_material", materials.get("remembered_material") if isinstance(materials.get("remembered_material"), list) else None),
        ("recent_self_experiences", (materials.get("recent_self_experiences") or {}).get("items") if isinstance(materials.get("recent_self_experiences"), dict) else None),
        ("perception", materials.get("perception") if isinstance(materials.get("perception"), list) else None),
        ("relevant_facts", materials.get("relevant_facts") if isinstance(materials.get("relevant_facts"), list) else None),
        ("recent_dialogue", older_counterpart_turns),
    )
    for slice_name, items in slices:
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_candidates: list[object] = [item.get("source_ref"), item.get("influence_id")]
            if isinstance(item.get("prehistory"), dict) and isinstance(item["prehistory"].get("story"), dict):
                raw_candidates.append(item["prehistory"]["story"].get("record_ref"))
            if isinstance(item.get("source_refs"), list):
                raw_candidates.extend(item["source_refs"])
            if isinstance(item.get("source_excerpts"), list):
                for ex in item["source_excerpts"]:
                    if isinstance(ex, dict):
                        raw_candidates.extend((ex.get("source_id"), ex.get("authority_event_ref"), ex.get("source_ref")))
            src_ref = None
            alias = None
            for cand_ref in raw_candidates:
                if not isinstance(cand_ref, str) or not cand_ref:
                    continue
                cand_alias = (
                    cand_ref
                    if cand_ref in alias_to_scopes
                    else ref_to_alias.get(cand_ref)
                )
                if cand_alias and alias_to_scopes.get(cand_alias):
                    src_ref = cand_ref
                    alias = cand_alias
                    break
            scopes = alias_to_scopes.get(alias or "", []) if alias else []
            if not alias or not scopes or alias in seen_aliases:
                continue
            p_title = item.get("title") or item.get("headline")
            p_sum = (
                item.get("what_happened")
                or item.get("subjective_summary")
                or item.get("licensed_summary")
                or item.get("summary")
                or item.get("content_summary")
            )
            content_dict = item.get("content") if isinstance(item.get("content"), dict) else {}
            wc_dict = content_dict.get("world_consequence") if isinstance(content_dict.get("world_consequence"), dict) else {}
            wc_text = (
                (wc_dict.get("authorized_attempt_result") or {}).get("text")
                if isinstance(wc_dict.get("authorized_attempt_result"), dict)
                else None
            ) or (
                (wc_dict.get("environment") or {}).get("text")
                if isinstance(wc_dict.get("environment"), dict)
                else None
            )
            cr_text = (
                (content_dict.get("character_response") or {}).get("response_text")
                if isinstance(content_dict.get("character_response"), dict)
                else None
            )
            wc_and_cr = (
                f"{wc_text.strip().rstrip('。； ')}（当时反应：{cr_text.strip()}）"
                if isinstance(wc_text, str) and wc_text.strip() and isinstance(cr_text, str) and cr_text.strip()
                else wc_text
                if isinstance(wc_text, str) and wc_text.strip()
                else cr_text
                if isinstance(cr_text, str) and cr_text.strip()
                else None
            )
            preview = (
                item.get("text")
                or item.get("source_excerpt")
                or (
                    item.get("value", {}).get("text")
                    if isinstance(item.get("value"), dict)
                    else None
                )
                or (
                    item["source_excerpts"][0]
                    if isinstance(item.get("source_excerpts"), list)
                    and item["source_excerpts"]
                    and isinstance(item["source_excerpts"][0], str)
                    else None
                )
                or (
                    f"{p_title} — {p_sum}"
                    if isinstance(p_title, str) and p_title and isinstance(p_sum, str) and p_sum
                    else None
                )
                or p_sum
                or p_title
                or wc_and_cr
            )
            if not isinstance(preview, str) or not preview.strip():
                continue
            when_local = None
            day_diff: int | None = None
            raw_ts = item.get("occurred_to") or item.get("occurred_from") or item.get("occurred_at") or item.get("settled_at")
            item_dt = _recorded_second(raw_ts)
            if item_dt is not None and now_local_date is not None:
                local_dt = item_dt.astimezone(_DEFAULT_LOCAL_TZ)
                day_diff = (now_local_date - local_dt.date()).days
                if day_diff == 1:
                    when_local = f"昨天({local_dt.strftime('%m-%d %H:%M')})记录，内含『今晚/明早』指当时而非此刻"
                elif day_diff > 1:
                    when_local = f"{day_diff}天前({local_dt.strftime('%Y-%m-%d')})记录，内含『今晚/明早』指当时"
                elif day_diff == 0:
                    when_local = f"今天({local_dt.strftime('%H:%M')})记录"
            canonical_ref = alias_to_canonical.get(alias, src_ref)
            item_ref_candidates: list[object] = [src_ref, canonical_ref]
            if isinstance(item.get("prehistory"), dict) and isinstance(item["prehistory"].get("story"), dict):
                item_ref_candidates.append(item["prehistory"]["story"].get("record_ref"))
            if isinstance(item.get("source_excerpts"), list):
                for ex in item["source_excerpts"]:
                    if isinstance(ex, dict):
                        item_ref_candidates.extend(
                            (ex.get("source_id"), ex.get("authority_event_ref"), ex.get("source_ref"))
                        )
            disclosed_claim = _lookup_disclosed_claim(item_ref_candidates, materials=materials)
            explicit_unshared = (
                disclosed_claim is None
                and (
                    item.get("already_shared_in_chat") is False
                    or item.get("shared_in_chat") is False
                )
            )
            explicit_shared = (
                disclosed_claim is not None
                or item.get("already_shared_in_chat") is True
                or item.get("shared_in_chat") is True
            )
            ref_Check_str = str(canonical_ref or src_ref or "")
            is_prehistory_item = (
                "prehistory-record:" in ref_Check_str
                or "prehistory-story:" in ref_Check_str
                or isinstance(item.get("prehistory"), dict)
            )
            inferred_unshared = (
                not explicit_shared
                and slice_name in {"recent_self_experiences", "remembered_material", "automatic_prefetch", "perception"}
                and (
                    (is_prehistory_item and _has_disclosure_ledger(materials))
                    or _is_unshared_in_companion_dialogue(preview, companion_texts)
                )
            )
            unshared_flag = bool(
                (
                    "shared_history" not in scopes
                    or slice_name in {"perception", "recent_self_experiences", "biographical_context"}
                )
                and not preview.startswith(("华东师大校园学期日常安排", "嘉兴家里书店经营季安排"))
                and (explicit_unshared or inferred_unshared)
            )
            is_landmark = (
                (isinstance(item.get("importance_bp"), int) and not isinstance(item.get("importance_bp"), bool) and item["importance_bp"] >= 7000)
                or (isinstance(item.get("salience_bp"), int) and not isinstance(item.get("salience_bp"), bool) and item["salience_bp"] >= 7000)
            )
            is_faded = _is_faded_ordinary_memory(
                item,
                day_diff=day_diff,
                slice_name=slice_name,
                is_landmark=is_landmark,
                is_prehistory_item=is_prehistory_item,
                boost_refs=recalled_boost_refs_preload,
                canonical_ref=str(canonical_ref or ""),
            )
            is_counterpart_utterance = (
                item.get("epistemic_scope") == "counterpart_report_only"
                or item.get("speaker") == "counterpart"
                or ("他：" in preview and slice_name in {"selected_recall", "remembered_material", "automatic_prefetch", "recent_dialogue"})
            )
            clean_preview = _strip_memory_boilerplate_prefix(
                preview,
                first_person_prehistory=is_prehistory_item,
            )
            if (
                is_prehistory_item
                and clean_preview
                and not clean_preview.startswith("[")
                and item_dt is not None
            ):
                clean_preview = f"[{item_dt.astimezone(_DEFAULT_LOCAL_TZ).strftime('%Y-%m')}] {clean_preview}"
            counterpart_excerpt = (
                _extract_dialogue_counterpart_excerpt(clean_preview)
                if ("一段聊天：" in clean_preview or is_counterpart_utterance)
                else ""
            )
            if is_faded and day_diff is not None:
                when_local = _faded_memory_label(day_diff)
                rendered_preview = _blur_faded_memory_text(clean_preview)
            else:
                flat_preview = clean_preview.replace("\n", " ").strip()
                if "一段聊天：" in clean_preview and len(flat_preview) > 176 and counterpart_excerpt:
                    rendered_preview = f"一段聊天（对方原话）：{counterpart_excerpt}"[:196]
                else:
                    rendered_preview = flat_preview[
                        : (
                            186
                            if "一段聊天：" in clean_preview or is_counterpart_utterance
                            else 165
                            if is_prehistory_item
                            else 136
                            if slice_name == "recent_self_experiences"
                            else 120
                            if slice_name
                            in {
                                "selected_recall",
                                "remembered_material",
                                "automatic_prefetch",
                                "perception",
                            }
                            else 48
                        )
                    ]
            seen_aliases.add(alias)
            shortcuts.append({
                "alias": alias,
                "scopes": scopes,
                "slice": slice_name,
                **({"when_local": when_local} if when_local else {}),
                **({"landmark": True} if is_landmark else {}),
                **({"faded_grain": True} if is_faded else {}),
                **({"counterpart_utterance": True} if is_counterpart_utterance else {}),
                **({"counterpart_excerpt": counterpart_excerpt} if counterpart_excerpt else {}),
                **({"recall_injected": True} if item.get("recall_injected") is True else {}),
                **({"day_diff": day_diff} if isinstance(day_diff, int) else {}),
                **(
                    {
                        "shared_in_chat": True,
                        "previously_shared_claim": disclosed_claim["claim_text"][:60],
                    }
                    if disclosed_claim is not None
                    else {
                        "shared_in_chat": False,
                        "counterpart_prior_knowledge": "never_mentioned_in_any_prior_chat",
                    }
                    if unshared_flag
                    else {}
                ),
                "preview": rendered_preview,
            })
    bio_coords = boundaries.get("biographical_coordinate_authority")
    if isinstance(bio_coords, list):
        for coord in bio_coords:
            if not isinstance(coord, dict):
                continue
            raw_ref = coord.get("source_ref")
            alias = (
                raw_ref
                if isinstance(raw_ref, str) and raw_ref in alias_to_scopes
                else (ref_to_alias.get(raw_ref) if isinstance(raw_ref, str) else None)
            )
            scopes = alias_to_scopes.get(alias or "", []) if alias else []
            val = coord.get("value")
            if not alias or not scopes or alias in seen_aliases or not isinstance(val, dict):
                continue
            bio_preview = val.get("context_summary") or val.get("summary")
            if not isinstance(bio_preview, str) or not bio_preview.strip():
                continue
            canonical_bio_ref = alias_to_canonical.get(alias, raw_ref)
            disclosed_bio = _lookup_disclosed_claim(
                (
                    raw_ref,
                    canonical_bio_ref,
                    val.get("coordinate_ref"),
                    val.get("settlement_event_ref"),
                ),
                materials=materials,
                coordinate_summary=bio_preview,
            )
            bio_unshared = disclosed_bio is None and (
                val.get("shared_in_chat") is False
                or (
                    val.get("shared_in_chat") is None
                    and _is_unshared_in_companion_dialogue(bio_preview, companion_texts)
                )
            )
            seen_aliases.add(alias)
            shortcuts.append({
                "alias": alias,
                "scopes": scopes,
                "slice": "biographical_context",
                **(
                    {
                        "shared_in_chat": True,
                        "previously_shared_claim": disclosed_bio["claim_text"][:60],
                    }
                    if disclosed_bio is not None
                    else {
                        "shared_in_chat": False,
                        "counterpart_prior_knowledge": "never_mentioned_in_any_prior_chat",
                    }
                    if bio_unshared
                    else {}
                ),
                "preview": bio_preview.replace("\n", " ").strip()[:72],
            })
    recalled_boost_refs = _collect_recalled_boost_refs(materials)
    if recalled_boost_refs:
        boosted_aliases = {
            ref_to_alias.get(r, r)
            for r in recalled_boost_refs
            if isinstance(r, str)
        }
        front_shortcuts = [s for s in shortcuts if s.get("alias") in boosted_aliases or s.get("slice") == "selected_recall"]
        other_shortcuts = [s for s in shortcuts if s not in front_shortcuts]
        shortcuts = front_shortcuts + other_shortcuts
    return shortcuts
def _faded_memory_label(day_diff: int) -> str:
    if day_diff <= 30:
        return "半个多月前的大概印象"
    if day_diff <= 60:
        return "个把月前的模糊印象"
    return "好久以前的模糊印象"
def _blur_faded_memory_text(raw: str) -> str:
    clean = raw.replace("\n", " ").strip()
    if clean.startswith("一段聊天："):
        clean = clean.removeprefix("一段聊天：").strip()
    import re
    clean = re.sub(r"\[\d{2}-\d{2}\s+\d{2}:\d{2}\]\s*", "", clean)
    if len(clean) > 26:
        return f"{clean[:26].rstrip('，、。；; ')}…（久远模糊印象，需 recall 细想）"
    return f"{clean}（久远模糊印象，需 recall 细想）"
def _is_faded_ordinary_memory(
    item: Mapping[str, object],
    *,
    day_diff: int | None,
    slice_name: str,
    is_landmark: bool,
    is_prehistory_item: bool,
    boost_refs: set[str],
    canonical_ref: str = "",
) -> bool:
    if day_diff is None or day_diff <= 14:
        return False
    if slice_name in {"selected_recall", "relevant_facts", "biographical_context"}:
        return False
    if is_landmark or is_prehistory_item:
        return False
    rc = item.get("recall_count")
    if isinstance(rc, int) and not isinstance(rc, bool) and rc > 0:
        return False
    src_ref = str(item.get("source_ref") or item.get("influence_id") or "")
    if (src_ref and src_ref in boost_refs) or (canonical_ref and canonical_ref in boost_refs):
        return False
    return True
def _apply_faded_grain_to_prefetch_materials(
    materials: dict[str, object],
    *,
    logical_time: object = None,
) -> None:
    now_dt = _recorded_second(logical_time)
    if now_dt is None:
        return
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date()
    boost_refs = _collect_recalled_boost_refs(materials)
    for slice_name, container in (
        (
            "automatic_prefetch",
            (materials.get("automatic_prefetch") or {}).get("items")
            if isinstance(materials.get("automatic_prefetch"), dict)
            else None,
        ),
        (
            "remembered_material",
            materials.get("remembered_material")
            if isinstance(materials.get("remembered_material"), list)
            else None,
        ),
    ):
        if not isinstance(container, list):
            continue
        for item in container:
            if not isinstance(item, dict):
                continue
            raw_ts = (
                item.get("occurred_to")
                or item.get("occurred_from")
                or item.get("occurred_at")
                or item.get("settled_at")
            )
            item_dt = _recorded_second(raw_ts)
            if item_dt is None:
                continue
            day_diff = (now_local_date - item_dt.astimezone(_DEFAULT_LOCAL_TZ).date()).days
            ref_str = str(item.get("source_ref") or item.get("influence_id") or "")
            is_prehistory_item = (
                "prehistory-record:" in ref_str
                or "prehistory-story:" in ref_str
                or isinstance(item.get("prehistory"), dict)
            )
            is_landmark = (
                isinstance(item.get("importance_bp"), int)
                and not isinstance(item.get("importance_bp"), bool)
                and item["importance_bp"] >= 7000
            ) or (
                isinstance(item.get("salience_bp"), int)
                and not isinstance(item.get("salience_bp"), bool)
                and item["salience_bp"] >= 7000
            )
            if _is_faded_ordinary_memory(
                item,
                day_diff=day_diff,
                slice_name=slice_name,
                is_landmark=is_landmark,
                is_prehistory_item=is_prehistory_item,
                boost_refs=boost_refs,
            ):
                item["faded_grain"] = True
                item["approximate_when"] = _faded_memory_label(day_diff)
                item.pop("occurred_from", None)
                item.pop("occurred_to", None)
                item.pop("occurred_at", None)
                if isinstance(item.get("text"), str) and item["text"].strip():
                    item["text"] = _blur_faded_memory_text(item["text"])
                if isinstance(item.get("source_excerpt"), str) and item["source_excerpt"].strip():
                    item["source_excerpt"] = _blur_faded_memory_text(item["source_excerpt"])
def _collect_recalled_boost_refs(materials: Mapping[str, object]) -> set[str]:
    boost_refs: set[str] = set()
    sel = materials.get("selected_recall")
    sel_items = sel.get("items") if isinstance(sel, Mapping) and isinstance(sel.get("items"), list) else ()
    for item in sel_items:
        if isinstance(item, Mapping):
            ref = item.get("source_ref") or item.get("document_id")
            if isinstance(ref, str) and ref:
                boost_refs.add(ref)
    for slice_key in ("automatic_prefetch", "remembered_material", "recent_self_experiences"):
        raw_slice = materials.get(slice_key)
        items = (
            raw_slice.get("items")
            if isinstance(raw_slice, Mapping) and isinstance(raw_slice.get("items"), list)
            else raw_slice
            if isinstance(raw_slice, list)
            else ()
        )
        for item in items:
            if isinstance(item, Mapping):
                rc = item.get("recall_count")
                ref = item.get("source_ref") or item.get("influence_id")
                if isinstance(rc, int) and rc > 0 and isinstance(ref, str) and ref:
                    boost_refs.add(ref)
    cur_app = materials.get("appraisals")
    if isinstance(cur_app, list):
        for app in cur_app[-3:]:
            if isinstance(app, Mapping) and isinstance(app.get("evidence_refs"), list):
                for ev in app["evidence_refs"]:
                    if isinstance(ev, str) and ev:
                        boost_refs.add(ev)
    return boost_refs
def _build_memory_tree_index(
    materials: Mapping[str, object],
    shortcuts: Sequence[Mapping[str, object]],
    *,
    boundaries: object = None,
    logical_time: object = None,
) -> dict[str, list[str]]:
    entries: list[Mapping[str, object]] = list(shortcuts)
    if not entries:
        for slice_name, raw_slice in (
            ("selected_recall", materials.get("selected_recall")),
            ("recent_self_experiences", materials.get("recent_self_experiences")),
            ("automatic_prefetch", materials.get("automatic_prefetch")),
        ):
            items = (
                raw_slice.get("items")
                if isinstance(raw_slice, Mapping) and isinstance(raw_slice.get("items"), list)
                else raw_slice
                if isinstance(raw_slice, list)
                else ()
            )
            for idx, item in enumerate(items):
                if not isinstance(item, Mapping):
                    continue
                alias = str(item.get("source_ref") or item.get("influence_id") or f"{slice_name}:{idx}").strip()
                preview = str(item.get("text") or item.get("what_happened") or item.get("summary") or "").replace("\n", " ").strip()
                if alias and preview:
                    entries.append({"alias": alias, "slice": slice_name, "preview": preview})
    if not entries:
        return {}
    recalled_boost_refs = _collect_recalled_boost_refs(materials)
    aliases_map = boundaries.get("source_ref_aliases") if isinstance(boundaries, Mapping) else None
    ref_to_alias = (
        {canonical: alias for alias, canonical in aliases_map.items() if isinstance(alias, str) and isinstance(canonical, str)}
        if isinstance(aliases_map, Mapping)
        else {}
    )
    boosted_aliases = {ref_to_alias.get(r, r) for r in recalled_boost_refs} | recalled_boost_refs
    layer_1_front: list[str] = []
    layer_2_recent: list[str] = []
    layer_3_deep: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("alias") or "").strip()
        preview = str(entry.get("preview") or "").strip()
        if not alias or not preview:
            continue
        title = preview[:28] + ("…" if len(preview) > 28 else "")
        when_local = str(entry.get("when_local") or "")
        is_faded_entry = bool(entry.get("faded_grain"))
        time_tag = ""
        if is_faded_entry:
            time_tag = "模糊印象"
        elif when_local.startswith("今天"):
            time_tag = "今天"
        elif when_local.startswith("昨天"):
            time_tag = "昨天"
        elif "天前" in when_local:
            time_tag = when_local.split("(", 1)[0]
        node_label = f"[{alias}] {f'({time_tag}) ' if time_tag else ''}{title}"
        slice_name = str(entry.get("slice") or "")
        is_landmark = bool(entry.get("landmark"))
        if is_faded_entry:
            if len(layer_3_deep) < 6:
                layer_3_deep.append(node_label)
        elif (
            slice_name == "selected_recall"
            or is_landmark
            or alias in boosted_aliases
            or time_tag == "今天"
            or slice_name in {"perception", "recent_self_experiences"}
        ):
            if len(layer_1_front) < 6:
                layer_1_front.append(node_label)
        elif time_tag == "昨天" or (
            time_tag.endswith("天前")
            and time_tag.removesuffix("天前").isdigit()
            and int(time_tag.removesuffix("天前")) <= 7
        ):
            if len(layer_2_recent) < 6:
                layer_2_recent.append(node_label)
        else:
            if len(layer_3_deep) < 6:
                layer_3_deep.append(node_label)
    tree: dict[str, list[str]] = {}
    if layer_1_front:
        tree["layer_1_front"] = layer_1_front
    if layer_2_recent:
        tree["layer_2_recent"] = layer_2_recent
    if layer_3_deep:
        tree["layer_3_deep"] = layer_3_deep
    return tree
def _build_core_life_atlas(
    materials: Mapping[str, object],
    shortcuts: Sequence[Mapping[str, object]],
    *,
    boundaries: object = None,
    logical_time: object = None,
    preserved_rel_authored_signals: Sequence[object] = (),
) -> dict[str, list[str]]:
    _ = logical_time
    from .contracts import (
        _extract_concrete_story_anchors,
        _find_chat_to_life_origin,
        _instant,
        _material_entries,
    )
    aliases_map = boundaries.get("source_ref_aliases") if isinstance(boundaries, Mapping) else None
    alias_to_canonical = (
        {
            alias: canonical
            for alias, canonical in aliases_map.items()
            if isinstance(alias, str) and isinstance(canonical, str)
        }
        if isinstance(aliases_map, Mapping)
        else {}
    )
    exp_by_ref: dict[str, Mapping[str, object]] = {}
    for slice_k in ("recent_self_experiences", "perception"):
        for exp in _material_entries(materials, slice_k):
            if isinstance(exp, Mapping):
                for k in ("source_ref", "experience_id", "influence_id"):
                    eref = str(exp.get(k) or "").strip()
                    if eref:
                        exp_by_ref[eref] = exp
    shareable_photo_refs: set[str] = set()
    shareable_photo_anchors: list[set[str]] = []
    album = materials.get("moments_i_can_share")
    album_items = (
        album.get("items")
        if isinstance(album, Mapping) and isinstance(album.get("items"), list)
        else ()
    )
    for m_item in album_items:
        if not isinstance(m_item, Mapping):
            continue
        if m_item.get("photo_in_hand") is not True or m_item.get("hold_reason"):
            continue
        m_ref = str(m_item.get("source_ref") or "").strip()
        if m_ref:
            shareable_photo_refs.add(m_ref)
        m_what = str(m_item.get("what_happened") or "").strip()
        if m_what:
            m_anc = _extract_concrete_story_anchors(m_what)
            if m_anc:
                shareable_photo_anchors.append(m_anc)
    fact_by_ref: dict[str, Mapping[str, object]] = {}
    for fact in _material_entries(materials, "relevant_facts"):
        if isinstance(fact, Mapping) and fact.get("privacy_class") != "withhold":
            for fk in ("source_ref", "fact_id"):
                fref = str(fact.get(fk) or "").strip()
                if fref:
                    fact_by_ref[fref] = fact
    prehistory_records: list[dict[str, object]] = []
    active_exp_records: list[dict[str, object]] = []
    shared_interaction_records: list[dict[str, object]] = []
    counterpart_prior_claims_ranked: list[tuple[int, int, int, str]] = []
    shared_milestones: list[str] = []
    for sc in shortcuts:
        if not isinstance(sc, Mapping):
            continue
        alias = str(sc.get("alias") or "").strip()
        preview = _strip_memory_boilerplate_prefix(str(sc.get("preview") or "").strip())
        slice_name = str(sc.get("slice") or "")
        scopes = sc.get("scopes") if isinstance(sc.get("scopes"), list) else []
        if not alias or not preview:
            continue
        canonical = alias_to_canonical.get(alias, "")
        shared_flag = sc.get("shared_in_chat")
        share_tag = (
            "[未聊过]"
            if shared_flag is False
            else "[已聊过]"
            if shared_flag is True
            else ""
        )
        is_prehistory = (
            "prehistory-record:" in canonical
            or "prehistory-record:" in alias
            or (
                slice_name in {"automatic_prefetch", "remembered_material", "selected_recall"}
                and "past_world" in scopes
                and "shared_history" not in scopes
                and not canonical.startswith(("experience:", "life-influence:", "dialogue"))
            )
        )
        if is_prehistory:
            pre_preview = _strip_memory_boilerplate_prefix(
                preview,
                first_person_prehistory=True,
            )
            if pre_preview and not pre_preview.startswith("["):
                m_ym = re.search(r"(\d{4}-\d{2})", str(sc.get("when_local") or ""))
                if m_ym:
                    pre_preview = f"[{m_ym.group(1)}] {pre_preview}"
            prehistory_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "share_tag": share_tag,
                    "shared_flag": shared_flag,
                    "preview": pre_preview[:160],
                    "anchors": _extract_concrete_story_anchors(pre_preview),
                }
            )
        elif slice_name in {"recent_self_experiences", "biographical_context", "perception"}:
            raw_exp = exp_by_ref.get(canonical, {})
            extra_txt = ""
            is_env_schedule_only = preview.startswith(("嘉兴家里书店经营季安排", "华东师大校园学期日常安排"))
            if isinstance(raw_exp, Mapping):
                content_map = raw_exp.get("content") if isinstance(raw_exp.get("content"), Mapping) else {}
                wc_map = content_map.get("world_consequence") if isinstance(content_map.get("world_consequence"), Mapping) else {}
                if wc_map.get("objective_schedule_scope") == "world_environment_only" and not wc_map.get("authorized_attempt_result") and not content_map.get("character_response"):
                    is_env_schedule_only = True
                io_map = wc_map.get("intention_outcome") if isinstance(wc_map.get("intention_outcome"), Mapping) else {}
                cr_map = content_map.get("character_response") if isinstance(content_map.get("character_response"), Mapping) else {}
                extra_txt = " ".join(
                    str(v)
                    for v in (
                        raw_exp.get("intention_summary"),
                        raw_exp.get("trigger_summary"),
                        raw_exp.get("headline"),
                        raw_exp.get("subjective_summary"),
                        io_map.get("intended_text"),
                        cr_map.get("response_text"),
                    )
                    if isinstance(v, str) and v
                )
            if is_env_schedule_only:
                continue
            dedup_exp_key = re.sub(r"\s+", "", preview)[:36]
            if any(re.sub(r"\s+", "", str(existing["preview"]))[:36] == dedup_exp_key for existing in active_exp_records):
                continue
            exp_anc = _extract_concrete_story_anchors(f"{preview} {extra_txt}")
            has_photo = (
                bool(canonical and canonical in shareable_photo_refs)
                or any(len(exp_anc & p_anc) >= 2 for p_anc in shareable_photo_anchors)
            )
            photo_badge = "[手头有照可发]" if has_photo else ""
            browsed_badge = "[冲浪动态]" if slice_name == "perception" else ""
            active_exp_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "share_tag": f"{share_tag}{browsed_badge}{photo_badge}",
                    "shared_flag": shared_flag,
                    "preview": preview[:140],
                    "anchors": exp_anc,
                    "raw_exp": raw_exp,
                }
            )
        elif (
            slice_name == "relevant_facts"
            or "shared_history" in scopes
            or canonical.startswith("dialogue")
            or sc.get("counterpart_utterance") is True
        ):
            shared_interaction_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "preview": preview[:130],
                    "anchors": _extract_concrete_story_anchors(preview),
                }
            )
            raw_fact = fact_by_ref.get(canonical, {})
            subj_ref = str(raw_fact.get("subject_ref") or "").strip()
            is_counterpart_claim = (
                sc.get("counterpart_utterance") is True
                or (slice_name == "relevant_facts" and (subj_ref.startswith("user:") or subj_ref == "counterpart"))
                or (
                    "他：" in preview
                    and (
                        canonical.startswith(("dialogue", "event:observation:", "event:dialogue:"))
                        or slice_name in {"automatic_prefetch", "remembered_material", "selected_recall"}
                    )
                )
            )
            if is_counterpart_claim:
                raw_when = str(sc.get("when_local") or "").strip()
                when_tag = ""
                if raw_when:
                    short_when = raw_when.split("记录", 1)[0].split("，", 1)[0].strip()
                    if short_when:
                        when_tag = f"[{short_when}]"
                claim_body = str(sc.get("counterpart_excerpt") or _extract_dialogue_counterpart_excerpt(preview) or preview).strip()
                claim_line = f"[{alias}]{when_tag} {claim_body[:165]}"
                is_active_turn_recall = (
                    slice_name in {"automatic_prefetch", "selected_recall"}
                    or sc.get("recall_injected") is True
                )
                sc_days = sc.get("day_diff") if isinstance(sc.get("day_diff"), int) else 999
                claim_tier = (
                    0
                    if is_active_turn_recall and ("天前" in when_tag or "昨天" in when_tag)
                    else 1
                    if is_active_turn_recall
                    else 2
                )
                counterpart_prior_claims_ranked.append(
                    (claim_tier, sc_days, len(counterpart_prior_claims_ranked), claim_line)
                )
    prehistory_unshared: list[str] = []
    prehistory_shared: list[str] = []
    used_pre_idx: set[int] = set()
    for i, rec in enumerate(prehistory_records):
        if i in used_pre_idx:
            continue
        chain = [rec]
        used_pre_idx.add(i)
        for j in range(i + 1, len(prehistory_records)):
            if j in used_pre_idx:
                continue
            cand = prehistory_records[j]
            last_anchors = chain[-1]["anchors"]
            cand_anchors = cand["anchors"]
            if isinstance(last_anchors, set) and isinstance(cand_anchors, set) and len(last_anchors & cand_anchors) >= 2:
                chain.append(cand)
                used_pre_idx.add(j)
                if len(chain) >= 2:
                    break
        if len(chain) >= 2:
            chain_aliases = " ➔ ".join(str(c["alias"]) for c in chain)
            chain_body = " ➔ 后续".join(
                f"[{c['alias']}]{c['share_tag']} {str(c['preview'])[:115]}"
                for c in chain
            )
            line = f"[{chain_aliases}][前史因果链] {chain_body}"
            if any(c["shared_flag"] is not True for c in chain):
                prehistory_unshared.append(line)
            else:
                prehistory_shared.append(line)
        else:
            line = f"[{rec['alias']}]{rec['share_tag']} {rec['preview']}"
            if rec["shared_flag"] is True:
                if line not in prehistory_shared:
                    prehistory_shared.append(line)
            else:
                if line not in prehistory_unshared:
                    prehistory_unshared.append(line)
    raw_rel_mat = materials.get("relationship")
    rel_entries = (
        [raw_rel_mat]
        if isinstance(raw_rel_mat, Mapping) and "items" not in raw_rel_mat
        else _material_entries(materials, "relationship")
    )
    rel_sig_str = ""
    rel_rationale_str = ""
    _stage_labels = {
        "acquaintance": "初识",
        "friend": "普通朋友",
        "close_friend": "熟稔好友",
        "ambiguous": "心照不宣的暧昧",
        "lover": "恋人",
    }
    for rel in rel_entries[:1]:
        if not isinstance(rel, Mapping) or rel.get("privacy_class") == "withhold":
            continue
        stage = str(rel.get("stage") or "").strip()
        raw_sigs = rel.get("recent_authored_signals") or preserved_rel_authored_signals
        if isinstance(raw_sigs, (list, tuple)):
            for sig in raw_sigs[:1]:
                if isinstance(sig, Mapping):
                    if isinstance(sig.get("signal_code"), str):
                        rel_sig_str = sig["signal_code"].strip()[:80]
                    if isinstance(sig.get("rationale_code"), str):
                        rel_rationale_str = sig["rationale_code"].strip()[:65]
        raw_lm = materials.get("lived_moment")
        lm_str = (
            raw_lm
            if isinstance(raw_lm, str)
            else str(raw_lm.get("current_moment") or "")
            if isinstance(raw_lm, Mapping)
            else ""
        )
        if not rel_sig_str and lm_str:
            marker = "我最近对我们关系的定性与感受："
            if marker in lm_str:
                rel_sig_str = lm_str.split(marker, 1)[1].split("｜", 1)[0].split("。", 1)[0].split("；", 1)[0].strip()[:80]
        rel_tail = (
            f"{rel_rationale_str} ➔ {rel_sig_str}"
            if rel_rationale_str and rel_sig_str and rel_rationale_str != rel_sig_str
            else rel_sig_str
        )
        rel_vars = rel.get("variables") if isinstance(rel.get("variables"), Mapping) else {}
        c_bp = rel_vars.get("closeness_bp")
        t_bp = rel_vars.get("trust_bp")
        m_bp = rel_vars.get("mutuality_bp")
        r_bp = rel_vars.get("respect_bp")
        stage_label = _stage_labels.get(stage, stage) if stage else ""
        coord_tag = ""
        if (
            isinstance(c_bp, int)
            and not isinstance(c_bp, bool)
            and isinstance(m_bp, int)
            and not isinstance(m_bp, bool)
        ):
            t_disp = t_bp if isinstance(t_bp, int) and not isinstance(t_bp, bool) else c_bp
            c_word = "颇为熟稔" if c_bp >= 5500 else "日渐熟络" if c_bp >= 2500 else "平时自然相处" if c_bp >= 1200 else "初识客气"
            t_word = "交底信任深" if t_disp >= 5500 else "基本信任" if t_disp >= 2500 else "还在慢慢加深了解" if t_disp >= 1000 else "信任尚浅"
            m_word = (
                "双向投入对等"
                if m_bp >= 4500 and c_bp - m_bp < 1000
                else "双向投入基本均衡"
                if m_bp >= 2500 and c_bp - m_bp < 800
                else "双向对等偏低、热络与交底尚不对等"
            )
            r_word = (
                "、彼此尊重稳固"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool) and r_bp >= 4500
                else "、分寸尊重尚可"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool) and r_bp >= 1500
                else "、边界尊重偏弱"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool)
                else ""
            )
            st_disp = f"公开阶段={stage_label}，" if stage_label else ""
            coord_tag = f"（{st_disp}体感底色：{c_word}、{t_word}、{m_word}{r_word}）"
        rel_line = rel_tail or stage_label
        if rel_line or coord_tag:
            shared_milestones.insert(0, f"[关系底色] {rel_line}{coord_tag}".strip())
    understandings = _material_entries(materials, "memory_understandings")
    rel_understandings: list[tuple[str, str]] = []
    self_understandings: list[tuple[str, str]] = []
    _rel_facets = {
        "subjective_relationship",
        "emotional_continuity",
        "expression_stance",
        "relational_habit",
        "open_curiosity",
        "counterpart_portrait",
        "prospective_concern",
        "shared_callback",
    }
    for mu in understandings:
        if not isinstance(mu, Mapping) or mu.get("status") not in {None, "active"}:
            continue
        facet = str(mu.get("facet") or "").strip()
        summary = str(mu.get("summary") or "").replace("\n", " ").strip()
        if not summary:
            continue
        if facet in {"counterpart_portrait", "prospective_concern"} or facet.startswith(("counterpart", "prospective")):
            tag_lbl = "记挂他近况" if ("prospective" in facet) else "平时对他的了解"
            c_line = f"[{tag_lbl}] {summary[:120]}"
            counterpart_prior_claims_ranked.append(
                (3, 999, len(counterpart_prior_claims_ranked), c_line)
            )
        is_npc_only_topic = (
            any(npc in summary for npc in ("林晚", "周叙", "周雨微", "范予安"))
            and not any(tok in summary for tok in ("他", "Geoff", "我们", "聊天"))
        )
        if not is_npc_only_topic and (
            facet in _rel_facets
            or facet.startswith(("counterpart", "prospective", "shared", "relationship", "relational", "curiosity"))
        ):
            rel_understandings.append((facet, summary))
        else:
            self_understandings.append((facet, summary))
    shared_photos = _material_entries(materials, "photos_i_shared")
    shared_photo_note = ""
    for ph in shared_photos[:1]:
        if isinstance(ph, Mapping) and ph.get("privacy_class") != "withhold":
            ph_sum = str(
                ph.get("about")
                or ph.get("caption")
                or ph.get("summary")
                or ph.get("scene_note")
                or ph.get("line")
                or ""
            ).strip()
            if ph_sum:
                spoke_tag = (
                    "，他已回"
                    if ph.get("he_spoke_after") is True
                    else "，他尚未回这张"
                    if ph.get("he_spoke_after") is False
                    else ""
                )
                shared_photo_note = f"曾发过照片「{ph_sum[:32]}」{spoke_tag}"
    if shared_interaction_records and (rel_understandings or rel_sig_str):
        first_inter = shared_interaction_records[0]
        inter_seg = f"[{first_inter['alias']}] {str(first_inter['preview'])[:72]}"
        if shared_photo_note:
            inter_seg = f"{inter_seg}（{shared_photo_note}）"
        reflection_seg = (
            f"沉淀体会：{rel_understandings[0][1][:65]}"
            if rel_understandings
            else f"关系心意：{rel_sig_str[:65]}"
        )
        status_seg = f"当下定位：{rel_sig_str[:50]}" if rel_understandings and rel_sig_str else ""
        chain_segs = [inter_seg, reflection_seg]
        if status_seg:
            chain_segs.append(status_seg)
        shared_milestones.append("[共同经历与关系因果链] " + " ➔ ".join(chain_segs))
        remaining_interactions = shared_interaction_records[1:]
        remaining_rel_understandings = rel_understandings[1:] if rel_understandings else []
    else:
        remaining_interactions = shared_interaction_records
        remaining_rel_understandings = rel_understandings
    for rec in remaining_interactions:
        line = f"[{rec['alias']}] {rec['preview']}"
        if line not in shared_milestones and len(shared_milestones) < 5:
            shared_milestones.append(line)
    for facet, summary in remaining_rel_understandings:
        if len(shared_milestones) < 5:
            shared_milestones.append(f"[长期体会:{facet}] {summary[:115]}")
    active_arcs_unshared: list[str] = []
    active_arcs_shared: list[str] = []
    used_exp_idx: set[int] = set()
    for i, rec in enumerate(active_exp_records):
        if i in used_exp_idx:
            continue
        chain = [rec]
        used_exp_idx.add(i)
        raw_i = rec.get("raw_exp") if isinstance(rec.get("raw_exp"), Mapping) else {}
        for j in range(i + 1, len(active_exp_records)):
            if j in used_exp_idx:
                continue
            cand = active_exp_records[j]
            raw_j = cand.get("raw_exp") if isinstance(cand.get("raw_exp"), Mapping) else {}
            linked = False
            if raw_i and raw_j:
                p_i = str(raw_i.get("plan_id") or "").strip()
                p_j = str(raw_j.get("plan_id") or "").strip()
                if p_i and p_i == p_j:
                    linked = True
                nav_i = raw_i.get("story_navigation") if isinstance(raw_i.get("story_navigation"), Mapping) else {}
                nav_j = raw_j.get("story_navigation") if isinstance(raw_j.get("story_navigation"), Mapping) else {}
                refs_i = {
                    str(v).strip()
                    for k in ("experience_id", "source_ref", "plan_id")
                    if (v := raw_i.get(k))
                }
                refs_j = {
                    str(v).strip()
                    for k in ("experience_id", "source_ref", "plan_id")
                    if (v := raw_j.get(k))
                }
                nav_refs_i = {
                    str(v).strip()
                    for k in ("OriginRef", "FollowUpRef", "ThreadClusterRef", "origin_ref", "follow_up_ref", "thread_cluster_ref")
                    if (v := nav_i.get(k))
                }
                nav_refs_j = {
                    str(v).strip()
                    for k in ("OriginRef", "FollowUpRef", "ThreadClusterRef", "origin_ref", "follow_up_ref", "thread_cluster_ref")
                    if (v := nav_j.get(k))
                }
                if (refs_i & nav_refs_j) or (refs_j & nav_refs_i) or (nav_refs_i and (nav_refs_i & nav_refs_j)):
                    linked = True
            if not linked:
                a_i = rec.get("anchors")
                a_j = cand.get("anchors")
                if isinstance(a_i, set) and isinstance(a_j, set) and len(a_i & a_j) >= 2:
                    linked = True
            if linked:
                chain.append(cand)
                used_exp_idx.add(j)
                raw_i = raw_j
                if len(chain) >= 3:
                    break
        if len(chain) >= 2:
            chain.sort(
                key=lambda c: (
                    _instant(c["raw_exp"].get("occurred_at") or c["raw_exp"].get("settled_at")).timestamp()
                    if isinstance(c.get("raw_exp"), Mapping)
                    and _instant(c["raw_exp"].get("occurred_at") or c["raw_exp"].get("settled_at")) is not None
                    else 0.0
                )
            )
            first_raw = chain[0].get("raw_exp") if isinstance(chain[0].get("raw_exp"), Mapping) else {}
            origin_tag = (
                _find_chat_to_life_origin(
                    first_raw,
                    cause_raw=str(first_raw.get("intention_summary") or first_raw.get("trigger_summary") or ""),
                    scene_raw=str(first_raw.get("what_happened") or first_raw.get("summary") or chain[0].get("preview") or ""),
                    occ_at=_instant(first_raw.get("occurred_at") or first_raw.get("settled_at")),
                    materials=materials,
                )
                if first_raw
                else ""
            )
            origin_prefix = f"{origin_tag} " if origin_tag else ""
            chain_aliases = " ➔ ".join(str(c["alias"]) for c in chain)
            chain_body = " ➔ 紧接着后续".join(
                f"[{c['alias']}]{c['share_tag']} {str(c['preview'])[:88]}"
                for c in chain
            )
            union_anchors: set[str] = set()
            for c in chain:
                if isinstance(c.get("anchors"), set):
                    union_anchors |= c["anchors"]
            pre_echo = [
                str(pr["alias"])
                for pr in prehistory_records
                if isinstance(pr.get("anchors"), set) and len(union_anchors & pr["anchors"]) >= 2
            ]
            echo_suffix = f"｜勾起前史：[{', '.join(pre_echo[:2])}]" if pre_echo else ""
            line = f"[{chain_aliases}][近期经历因果链] {origin_prefix}{chain_body}{echo_suffix}"
            if any(c["shared_flag"] is not True for c in chain):
                active_arcs_unshared.append(line)
            else:
                active_arcs_shared.append(line)
        else:
            raw_single = rec.get("raw_exp") if isinstance(rec.get("raw_exp"), Mapping) else {}
            origin_tag = (
                _find_chat_to_life_origin(
                    raw_single,
                    cause_raw=str(raw_single.get("intention_summary") or raw_single.get("trigger_summary") or ""),
                    scene_raw=str(raw_single.get("what_happened") or raw_single.get("summary") or rec.get("preview") or ""),
                    occ_at=_instant(raw_single.get("occurred_at") or raw_single.get("settled_at")),
                    materials=materials,
                )
                if raw_single
                else ""
            )
            origin_prefix = f"{origin_tag} " if origin_tag else ""
            rec_anchors = rec.get("anchors") if isinstance(rec.get("anchors"), set) else set()
            pre_echo = [
                str(pr["alias"])
                for pr in prehistory_records
                if isinstance(pr.get("anchors"), set) and len(rec_anchors & pr["anchors"]) >= 2
            ]
            echo_suffix = f"｜勾起前史：[{', '.join(pre_echo[:2])}]" if pre_echo else ""
            line = f"[{rec['alias']}]{rec['share_tag']} {origin_prefix}{rec['preview']}{echo_suffix}"
            if rec["shared_flag"] is True:
                if line not in active_arcs_shared:
                    active_arcs_shared.append(line)
            else:
                if line not in active_arcs_unshared:
                    active_arcs_unshared.append(line)
    raw_bio = materials.get("biographical_context")
    bio_entry = (
        raw_bio[0]
        if isinstance(raw_bio, list) and raw_bio and isinstance(raw_bio[0], Mapping)
        else raw_bio
        if isinstance(raw_bio, Mapping)
        else None
    )
    if isinstance(bio_entry, Mapping) and bio_entry.get("privacy_class") != "withhold":
        for barc in bio_entry.get("active_life_arcs") or ():
            if not isinstance(barc, Mapping) or barc.get("privacy_class") == "withhold":
                continue
            bsum = str(barc.get("context_summary") or barc.get("summary") or "").replace("\n", " ").strip()
            if bsum and len(active_arcs_unshared) < 4:
                sh_tag = "[私下未提过]" if barc.get("shared_in_chat") is False else ""
                bline = f"[身上悬着的处境]{sh_tag} {bsum[:120]}"
                if bline not in active_arcs_unshared:
                    active_arcs_unshared.append(bline)
    for unr in _material_entries(materials, "unresolved"):
        if isinstance(unr, Mapping) and unr.get("privacy_class") != "withhold":
            utxt = str(unr.get("text") or unr.get("summary") or unr.get("topic") or "").replace("\n", " ").strip()
            if utxt and len(active_arcs_unshared) + len(active_arcs_shared) < 6:
                uline = f"[未了心头事] {utxt[:115]}"
                if uline not in active_arcs_unshared and uline not in active_arcs_shared:
                    active_arcs_unshared.append(uline)
    for facet, summary in self_understandings:
        if len(active_arcs_unshared) + len(active_arcs_shared) < 6:
            lbl = "个人审美偏见" if (facet == "personal_taste" or facet.startswith(("personal_taste", "aesthetic", "taste"))) else f"阶段心气:{facet}"
            active_arcs_unshared.append(f"[{lbl}] {summary[:115]}")
    atlas: dict[str, list[str]] = {}
    prehistory_slot = (prehistory_unshared + prehistory_shared)[:4]
    if prehistory_slot:
        atlas["prehistory_story_clusters"] = prehistory_slot
    if shared_milestones:
        atlas["shared_history_and_relationship_milestones"] = shared_milestones[:5]
    arcs_slot = (active_arcs_unshared + active_arcs_shared)[:6]
    if arcs_slot:
        atlas["active_life_arcs_and_recent_clusters"] = arcs_slot
    counterpart_prior_claims: list[str] = []
    seen_claim_prefixes: dict[str, int] = {}
    for _, _, _, c_line in sorted(
        counterpart_prior_claims_ranked, key=lambda item: (item[0], item[1], item[2])
    ):
        body_part = c_line.split("] ", 1)[1].strip() if "] " in c_line else c_line
        dedup_key = re.sub(r"\s+", "", body_part)[:22]
        if dedup_key and dedup_key in seen_claim_prefixes:
            prev_idx = seen_claim_prefixes[dedup_key]
            if len(c_line) > len(counterpart_prior_claims[prev_idx]):
                counterpart_prior_claims[prev_idx] = c_line
            continue
        if c_line not in counterpart_prior_claims:
            if dedup_key:
                seen_claim_prefixes[dedup_key] = len(counterpart_prior_claims)
            counterpart_prior_claims.append(c_line)
            if len(counterpart_prior_claims) >= 5:
                break
    if counterpart_prior_claims:
        atlas["counterpart_recent_claims_and_facts"] = counterpart_prior_claims[:5]
    return atlas
def _build_inner_continuity_narrative(
    materials: Mapping[str, object],
    *,
    core_life_atlas: Mapping[str, list[str]],
) -> str:
    from .contracts import _extract_recent_inner_stream, _material_entries

    segments: list[str] = []
    milestones = core_life_atlas.get("shared_history_and_relationship_milestones") or ()
    if milestones:
        rel_head = re.sub(r"\[S\d+(?:\s*➔\s*S\d+)*\]", "", str(milestones[0])).removeprefix("[关系底色]").strip()
        if rel_head:
            segments.append(f"我和他眼下的相处感受：{rel_head[:95]}")
    imp_memories: list[str] = []
    for imp in _material_entries(materials, "private_impressions"):
        if not isinstance(imp, Mapping) or imp.get("privacy_class") == "withhold":
            continue
        refl = str(imp.get("reflection_summary") or imp.get("summary") or "").strip()
        if refl and len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", refl)) < 2:
            imp_memories.append(refl[:85])
            if len(imp_memories) >= 2:
                break
    if imp_memories:
        segments.append("心里记着我们之间的事：" + "｜".join(imp_memories))
    arcs = core_life_atlas.get("active_life_arcs_and_recent_clusters") or ()
    own_arc_bits: list[str] = []
    for arc_item in arcs[:4]:
        arc_clean = re.sub(r"\[[^\]]+\]", "", str(arc_item)).strip()
        if arc_clean and not arc_clean.startswith("临近12点一场短促阵雨"):
            own_arc_bits.append(arc_clean[:95])
    raw_lm = materials.get("lived_moment")
    lm_str = (
        raw_lm
        if isinstance(raw_lm, str)
        else str(raw_lm.get("current_moment") or "")
        if isinstance(raw_lm, Mapping)
        else ""
    )
    if "我最近对身边人" in lm_str:
        npc_sub = lm_str.split("我最近对身边人", 1)[1].split("；", 1)[0].split("。", 1)[0].strip()
        if npc_sub:
            own_arc_bits.append("对身边人动机的揣摩：我最近对身边人" + npc_sub[:95])
    if "近期身上悬着的处境：" in lm_str:
        w_sub = lm_str.split("近期身上悬着的处境：", 1)[1].split("；", 1)[0].split("。", 1)[0].strip()
        if w_sub:
            own_arc_bits.append("身上悬着的处境：" + w_sub[:110])
    if own_arc_bits:
        segments.append("我自己手头正经历的事：" + " ｜ ".join(own_arc_bits[:4]))
    prior_stream = _extract_recent_inner_stream(materials)
    if prior_stream:
        segments.append(
            "前几轮已经转过的念头："
            + " ➔ ".join(prior_stream[-2:])
            + "（以上念头前几轮已想过，本轮 my_state / my_stance 请结合当前新话头切换到还没展开的另一层心事或生活细节，勿重复同一句）"
        )
    if not segments:
        return ""
    return "；".join(segments) + "。"
def _build_attention_spotlight(
    *,
    snapshot: Mapping[str, object] | None,
    result: Mapping[str, object],
    materials: Mapping[str, object],
    shortcuts: list[dict[str, object]],
    core_life_atlas: Mapping[str, list[str]],
) -> dict[str, object] | None:
    snap_cursor = snapshot.get("cursor") if isinstance(snapshot, Mapping) else None
    cursor_token = (
        f"{snap_cursor.get('sequence') or ''}:{snap_cursor.get('logical_time') or ''}".strip(":")
        if isinstance(snap_cursor, Mapping)
        else ""
    )
    snap_id = (
        str(
            snapshot.get("snapshot_id")
            or cursor_token
            or snapshot.get("logical_time")
            or snapshot.get("world_id")
            or ""
        ).strip()
        if isinstance(snapshot, Mapping)
        else ""
    )
    req = result.get("request")
    cur_msg = result.get("current_trigger_message")
    trig_ref = (
        str(
            req.get("trigger_ref")
            or req.get("call_id")
            or req.get("pinned_turn_id")
            or req.get("turn_id")
            or ""
        ).strip()
        if isinstance(req, Mapping)
        else ""
    )
    if not trig_ref and isinstance(cur_msg, Mapping):
        trig_ref = str(
            cur_msg.get("event_id")
            or cur_msg.get("message_id")
            or cur_msg.get("text")
            or ""
        ).strip()
    if not snap_id or not trig_ref:
        return None
    from .contracts import _material_entries
    candidates: list[dict[str, str]] = []
    for sc in shortcuts:
        if (
            isinstance(sc, Mapping)
            and sc.get("slice") in {"recent_self_experiences", "biographical_context"}
            and sc.get("shared_in_chat") is False
        ):
            preview = str(sc.get("preview") or "").strip()
            alias = str(sc.get("alias") or "").strip()
            if preview:
                candidates.append(
                    {
                        "focus_kind": "unshared_own_life",
                        "text": f"你自己刚经历/身上正悬着且还没跟对方提过的事：{preview[:110]}",
                        **({"alias": alias} if alias else {}),
                    }
                )
                break
    if not any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        for arc in core_life_atlas.get("active_life_arcs_and_recent_clusters", ()):
            if "未提过" in arc or "未在聊天提过" in arc:
                candidates.append(
                    {
                        "focus_kind": "unshared_own_life",
                        "text": f"你自己近期还没跟对方提过的处境/经历：{arc[:115]}",
                    }
                )
                break
    aliases_map_spot = (
        result.get("expression_hard_boundaries", {}).get("source_ref_aliases")
        if isinstance(result.get("expression_hard_boundaries"), Mapping)
        else None
    )
    alias_to_canon_spot = (
        {
            alias: canonical
            for alias, canonical in aliases_map_spot.items()
            if isinstance(alias, str) and isinstance(canonical, str)
        }
        if isinstance(aliases_map_spot, Mapping)
        else {}
    )
    recalled_own_past_item: dict[str, str] | None = None
    prehistory_clusters_spot = core_life_atlas.get("prehistory_story_clusters") or ()
    top_prehistory_line = str(prehistory_clusters_spot[0]).strip() if prehistory_clusters_spot else ""
    for sc in shortcuts:
        if not isinstance(sc, Mapping):
            continue
        sc_alias = str(sc.get("alias") or "").strip()
        sc_canon = alias_to_canon_spot.get(sc_alias, sc_alias)
        sc_scopes = sc.get("scopes") if isinstance(sc.get("scopes"), list) else []
        if (
            sc.get("slice") in {"automatic_prefetch", "selected_recall"}
            and sc.get("shared_in_chat") is not True
            and (
                sc.get("slice") == "selected_recall"
                or (sc_alias and top_prehistory_line.startswith(f"[{sc_alias}]"))
            )
            and (
                "prehistory-record:" in sc_canon
                or (
                    "past_world" in sc_scopes
                    and "shared_history" not in sc_scopes
                    and not sc_canon.startswith(("experience:", "life-influence:", "dialogue"))
                )
            )
        ):
            preview = _strip_memory_boilerplate_prefix(
                str(sc.get("preview") or "").strip(),
                first_person_prehistory=True,
            )
            if preview:
                recalled_own_past_item = {
                    "focus_kind": "recalled_own_past",
                    "text": f"对方这话让你脑海里顺手闪过自己以前类似的经历：[{sc_alias}] {preview[:115]}",
                    **({"alias": sc_alias} if sc_alias else {}),
                }
                candidates.append(recalled_own_past_item)
                break
    for sc in shortcuts:
        if (
            isinstance(sc, Mapping)
            and sc.get("slice") == "perception"
            and sc.get("shared_in_chat") is not True
        ):
            preview = str(sc.get("preview") or "").strip()
            alias = str(sc.get("alias") or "").strip()
            if preview:
                candidates.append(
                    {
                        "focus_kind": "browsed_tidbit",
                        "text": f"手边刚刷到还没聊起过的闲事：{preview[:110]}",
                        **({"alias": alias} if alias else {}),
                    }
                )
                break
    seen_focus_kinds: set[str] = {c["focus_kind"] for c in candidates}
    for mu in _material_entries(materials, "memory_understandings"):
        if not isinstance(mu, Mapping) or mu.get("status") not in {None, "active"} or mu.get("privacy_class") == "withhold":
            continue
        facet = str(mu.get("facet") or "").strip()
        summary = str(mu.get("summary") or "").strip()
        if not summary:
            continue
        if (facet == "open_curiosity" or facet.startswith("curiosity")) and "open_curiosity" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "open_curiosity",
                    "text": f"心里对对方悬着的好奇/没摸准的事：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("open_curiosity")
        elif (facet == "prospective_concern" or facet.startswith("prospective")) and "prospective_concern" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "prospective_concern",
                    "text": f"心里记挂着对方之前提过的安排/近况：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("prospective_concern")
        elif (facet == "shared_callback" or facet.startswith("shared")) and "shared_callback" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "shared_callback",
                    "text": f"脑海里顺手闪过的你们旧梗/旧话头：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("shared_callback")
        elif (facet == "personal_taste" or facet.startswith(("personal_taste", "aesthetic", "taste"))) and "personal_taste" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "personal_taste",
                    "text": f"平时自己的审美喜好与个人看法：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("personal_taste")
    imp_bits: list[str] = []
    for imp in _material_entries(materials, "private_impressions"):
        if not isinstance(imp, Mapping) or imp.get("privacy_class") == "withhold":
            continue
        refl = str(imp.get("reflection_summary") or imp.get("summary") or "").strip()
        if refl and len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", refl)) < 2:
            imp_bits.append(refl[:95])
            if len(imp_bits) >= 2:
                break
    if imp_bits:
        candidates.append(
            {
                "focus_kind": "private_impression",
                "text": "心里还留着的一点私下心意或念头：" + "｜".join(imp_bits),
            }
        )
    for unr in _material_entries(materials, "unresolved"):
        if isinstance(unr, Mapping) and unr.get("privacy_class") != "withhold":
            u_txt = str(unr.get("text") or unr.get("summary") or unr.get("topic") or "").strip()
            if u_txt:
                candidates.append(
                    {
                        "focus_kind": "unresolved_thread",
                        "text": f"心里悬着还没落地的事：{u_txt[:110]}",
                    }
                )
                break
    affect = materials.get("affect")
    affect_entries: list[object] = []
    if isinstance(affect, Mapping):
        if isinstance(affect.get("stable_entries"), list):
            affect_entries.extend(affect["stable_entries"])
        if isinstance(affect.get("volatile_last_entry"), Mapping):
            affect_entries.append(affect["volatile_last_entry"])
    elif isinstance(affect, list):
        affect_entries.extend(affect)
    _pain_labels = {
        "hurt": "委屈受挫",
        "anger": "窝火烦躁",
        "sadness": "低落难受",
        "resentment": "闷气郁结",
        "anxiety": "悬心焦灼",
        "loneliness": "孤单空落",
    }
    max_affect_bp = 0
    sore_affect_bits: list[str] = []
    sore_reason = ""
    for ae in affect_entries:
        if not isinstance(ae, Mapping) or ae.get("privacy_class") == "withhold":
            continue
        ep_sum = str(ae.get("summary") or ae.get("trigger_summary") or ae.get("cause_summary") or "").strip()
        for comp in ae.get("components") or ():
            if not isinstance(comp, Mapping):
                continue
            ibp = comp.get("intensity_bp")
            dim = str(comp.get("dimension") or "").strip()
            if isinstance(ibp, int) and not isinstance(ibp, bool):
                max_affect_bp = max(max_affect_bp, ibp)
                if dim in _pain_labels and ibp >= 2000:
                    deg = "很重" if ibp >= 6000 else "明显" if ibp >= 3800 else "隐隐"
                    lbl = f"{deg}的{_pain_labels[dim]}"
                    if lbl not in sore_affect_bits:
                        sore_affect_bits.append(lbl)
                    if ep_sum and not sore_reason:
                        sore_reason = ep_sum[:85]
    raw_lm_spot = materials.get("lived_moment")
    lm_spot_str = (
        raw_lm_spot
        if isinstance(raw_lm_spot, str)
        else str(raw_lm_spot.get("current_moment") or "")
        if isinstance(raw_lm_spot, Mapping)
        else ""
    )
    if not sore_reason and "近期身上悬着的处境：" in lm_spot_str:
        sore_reason = (
            lm_spot_str.split("近期身上悬着的处境：", 1)[1]
            .split("。", 1)[0]
            .split("；", 1)[0]
            .strip()[:95]
        )
    if sore_affect_bits or sore_reason:
        sore_desc = (
            f"{'、'.join(sore_affect_bits[:2])}（{sore_reason}）"
            if sore_affect_bits and sore_reason
            else "、".join(sore_affect_bits[:2])
            if sore_affect_bits
            else sore_reason
        )
        if sore_desc:
            candidates.append(
                {
                    "focus_kind": "own_sore_spot",
                    "text": f"你自己身上正带着的一点情绪与处境：{sore_desc[:115]}",
                }
            )
    prior_claims = core_life_atlas.get("counterpart_recent_claims_and_facts") or ()
    if prior_claims and not any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        first_claim = str(prior_claims[0]).strip()
        if first_claim:
            candidates.append(
                {
                    "focus_kind": "counterpart_prior_claim",
                    "text": f"对方此前在聊天或近况里亲口提过的说法/处境：{first_claim[:125]}",
                }
            )
    raw_rel = materials.get("relationship")
    rel_list = (
        [raw_rel]
        if isinstance(raw_rel, Mapping) and "items" not in raw_rel
        else _material_entries(materials, "relationship")
    )
    _spot_stage_labels = {
        "acquaintance": "初识",
        "friend": "普通朋友",
        "close_friend": "熟稔好友",
        "ambiguous": "心照不宣的暧昧",
        "lover": "恋人",
    }
    for rel in rel_list[:1]:
        if not isinstance(rel, Mapping) or rel.get("privacy_class") == "withhold":
            continue
        raw_st = str(rel.get("stage") or "").strip()
        st_clause = f"当前公开阶段为{_spot_stage_labels.get(raw_st, raw_st)}，" if raw_st else ""
        rv = rel.get("variables") if isinstance(rel.get("variables"), Mapping) else {}
        c_bp = rv.get("closeness_bp")
        m_bp = rv.get("mutuality_bp")
        t_bp = rv.get("trust_bp")
        if (
            isinstance(c_bp, int)
            and not isinstance(c_bp, bool)
            and isinstance(m_bp, int)
            and not isinstance(m_bp, bool)
            and ((m_bp < 2500 and c_bp - m_bp >= 400) or (isinstance(t_bp, int) and t_bp < 1500 and c_bp >= 1500))
        ):
            candidates.append(
                {
                    "focus_kind": "relational_asymmetry",
                    "text": f"{st_clause}心里隐约觉得两人目前的投入与交底还不算对等，多少留着一点分寸",
                }
            )
    if not candidates:
        return None
    threshold_bp = 4800
    if max_affect_bp >= 2500:
        threshold_bp += 1200
    if len(candidates) >= 3:
        threshold_bp += 600
    threshold_bp = min(threshold_bp, 6800)
    if any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        threshold_bp = max(threshold_bp, 8500)
    if recalled_own_past_item is not None:
        threshold_bp = max(threshold_bp, 8800)
    digest = hashlib.sha256(f"{snap_id}:{trig_ref}".encode("utf-8")).digest()
    roll_bp = int.from_bytes(digest[:4], "big") % 10000
    if roll_bp >= threshold_bp:
        return None
    chosen = candidates[int.from_bytes(digest[4:8], "big") % len(candidates)]
    life_kinds = {
        "unshared_own_life",
        "recalled_own_past",
        "browsed_tidbit",
        "personal_taste",
        "shared_callback",
    }
    complementary_pool = [
        c
        for c in candidates
        if (c["focus_kind"] in life_kinds) != (chosen["focus_kind"] in life_kinds)
    ]
    side_item: dict[str, str] | None = None
    if recalled_own_past_item is not None and chosen["focus_kind"] != "recalled_own_past":
        side_item = recalled_own_past_item
    elif complementary_pool and (int.from_bytes(digest[8:12], "big") % 10000) < 7200:
        side_item = complementary_pool[
            int.from_bytes(digest[12:16], "big") % len(complementary_pool)
        ]
    spotlight_payload: dict[str, object] = {
        "contract": "stochastic-salience-spotlight.1",
        "focus_kind": chosen["focus_kind"],
        "mind_foreground": chosen["text"],
        **({"citable_alias": chosen["alias"]} if chosen.get("alias") else {}),
    }
    if side_item is not None:
        spotlight_payload["peripheral_material"] = side_item["text"]
        if side_item.get("alias"):
            spotlight_payload["peripheral_citable_alias"] = side_item["alias"]
    spotlight_payload["note"] = (
        "点开手机这一秒，这缕念头或手边闲事正巧在你脑海余光里掠过（仅注意力背景；"
        "是否顺手带出或只留在心里，全由你决定；"
        "S编号仅用于 claims.source_refs，切勿写进聊天 messages）。"
    )
    return spotlight_payload
