from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import re
from pydantic import Field

from .batch_invariants import self_expression_aftermath_trigger_identity
from .event_identity import domain_idempotency_key
from .homeostatic_tension import _decayed_component_intensity_bp
from .ledger import LedgerPort
from .schema_core import FrozenModel
from .schemas import TriggerProcess, WorldEvent

SELF_EXPRESSION_AFTERMATH_VERSION = "self-expression-aftermath.1"
DEFAULT_AFTERMATH_MIN_DELAY_SECONDS = 25
DEFAULT_AFTERMATH_MAX_WINDOW_SECONDS = 600
DEFAULT_AFTERMATH_COOLDOWN_SECONDS = 1_800
DEFAULT_HIGH_AFFECT_THRESHOLD_BP = 3_000
QQ_RECALL_WINDOW_SECONDS = 120

_VISIBLE_MESSAGE_ACTION_KINDS = frozenset({"reply", "followup", "proactive_message"})
_DELIVERED_STATES = frozenset({"delivered", "provider_accepted"})
_HIGH_STAKE_THREAD_KINDS = frozenset({"conflict", "repair", "misunderstanding"})
_HIGH_STAKE_PROPOSAL_CHANGE_KINDS = frozenset(
    {"affect_transition", "relationship_signal", "relationship_commitment"}
)
_AFTERMATH_LOOP_MARKERS = (
    "self_expression_aftermath",
    "self-expression-aftermath",
)
_RECALL_CQ_RE = re.compile(r"\[CQ:recall,[^\]]*id=([^,\]]+)")

SELF_EXPRESSION_AFTERMATH_CONTEXT_NOTE = (
    "This opportunity concerns the companion's own just-delivered message at the CURRENT "
    "World time, before the counterpart has replied. The delivery receipt is her own "
    "recent outbound anchor, not new feedback from the counterpart. Read "
    "self_expression_aftermath_observation for what she just sent, how many seconds ago "
    "it was delivered, and whether QQ's 2-minute recall window is still open. She decides "
    "freely whether she feels uneasy/regretful, stands by what she said, or has no change."
)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _contains_aftermath_marker(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    lowered = value.lower()
    return any(marker in lowered for marker in _AFTERMATH_LOOP_MARKERS)


def _extract_platform_message_id(provider_ref: str | None) -> str | None:
    if not isinstance(provider_ref, str) or not provider_ref:
        return None
    trimmed = provider_ref.removesuffix(":verified")
    parts = trimmed.split(":", 2)
    if (
        len(parts) == 3
        and parts[0] == "platform"
        and parts[1] in {"message_id", "id", "msg_id"}
        and parts[2]
    ):
        return parts[2]
    return None


def _stored_payloads_map(projection: object) -> dict[str, str]:
    raw_stored = getattr(projection, "stored_message_payloads", ()) or ()
    result: dict[str, str] = {}
    if isinstance(raw_stored, Mapping):
        for key, value in raw_stored.items():
            if isinstance(key, str) and isinstance(value, str):
                result[key] = value
        return result
    for item in raw_stored:
        payload_ref = getattr(item, "payload_ref", None)
        text = getattr(item, "text", None)
        if isinstance(payload_ref, str) and isinstance(text, str):
            result[payload_ref] = text
    return result


def _recalled_own_message_ids(projection: object, stored_payloads: Mapping[str, str]) -> set[str]:
    recalled: set[str] = set()
    for text in stored_payloads.values():
        for match in _RECALL_CQ_RE.findall(text):
            cleaned = match.strip()
            if cleaned:
                recalled.add(cleaned)
    for manifest in getattr(projection, "expression_plan_manifests", ()) or ():
        for beat in getattr(manifest, "beats", ()) or ():
            text = getattr(beat, "text", None)
            if isinstance(text, str):
                for match in _RECALL_CQ_RE.findall(text):
                    cleaned = match.strip()
                    if cleaned:
                        recalled.add(cleaned)
    return recalled


def _delivered_expression_groups(
    projection: object,
    *,
    actor_ref: str | None = None,
    target: str | None = None,
) -> dict[str, list[tuple[object, object, object]]]:
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return {}
    receipt_refs = tuple(
        ref
        for ref in (getattr(projection, "committed_world_event_refs", ()) or ())
        if getattr(ref, "event_type", None) == "ExecutionReceiptRecorded"
    )
    receipts = tuple(getattr(projection, "execution_receipts", ()) or ())
    if len(receipt_refs) != len(receipts):
        return {}
    actions = {
        getattr(action, "action_id", None): action
        for action in (getattr(projection, "actions", ()) or ())
    }
    groups: dict[str, list[tuple[object, object, object]]] = {}
    for ref, receipt in zip(receipt_refs, receipts, strict=True):
        action = actions.get(getattr(receipt, "action_id", None))
        if action is None:
            continue
        if getattr(action, "kind", None) not in _VISIBLE_MESSAGE_ACTION_KINDS:
            continue
        if actor_ref is not None and getattr(action, "actor", None) != actor_ref:
            continue
        if target is not None and getattr(action, "target", None) != target:
            continue
        if getattr(receipt, "observed_state", None) not in _DELIVERED_STATES:
            continue
        ref_time = getattr(ref, "logical_time", None)
        if not isinstance(ref_time, datetime) or ref_time > logical_time:
            continue
        group_key = getattr(action, "expression_plan_id", None) or getattr(
            action, "action_id", None
        )
        if not isinstance(group_key, str) or not group_key:
            continue
        groups.setdefault(group_key, []).append((ref, receipt, action))
    for entries in groups.values():
        entries.sort(key=lambda item: getattr(item[0], "world_revision", 0))
    return groups


def _find_originating_proposal_audits(
    projection: object,
    *,
    group_entries: list[tuple[object, object, object]],
) -> list[object]:
    plan_ids = {
        getattr(action, "expression_plan_id", None)
        for _ref, _receipt, action in group_entries
        if getattr(action, "expression_plan_id", None)
    }
    proposal_ids: set[str] = set()
    for plan in getattr(projection, "expression_plans", ()) or ():
        if getattr(plan, "plan_id", None) in plan_ids:
            pid = getattr(plan, "proposal_id", None)
            if isinstance(pid, str) and pid:
                proposal_ids.add(pid)
    intent_refs = {
        getattr(action, "intent_ref", None)
        for _ref, _receipt, action in group_entries
        if getattr(action, "intent_ref", None)
    }
    causation_ids = {
        getattr(action, "causation_id", None)
        for _ref, _receipt, action in group_entries
        if getattr(action, "causation_id", None)
    }
    matched: list[object] = []
    seen_ids: set[str] = set()
    for audit in getattr(projection, "proposal_audits", ()) or ():
        pid = getattr(audit, "proposal_id", None)
        ev_ref = getattr(audit, "event_ref", None)
        if not isinstance(pid, str) or pid in seen_ids:
            continue
        if pid in proposal_ids or pid in intent_refs or ev_ref in causation_ids:
            seen_ids.add(pid)
            matched.append(audit)
            continue
        if not proposal_ids and intent_refs:
            raw_json = getattr(audit, "proposal_json", None)
            if isinstance(raw_json, str) and any(ref in raw_json for ref in intent_refs):
                try:
                    decoded = json.loads(raw_json)
                except (TypeError, ValueError):
                    decoded = None
                if isinstance(decoded, Mapping):
                    action_intents = decoded.get("action_intents") or ()
                    if any(
                        isinstance(intent, Mapping)
                        and intent.get("intent_ref") in intent_refs
                        for intent in action_intents
                    ):
                        seen_ids.add(pid)
                        matched.append(audit)
    return matched


def _aftermath_causal_lineage_refs(projection: object) -> set[str]:
    """Collect all event/proposal/trigger refs produced by prior self_expression_aftermath runs."""
    lineage: set[str] = set()
    aftermath_triggers = tuple(
        item
        for item in (getattr(projection, "trigger_processes", ()) or ())
        if getattr(item, "process_kind", None) == "self_expression_aftermath"
    )
    if not aftermath_triggers:
        return lineage
    trigger_ids = {
        str(getattr(item, "trigger_id", "") or "")
        for item in aftermath_triggers
        if getattr(item, "trigger_id", None)
    }
    attempt_ids = {
        str(attempt)
        for item in aftermath_triggers
        for attempt in (getattr(item, "attempt_ids", ()) or ())
        if attempt
    }
    lineage.update(trigger_ids)
    lineage.update(attempt_ids)
    aftermath_model_refs: set[str] = set()
    for audit in getattr(projection, "model_result_audits", ()) or ():
        att = str(getattr(audit, "attempt_id", "") or "")
        raw_audit_json = getattr(audit, "audit_json", None)
        epoch_match = False
        if isinstance(raw_audit_json, str) and (
            _contains_aftermath_marker(raw_audit_json)
            or any(tid and tid in raw_audit_json for tid in trigger_ids)
        ):
            try:
                decoded_audit = json.loads(raw_audit_json)
            except (TypeError, ValueError):
                decoded_audit = None
            if isinstance(decoded_audit, Mapping):
                cil = decoded_audit.get("character_interior_lineage")
                if isinstance(cil, Mapping):
                    epoch = cil.get("causal_epoch")
                    if (isinstance(epoch, str) and epoch in trigger_ids) or _contains_aftermath_marker(
                        epoch
                    ):
                        epoch_match = True
        if (
            epoch_match
            or att in attempt_ids
            or _contains_aftermath_marker(att)
            or any(tid and tid in att for tid in trigger_ids)
        ):
            mref = getattr(audit, "model_result_ref", None)
            if isinstance(mref, str) and mref:
                aftermath_model_refs.add(mref)
                lineage.add(mref)
            eref = getattr(audit, "event_ref", None)
            if isinstance(eref, str) and eref:
                lineage.add(eref)
    aftermath_change_ids: set[str] = set()
    for audit in getattr(projection, "proposal_audits", ()) or ():
        pid = getattr(audit, "proposal_id", None)
        mref = getattr(audit, "model_result_ref", None)
        att = str(getattr(audit, "attempt_id", "") or "")
        if (
            mref in aftermath_model_refs
            or att in attempt_ids
            or _contains_aftermath_marker(att)
            or any(tid and tid in att for tid in trigger_ids)
        ):
            if isinstance(pid, str) and pid:
                lineage.add(pid)
            eref = getattr(audit, "event_ref", None)
            if isinstance(eref, str) and eref:
                lineage.add(eref)
            raw_json = getattr(audit, "proposal_json", None)
            if isinstance(raw_json, str):
                try:
                    decoded = json.loads(raw_json)
                except (TypeError, ValueError):
                    decoded = None
                if isinstance(decoded, Mapping):
                    for change in decoded.get("proposed_changes") or ():
                        if isinstance(change, Mapping):
                            cid = change.get("change_id")
                            if isinstance(cid, str) and cid:
                                aftermath_change_ids.add(cid)
                                lineage.add(cid)
    for appraisal in getattr(projection, "appraisals", ()) or ():
        origin = getattr(appraisal, "origin", None)
        cluster = getattr(appraisal, "source_cluster_ref", None)
        if origin is not None and (
            getattr(origin, "change_id", None) in aftermath_change_ids
            or _contains_aftermath_marker(cluster)
        ):
            acc_ref = getattr(origin, "accepted_event_ref", None)
            if isinstance(acc_ref, str) and acc_ref:
                lineage.add(acc_ref)
    for ep in getattr(projection, "affect_episodes", ()) or ():
        origin = getattr(ep, "origin", None)
        if origin is not None and (
            getattr(origin, "change_id", None) in aftermath_change_ids
            or any(
                getattr(aref, "accepted_change_id", None) in aftermath_change_ids
                or _contains_aftermath_marker(getattr(comp, "source_cluster_ref", None))
                for comp in (getattr(ep, "components", ()) or ())
                for aref in (getattr(comp, "appraisal_refs", ()) or ())
            )
            or any(
                _contains_aftermath_marker(getattr(comp, "source_cluster_ref", None))
                for comp in (getattr(ep, "components", ()) or ())
            )
        ):
            acc_ref = getattr(origin, "accepted_event_ref", None)
            if isinstance(acc_ref, str) and acc_ref:
                lineage.add(acc_ref)
    return lineage


def _is_aftermath_originated(
    projection: object,
    *,
    group_entries: list[tuple[object, object, object]],
    originating_audits: list[object],
) -> bool:
    for _ref, _receipt, action in group_entries:
        for attr in (
            "causation_id",
            "correlation_id",
            "trace_id",
            "intent_ref",
            "action_id",
            "expression_plan_id",
        ):
            if _contains_aftermath_marker(getattr(action, attr, None)):
                return True
    lineage = _aftermath_causal_lineage_refs(projection)
    if lineage:
        for _ref, _receipt, action in group_entries:
            for attr in ("causation_id", "correlation_id", "trace_id", "intent_ref"):
                val = getattr(action, attr, None)
                if isinstance(val, str) and val in lineage:
                    return True
    for audit in originating_audits:
        for attr in ("proposal_id", "trigger_ref", "attempt_id"):
            val = getattr(audit, attr, None)
            if _contains_aftermath_marker(val) or (isinstance(val, str) and val in lineage):
                return True
        raw_json = getattr(audit, "proposal_json", None)
        if not isinstance(raw_json, str):
            continue
        try:
            decoded = json.loads(raw_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(decoded, Mapping):
            continue
        if _contains_aftermath_marker(decoded.get("trigger_ref")) or (
            isinstance(decoded.get("trigger_ref"), str)
            and decoded.get("trigger_ref") in lineage
        ):
            return True
        for ev in decoded.get("evidence_refs") or ():
            ref_id = ev.get("ref_id") if isinstance(ev, Mapping) else ev
            if _contains_aftermath_marker(ref_id) or (
                isinstance(ref_id, str) and ref_id in lineage
            ):
                return True
        for change in decoded.get("proposed_changes") or ():
            if not isinstance(change, Mapping):
                continue
            for ev_ref in change.get("evidence_refs") or ():
                if _contains_aftermath_marker(ev_ref) or (
                    isinstance(ev_ref, str) and ev_ref in lineage
                ):
                    return True
            payload = change.get("payload")
            if isinstance(payload, Mapping):
                raw_canon = payload.get("canonical_json")
                if isinstance(raw_canon, str):
                    try:
                        canon = json.loads(raw_canon)
                    except (TypeError, ValueError):
                        canon = None
                    if isinstance(canon, Mapping):
                        binding = canon.get("proactive_source_plan_binding_v2")
                        if isinstance(binding, Mapping):
                            src_ref = binding.get("source_event_ref")
                            if _contains_aftermath_marker(src_ref) or (
                                isinstance(src_ref, str) and src_ref in lineage
                            ):
                                return True
    return False


def _proposal_audit_is_high_stake(audits: list[object]) -> bool:
    for audit in audits:
        raw_json = getattr(audit, "proposal_json", None)
        if not isinstance(raw_json, str):
            continue
        try:
            decoded = json.loads(raw_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(decoded, Mapping):
            continue
        if decoded.get("affect_decision") == "propose":
            return True
        pts = decoded.get("private_turn_state")
        if isinstance(pts, Mapping) and pts.get("keep_impression") is True:
            return True
        for change in decoded.get("proposed_changes") or ():
            if not isinstance(change, Mapping):
                continue
            if change.get("kind") in _HIGH_STAKE_PROPOSAL_CHANGE_KINDS:
                return True
            if change.get("kind") == "expression_plan_transition":
                payload = change.get("payload")
                if isinstance(payload, Mapping):
                    raw_canon = payload.get("canonical_json")
                    if isinstance(raw_canon, str):
                        try:
                            canon = json.loads(raw_canon)
                        except (TypeError, ValueError):
                            canon = None
                        if isinstance(canon, Mapping):
                            if canon.get("keep_impression") is True:
                                return True
                            if isinstance(canon.get("us_deltas"), Mapping):
                                return True
                            appraisal_draft = canon.get("appraisal_draft")
                            if isinstance(appraisal_draft, Mapping) and appraisal_draft.get(
                                "affect"
                            ):
                                return True
    return False


def _high_stake_objective_reasons(
    projection: object,
    *,
    logical_time: datetime,
    originating_audits: list[object],
    high_affect_threshold_bp: int,
) -> tuple[str, ...]:
    reasons: list[str] = []
    now_utc = _as_utc(logical_time)
    has_high_affect = False
    for ep in getattr(projection, "affect_episodes", ()) or ():
        if getattr(ep, "status", None) != "active":
            continue
        for comp in getattr(ep, "components", ()) or ():
            if _decayed_component_intensity_bp(comp, now_utc) >= high_affect_threshold_bp:
                has_high_affect = True
                break
        if has_high_affect:
            break
    if has_high_affect:
        reasons.append("active_high_intensity_affect")
    has_high_stake_thread = False
    for thread in getattr(projection, "threads", ()) or ():
        values = getattr(thread, "values", None)
        status = getattr(values, "status", None) if values is not None else getattr(thread, "status", None)
        raw_kind = getattr(values, "kind", None) if values is not None else getattr(thread, "kind", None)
        kind = str(raw_kind or "").strip().lower()
        if status == "open" and kind in _HIGH_STAKE_THREAD_KINDS:
            has_high_stake_thread = True
            break
    if has_high_stake_thread:
        reasons.append("active_conflict_or_repair_thread")
    if _proposal_audit_is_high_stake(originating_audits):
        reasons.append("originating_proposal_high_stake")
    return tuple(reasons)


def _extract_group_sent_messages(
    projection: object,
    *,
    group_entries: list[tuple[object, object, object]],
    stored_payloads: Mapping[str, str],
) -> list[str]:
    texts: list[str] = []
    action_ids = {getattr(action, "action_id", None) for _r, _rc, action in group_entries}
    beat_ids = {
        getattr(action, "expression_beat_id", None)
        for _r, _rc, action in group_entries
        if getattr(action, "expression_beat_id", None)
    }
    for _ref, _receipt, action in group_entries:
        payload_ref = getattr(action, "payload_ref", None)
        if isinstance(payload_ref, str) and payload_ref in stored_payloads:
            txt = stored_payloads[payload_ref].strip()
            if txt and txt not in texts:
                texts.append(txt)
    if not texts:
        for manifest in getattr(projection, "expression_plan_manifests", ()) or ():
            for beat in getattr(manifest, "beats", ()) or ():
                beat_action_id = getattr(beat, "action_id", None) or getattr(
                    getattr(beat, "action", None), "action_id", None
                )
                beat_id = getattr(beat, "beat_id", None)
                if beat_action_id in action_ids or (beat_id is not None and beat_id in beat_ids):
                    raw_text = getattr(beat, "text", None)
                    if not isinstance(raw_text, str):
                        pref = getattr(beat, "payload_ref", None)
                        raw_text = stored_payloads.get(pref) if isinstance(pref, str) else None
                    if isinstance(raw_text, str) and raw_text.strip():
                        txt = raw_text.strip()
                        if txt not in texts:
                            texts.append(txt)
    return texts


class SelfExpressionAftermathOpportunity(FrozenModel):
    trigger_id: str = Field(min_length=1)
    source_evidence_ref: str = Field(min_length=1)
    receipt_id: str = Field(min_length=1)
    action_id: str = Field(min_length=1)
    action_kind: str = Field(min_length=1)
    expression_plan_id: str | None = None
    target: str = Field(min_length=1)
    delivered_at: datetime
    elapsed_seconds: int = Field(ge=0)
    recall_window_open: bool
    recallable_message_id: str | None = None
    high_stake_reasons: tuple[str, ...] = ()


def self_expression_aftermath_opportunity(
    projection: object,
    *,
    actor_ref: str | None = None,
    target: str | None = None,
    min_delay_seconds: int = DEFAULT_AFTERMATH_MIN_DELAY_SECONDS,
    max_window_seconds: int = DEFAULT_AFTERMATH_MAX_WINDOW_SECONDS,
    cooldown_seconds: int = DEFAULT_AFTERMATH_COOLDOWN_SECONDS,
    high_affect_threshold_bp: int = DEFAULT_HIGH_AFFECT_THRESHOLD_BP,
    recall_window_seconds: int = QQ_RECALL_WINDOW_SECONDS,
    prior_opened_times: Mapping[str, datetime] | None = None,
) -> SelfExpressionAftermathOpportunity | None:
    if (
        min_delay_seconds < 0
        or max_window_seconds <= min_delay_seconds
        or cooldown_seconds < 0
        or high_affect_threshold_bp < 0
        or recall_window_seconds < 0
    ):
        return None
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return None
    groups = _delivered_expression_groups(projection, actor_ref=actor_ref, target=target)
    if not groups:
        return None
    _group_key, entries = max(
        groups.items(),
        key=lambda item: getattr(item[1][-1][0], "world_revision", 0),
    )
    anchor_ref, anchor_receipt, anchor_action = entries[0]
    latest_ref, _latest_receipt, latest_action = entries[-1]
    latest_rev = getattr(latest_ref, "world_revision", 0)
    if any(
        getattr(obs, "world_revision", -1) > latest_rev
        for obs in (getattr(projection, "message_observations", ()) or ())
    ):
        return None
    elapsed_seconds = int((logical_time - latest_ref.logical_time).total_seconds())
    if elapsed_seconds < min_delay_seconds or elapsed_seconds > max_window_seconds:
        return None
    world_id = str(getattr(projection, "world_id", "") or "")
    if not world_id:
        return None
    trigger_id = self_expression_aftermath_trigger_identity(world_id, anchor_ref.event_id)
    group_receipt_refs = {entry[0].event_id for entry in entries}
    receipt_ref_to_target: dict[str, str] = {}
    receipt_ref_to_time: dict[str, datetime] = {}
    all_groups = _delivered_expression_groups(projection, actor_ref=actor_ref, target=None)
    for g_entries in all_groups.values():
        for r_ref, _r_rcpt, r_act in g_entries:
            receipt_ref_to_target[r_ref.event_id] = str(getattr(r_act, "target", "") or "")
            receipt_ref_to_time[r_ref.event_id] = r_ref.logical_time
    candidate_target = str(getattr(latest_action, "target", "") or "")
    for proc in getattr(projection, "trigger_processes", ()) or ():
        if getattr(proc, "trigger_id", None) == trigger_id:
            return None
        if getattr(proc, "process_kind", None) != "self_expression_aftermath":
            continue
        proc_source_ref = getattr(proc, "source_evidence_ref", None)
        if proc_source_ref in group_receipt_refs:
            return None
        proc_target = receipt_ref_to_target.get(str(proc_source_ref or ""), "")
        if proc_target and candidate_target and proc_target != candidate_target:
            continue
        if getattr(proc, "state", None) != "terminal":
            return None
        timestamps: list[datetime] = []
        if prior_opened_times and proc.trigger_id in prior_opened_times:
            timestamps.append(prior_opened_times[proc.trigger_id])
        lease = getattr(proc, "claim_lease", None)
        if lease is not None and isinstance(getattr(lease, "acquired_at", None), datetime):
            timestamps.append(lease.acquired_at)
        if isinstance(proc_source_ref, str) and proc_source_ref in receipt_ref_to_time:
            timestamps.append(receipt_ref_to_time[proc_source_ref])
        if timestamps:
            last_at = max(timestamps)
            if (logical_time - last_at).total_seconds() < cooldown_seconds:
                return None
    originating_audits = _find_originating_proposal_audits(
        projection, group_entries=entries
    )
    if _is_aftermath_originated(
        projection,
        group_entries=entries,
        originating_audits=originating_audits,
    ):
        return None
    reasons = _high_stake_objective_reasons(
        projection,
        logical_time=logical_time,
        originating_audits=originating_audits,
        high_affect_threshold_bp=high_affect_threshold_bp,
    )
    if not reasons:
        return None
    stored_payloads = _stored_payloads_map(projection)
    recalled_ids = _recalled_own_message_ids(projection, stored_payloads)
    recall_window_open = 0 <= elapsed_seconds <= recall_window_seconds
    recallable_message_id: str | None = None
    if recall_window_open:
        for _r_ref, r_rcpt, _r_act in reversed(entries):
            msg_id = _extract_platform_message_id(getattr(r_rcpt, "provider_ref", None))
            if msg_id is not None and msg_id not in recalled_ids:
                recallable_message_id = msg_id
                break
    return SelfExpressionAftermathOpportunity(
        trigger_id=trigger_id,
        source_evidence_ref=anchor_ref.event_id,
        receipt_id=anchor_receipt.receipt_id,
        action_id=anchor_receipt.action_id,
        action_kind=anchor_action.kind,
        expression_plan_id=getattr(anchor_action, "expression_plan_id", None),
        target=candidate_target,
        delivered_at=latest_ref.logical_time,
        elapsed_seconds=elapsed_seconds,
        recall_window_open=recall_window_open,
        recallable_message_id=recallable_message_id,
        high_stake_reasons=reasons,
    )


def self_expression_aftermath_observation(
    projection: object,
    *,
    anchor_event_ref: str,
    actor_ref: str,
    recall_window_seconds: int = QQ_RECALL_WINDOW_SECONDS,
) -> dict[str, object]:
    base_instruction = (
        "这只是刚发完话后的片刻回神机会：你可以觉得自己刚才说重了/开玩笑过火了而动摇、"
        "产生懊恼或想补救，也可以觉得自己说得没错而坚持立场，或毫无波动选 no_change。"
    )
    base: dict[str, object] = {
        "contract": "self-expression-aftermath-observation.1",
        "scope": "delivered_companion_expression_post_send_reflection_not_counterpart_feedback",
        "instruction": base_instruction,
    }
    now = getattr(projection, "logical_time", None)
    if not isinstance(now, datetime):
        return {**base, "status": "unavailable"}
    groups = _delivered_expression_groups(projection, actor_ref=actor_ref, target=None)
    matched_entries: list[tuple[object, object, object]] | None = None
    for entries in groups.values():
        if any(ref.event_id == anchor_event_ref for ref, _rcpt, _act in entries):
            matched_entries = entries
            break
    if not matched_entries:
        return {**base, "status": "unavailable"}
    anchor_ref, anchor_receipt, _anchor_action = next(
        entry for entry in matched_entries if entry[0].event_id == anchor_event_ref
    )
    latest_ref, _latest_receipt, _latest_action = matched_entries[-1]
    if anchor_ref.logical_time > now or latest_ref.logical_time > now:
        return {**base, "status": "unavailable"}
    seconds_since_delivery = int((now - latest_ref.logical_time).total_seconds())
    recall_window_open = 0 <= seconds_since_delivery <= recall_window_seconds
    recall_window_remaining = (
        max(0, recall_window_seconds - seconds_since_delivery)
        if recall_window_open
        else 0
    )
    stored_payloads = _stored_payloads_map(projection)
    recalled_ids = _recalled_own_message_ids(projection, stored_payloads)
    recallable_message_id: str | None = None
    if recall_window_open:
        for _r_ref, r_rcpt, _r_act in reversed(matched_entries):
            msg_id = _extract_platform_message_id(getattr(r_rcpt, "provider_ref", None))
            if msg_id is not None and msg_id not in recalled_ids:
                recallable_message_id = msg_id
                break
    sent_messages = _extract_group_sent_messages(
        projection,
        group_entries=matched_entries,
        stored_payloads=stored_payloads,
    )
    counterpart_replied = any(
        getattr(obs, "world_revision", -1) > latest_ref.world_revision
        for obs in (getattr(projection, "message_observations", ()) or ())
    )
    recall_hint = (
        f"（距离发出刚过 {seconds_since_delivery} 秒，仍在 QQ 2 分钟撤回窗内，剩余约 {recall_window_remaining} 秒"
        + (f"，可撤回消息 ID={recallable_message_id}" if recallable_message_id else "")
        + "）"
        if recall_window_open
        else f"（距离发出已过 {seconds_since_delivery} 秒，已超出 QQ 2 分钟撤回窗）"
    )
    return {
        **base,
        "status": "available",
        "observed_at": now.isoformat(),
        "anchor_receipt_at": anchor_ref.logical_time.isoformat(),
        "anchor_delivery_state": anchor_receipt.observed_state,
        "seconds_since_delivery": seconds_since_delivery,
        "recall_window_open": recall_window_open,
        "recall_window_remaining_seconds": recall_window_remaining,
        "recallable_message_id": recallable_message_id,
        "sent_messages": sent_messages,
        "counterpart_replied_since_delivery": counterpart_replied,
        "source_event_refs": list(
            dict.fromkeys(entry[0].event_id for entry in matched_entries)
        ),
        "instruction": recall_hint + base_instruction,
    }


class SelfExpressionAftermathTriggerOpener:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        owner_id: str,
        actor_ref: str | None = None,
        target: str | None = None,
        min_delay_seconds: int = DEFAULT_AFTERMATH_MIN_DELAY_SECONDS,
        max_window_seconds: int = DEFAULT_AFTERMATH_MAX_WINDOW_SECONDS,
        cooldown_seconds: int = DEFAULT_AFTERMATH_COOLDOWN_SECONDS,
        high_affect_threshold_bp: int = DEFAULT_HIGH_AFFECT_THRESHOLD_BP,
        recall_window_seconds: int = QQ_RECALL_WINDOW_SECONDS,
        source: str = "world-v2:self-expression-aftermath-trigger-opener",
    ) -> None:
        if not owner_id or min_delay_seconds < 0 or max_window_seconds <= min_delay_seconds:
            raise ValueError(
                "self expression aftermath opener needs owner and valid delay window"
            )
        if cooldown_seconds < 0 or high_affect_threshold_bp < 0 or recall_window_seconds < 0:
            raise ValueError(
                "self expression aftermath opener parameters must be non-negative"
            )
        self._ledger = ledger
        self._owner_id = owner_id
        self._actor_ref = actor_ref
        self._target = target
        self._min_delay_seconds = min_delay_seconds
        self._max_window_seconds = max_window_seconds
        self._cooldown_seconds = cooldown_seconds
        self._high_affect_threshold_bp = high_affect_threshold_bp
        self._recall_window_seconds = recall_window_seconds
        self._source = source

    async def open_once(self) -> str | None:
        projection = await self._project()
        prior_opened_times: dict[str, datetime] = {}
        for proc in getattr(projection, "trigger_processes", ()) or ():
            if getattr(proc, "process_kind", None) != "self_expression_aftermath":
                continue
            opened_event_id = "event:self-expression-aftermath:opened:" + _digest(
                {"world_id": self._ledger.world_id, "trigger_id": proc.trigger_id}
            )
            located_open = await self._lookup(opened_event_id)
            if located_open is not None and isinstance(
                getattr(located_open[0], "logical_time", None), datetime
            ):
                prior_opened_times[proc.trigger_id] = located_open[0].logical_time
        opportunity = self_expression_aftermath_opportunity(
            projection,
            actor_ref=self._actor_ref,
            target=self._target,
            min_delay_seconds=self._min_delay_seconds,
            max_window_seconds=self._max_window_seconds,
            cooldown_seconds=self._cooldown_seconds,
            high_affect_threshold_bp=self._high_affect_threshold_bp,
            recall_window_seconds=self._recall_window_seconds,
            prior_opened_times=prior_opened_times,
        )
        if opportunity is None:
            return None
        located = await self._lookup(opportunity.source_evidence_ref)
        if located is None or located[0].event_type != "ExecutionReceiptRecorded":
            raise ValueError("self expression aftermath anchor authority is unavailable")
        source_event = located[0]
        if any(
            _contains_aftermath_marker(value)
            for value in (
                source_event.source,
                source_event.causation_id,
                source_event.correlation_id,
                source_event.trace_id,
            )
        ):
            return None
        if source_event.causation_id:
            parent_located = await self._lookup(source_event.causation_id)
            if parent_located is not None and any(
                _contains_aftermath_marker(value)
                for value in (
                    parent_located[0].source,
                    parent_located[0].causation_id,
                    parent_located[0].correlation_id,
                    parent_located[0].trace_id,
                )
            ):
                return None
        process = TriggerProcess(
            trigger_id=opportunity.trigger_id,
            trigger_ref=f"self-expression-aftermath:{opportunity.source_evidence_ref}",
            process_kind="self_expression_aftermath",
            source_evidence_ref=opportunity.source_evidence_ref,
            state="open",
        )
        payload = {"process": process.model_dump(mode="json")}
        identity = domain_idempotency_key(
            event_type="TriggerProcessOpened",
            world_id=self._ledger.world_id,
            payload=payload,
        )
        if identity is None:
            raise ValueError("self expression aftermath trigger has no domain identity")
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:self-expression-aftermath:opened:"
            + _digest({"world_id": self._ledger.world_id, "trigger_id": opportunity.trigger_id}),
            world_id=self._ledger.world_id,
            event_type="TriggerProcessOpened",
            logical_time=projection.logical_time,
            created_at=max(source_event.created_at, projection.logical_time),
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity,
            payload=payload,
        )
        await self._commit(
            (event,),
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            commit_id="commit:self-expression-aftermath:opened:"
            + _digest(opportunity.trigger_id),
        )
        return opportunity.trigger_id

    async def _project(self):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.project)
        return self._ledger.project()

    async def _lookup(self, event_id: str):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.lookup_event_commit, event_id)
        return self._ledger.lookup_event_commit(event_id)

    async def _commit(self, events, *, world_revision, deliberation_revision, commit_id):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(
                self._ledger.commit,
                events,
                expected_world_revision=world_revision,
                expected_deliberation_revision=deliberation_revision,
                commit_id=commit_id,
            )
        return self._ledger.commit(
            events,
            expected_world_revision=world_revision,
            expected_deliberation_revision=deliberation_revision,
            commit_id=commit_id,
        )


__all__ = [
    "DEFAULT_AFTERMATH_COOLDOWN_SECONDS",
    "DEFAULT_AFTERMATH_MAX_WINDOW_SECONDS",
    "DEFAULT_AFTERMATH_MIN_DELAY_SECONDS",
    "DEFAULT_HIGH_AFFECT_THRESHOLD_BP",
    "QQ_RECALL_WINDOW_SECONDS",
    "SELF_EXPRESSION_AFTERMATH_CONTEXT_NOTE",
    "SELF_EXPRESSION_AFTERMATH_VERSION",
    "SelfExpressionAftermathOpportunity",
    "SelfExpressionAftermathTriggerOpener",
    "self_expression_aftermath_observation",
    "self_expression_aftermath_opportunity",
]
