from __future__ import annotations
import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
from typing import Literal
from pydantic import Field
from .accepted_ledger_batch import AcceptedLedgerBatchIssuer
from .character_interior import CharacterInterior, InteriorOpportunity
from .character_interior.audit import recorded_character_interior_lineage
from .character_interior.run_result import CausalOpportunityRuntime
from .character_interior.contracts import _InteriorCapabilityManifest
from .character_interior.inbound_wire import (
    review_expression_with_candidate_external_coverage,
)
from .character_interior.structured_role_tool_contract import StructuredRoleToolContracts
from .companion_identity import CompanionIdentityFrame
from .context_capsule import ContextCapsuleCompiler, InnerAdvisoryCandidate, InnerAdvisoryProjection
from .context_resolver import query_from_projection
from .deliberation import (
    ModelInput,
    ModelOutput,
    ModelRouterAdapter,
    TriggerMessage,
    ValidationTechnicalFailure,
    VisibleReviewParticipantBinding,
)
from .production_proposal_grammar import compose_production_deliberation
from .errors import ConcurrencyConflict, IdempotencyConflict
from .event_identity import domain_idempotency_key
from .declared_display_runtime import hitch_declared_display
from .expression_plan_acceptance import (
    ExpressionPlanAcceptanceError,
    ExpressionPlanBudgetPolicy,
    derive_expression_plan_material,
)
from .expression_plan_atomic_recorder import (
    ExpressionPlanAtomicRecorder,
    expression_plan_event_id,
)
from .expression_plan_manifest import build_expression_plan_manifest
from .expression_draft import (
    ExpressionDraft,
    ExpressionDraftCapabilities,
    PrivateTurnStateValidationError,
    _bound_context_event_evidence,
    bind_proactive_expression_wire,
    bind_proactive_world_claims,
    compile_proactive_world_claim_source_lanes,
    materialize_expression_plan_beats,
    normalize_expression_draft_wire,
    validate_expression_draft_capabilities,
    validate_expression_private_turn_state,
)
from .interactive_turn_budget import InteractiveTurnBudgetPolicy
from .ledger import LedgerPort
from .model_facing_context import compact_chat_model_facing_context
from .proposal_audit import ProposalAuditCommit, ProposalAuditContext, ProposalAuditRecorder
from .proposal_envelope import (
    CanonicalTypedPayload,
    DecisionProposal,
    EventShareClaimBinding,
    EventSharePlanClaimBindingV2,
    ProactiveExpressionSourceBinding,
    ProactiveExpressionPlanSourceBindingV2,
    ProactiveOpportunityDecision,
    ProposalEvidenceRef,
    TypedChange,
    validate_proposal_envelope,
)
from .occasion import mint_quiet_gap
from .outreach_impulse_store import (
    AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX,
    AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
    AUTHORED_OUTREACH_SOURCE_EVENT_TYPES,
    CharacterOutreachImpulseStore,
    outreach_impulse_store_for_ledger,
)
from .schema_core import FrozenModel
from .delayed_trigger_policies import TECHNICAL_RETRY_BACKOFF_SECONDS
from .schemas import ClaimLease, ProjectionCursor, TriggerProcess, WorldEvent
from .shared_private_invitation import pending_shared_private_invitation_advisories
from .response_expectation_view import (
    EXPIRED_EXPECTATION_GRACE,
    answerable_receipt_history,
    counterpart_last_spoke_facts,
    expired_hope_advisory_value,
    expired_unanswered_expectation,
    living_hope_hitch_clause,
    living_unanswered_hope,
    unanswered_response_expectations,
)
from .revisit_intention_view import due_unfinished_revisit, thread_due_schedule_sources
from .social_initiative import (
    CARRIED_PERCEPTION_WINDOW,
    SITUATION_STIMULUS_EVENT_TYPES,
    SocialInitiativeCompiler,
    _ACTOR_SCOPED_SITUATION_EVENT_TYPES,
    current_scheduled_domain_source_id,
    long_silence_opportunity_context,
    private_impression_opportunity_context,
    private_impression_source_binds_head,
    scheduled_domain_consideration_kind,
    situation_stimulus_is_observable,
    technical_failure_point,
)
from .later_expression_freshness import (
    later_refresh_opportunity_context,
    later_refresh_source_binds_head,
)
_LOG = logging.getLogger(__name__)
def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()
_EXPIRED_EXPECTATION_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:expectation-expiry:"
)
def _latest_inbound_logical_time(projection: object) -> datetime | None:
    observations = getattr(projection, "message_observations", ())
    if not observations:
        return None
    latest = observations[-1]
    refs = getattr(projection, "committed_world_event_refs", ())
    source_event_id = getattr(latest, "source_event_id", None)
    if isinstance(source_event_id, str) and source_event_id:
        for ref in refs:
            if getattr(ref, "event_id", None) == source_event_id:
                return ref.logical_time
    world_revision = getattr(latest, "world_revision", None)
    if isinstance(world_revision, int):
        for ref in refs:
            if (
                ref.world_revision == world_revision
                and getattr(ref, "event_type", None) == "ObservationRecorded"
            ):
                return ref.logical_time
    logical_time = getattr(projection, "logical_time", None)
    return logical_time if isinstance(logical_time, datetime) else None
def consecutive_unanswered_expired_chase_count(projection: object) -> int:
    latest_inbound_at = _latest_inbound_logical_time(projection)
    if latest_inbound_at is None:
        return 0
    processes = sorted(
        (
            item
            for item in getattr(projection, "trigger_processes", ())
            if item.process_kind == "proactive_action_deliberation"
            and item.state == "terminal"
            and item.trigger_ref.startswith(
                "proactive-consideration:" + _EXPIRED_EXPECTATION_CONSIDERATION_PREFIX
            )
        ),
        key=lambda item: (
            getattr(item, "completed_at", None)
            or getattr(item, "opened_at", None)
            or datetime.min.replace(tzinfo=UTC),
            item.trigger_ref,
        ),
    )
    streak = 0
    for process in processes:
        completed_at = getattr(process, "completed_at", None) or getattr(
            process, "opened_at", None
        )
        if completed_at is not None and completed_at <= latest_inbound_at:
            continue
        outcome = str(getattr(process, "runtime_outcome_ref", "") or "")
        if outcome == "proactive:silent":
            streak = 0
            continue
        if outcome.startswith("proactive:authorized:") or outcome in {
            "proactive:message",
            "proactive:followup",
        }:
            streak += 1
    return streak
_ADVISORY_VALUE_MAX = 256
_ADVISORY_CHOICE_PREFIX = " Choose freely: now, later, or silent; kind="
_SELF_HISTORY_CANDIDATE_MAX = 256
_SELF_HISTORY_OUTBOUND_MIN = 2
_SELF_HISTORY_TEXTS_SHOWN = 4
_SELF_HISTORY_HOPES_SHOWN = 3
_SELF_HISTORY_ADVISORY_VERSION = "proactive-self-history.3"
def _unanswered_outbound_message_facts(projection: object, *, action_ids=None) -> tuple[tuple[str, str], ...]:
    try:
        observations = getattr(projection, "message_observations", ())
        latest_inbound_revision = (
            observations[-1].world_revision if observations else 0
        )
        first_visible_by_action = {
            action_id: refs[0]
            for action_id, refs in answerable_receipt_history(projection).items()
        }
        if not first_visible_by_action:
            return ()
        payload_facts = {
            item.payload_ref: (item.event_ref, item.text)
            for item in getattr(projection, "stored_message_payloads", ())
        }
        delivered: list[tuple[object, object]] = []
        for beat in getattr(projection, "expression_beats", ()):
            action_id = getattr(beat, "action_id", None)
            if action_ids is not None and action_id not in action_ids:
                continue
            ref = first_visible_by_action.get(action_id) if action_id else None
            if ref is None or ref.world_revision <= latest_inbound_revision:
                continue
            delivered.append((ref, beat))
        delivered.sort(key=lambda pair: (pair[0].world_revision, pair[0].event_id))
        facts: list[tuple[str, str]] = []
        for _ref, beat in delivered:
            entry = payload_facts.get(getattr(beat, "payload_ref", None))
            if entry is None:
                continue
            event_ref, text = entry
            if (
                isinstance(event_ref, str)
                and event_ref
                and isinstance(text, str)
                and text.strip()
            ):
                facts.append((event_ref, text.strip()))
        return tuple(facts)
    except (TypeError, ValueError, AttributeError):
        return ()
def _living_hope_facts(
    projection: object, *, action_ids=None,
) -> tuple[tuple[str, str, datetime, datetime, str | None, str | None, str | None], ...]:
    try:
        logical_time = projection.logical_time
        if logical_time is None:
            return ()
        unanswered_by_plan = {
            item.plan_id: item
            for item in unanswered_response_expectations(projection, due_only=False)
        }
        facts: list[tuple[str, str, datetime, datetime, str | None, str | None, str | None]] = []
        for manifest in getattr(projection, "expression_plan_manifests", ()):
            expectation = getattr(manifest, "response_expectation", None)
            plan_id = getattr(manifest, "plan_id", "")
            unanswered_item = unanswered_by_plan.get(plan_id)
            if expectation is None or unanswered_item is None:
                continue
            if action_ids is not None and not any(
                beat.beat_id == expectation.source_beat_id and beat.action.action_id in action_ids
                for beat in manifest.beats
            ):
                continue
            not_before = getattr(expectation, "not_before", None)
            expires_at = getattr(expectation, "expires_at", None)
            hoped = getattr(expectation, "hoped_response", None)
            acceptance_ref = getattr(manifest, "acceptance_event_ref", None)
            if (
                not isinstance(not_before, datetime)
                or not isinstance(expires_at, datetime)
                or not isinstance(hoped, str)
                or not hoped.strip()
                or not isinstance(acceptance_ref, str)
                or not acceptance_ref
                or logical_time >= expires_at + EXPIRED_EXPECTATION_GRACE
            ):
                continue
            facts.append(
                (
                    acceptance_ref,
                    hoped.strip(),
                    not_before,
                    expires_at,
                    getattr(unanswered_item, "pressure", None),
                    getattr(unanswered_item, "importance", None),
                    getattr(unanswered_item, "inviting_beat_text", None),
                )
            )
        facts.sort(key=lambda item: (item[2], item[0]))
        return tuple(facts)
    except (TypeError, ValueError, AttributeError):
        return ()
def _photos_delivered_since_last_inbound(projection: object) -> int:
    try:
        observations = getattr(projection, "message_observations", ()) or ()
        latest_inbound_at = (
            getattr(observations[-1], "received_at", None)
            if observations
            else None
        )
        deliveries = getattr(projection, "media_deliveries", ()) or ()
        if not isinstance(latest_inbound_at, datetime):
            return len(deliveries)
        return sum(
            1
            for item in deliveries
            if isinstance(getattr(item, "shared_at", None), datetime)
            and item.shared_at >= latest_inbound_at
        )
    except (TypeError, ValueError, AttributeError):
        return 0
def compile_proactive_self_history_advisories(
    projection: object, *, actor_ref=None, target=None,
) -> tuple[InnerAdvisoryProjection, ...]:
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return ()
    action_ids = ({a.action_id for a in getattr(projection, "actions", ())
                   if a.actor == actor_ref and a.target == target}
                  if actor_ref is not None and target is not None else None)
    outbound = _unanswered_outbound_message_facts(projection, action_ids=action_ids)
    hopes = _living_hope_facts(projection, action_ids=action_ids)
    photos_since_inbound = _photos_delivered_since_last_inbound(projection)
    candidates: list[InnerAdvisoryCandidate] = []
    candidate_refs: list[str] = []
    source_refs: list[str] = []
    from .plugins.bus import _format_duration_human
    from .silence_appraisal_trigger import answerable_expression_anchors
    from .silence_observation import silence_observation
    if action_ids:
        anchors = answerable_expression_anchors(projection, actor_ref=actor_ref, target=target)
        anchor = max(anchors.values(), key=lambda e: e.world_revision, default=None)
        if anchor is not None:
            receipts = [e for e in projection.committed_world_event_refs
                        if e.event_type == "ExecutionReceiptRecorded"]
            receipt = next(r for e, r in zip(receipts, projection.execution_receipts, strict=True)
                           if e.event_id == anchor.event_id)
            actor = next(a.actor for a in projection.actions if a.action_id == receipt.action_id)
            gap = silence_observation(projection, anchor_event_ref=anchor.event_id, actor_ref=actor)
            if gap.get("status") == "available" and gap["unanswered_expression_groups"]:
                last_cp_human = _format_duration_human(int(gap["seconds_since_last_counterpart_message"]))
                first_human = _format_duration_human(int(gap["seconds_since_first_unanswered_expression"]))
                latest_human = _format_duration_human(int(gap["seconds_since_latest_unanswered_expression"]))
                photo_clause = f"（含{photos_since_inbound}张照片）" if photos_since_inbound else ""
                candidates.append(InnerAdvisoryCandidate(
                    candidate_ref="self-history:reply_gap",
                    value=(
                        f"距离他上一条消息已过去{last_cp_human}；"
                        f"这期间我已发过{gap['unanswered_expression_groups']}波消息{photo_clause}尚未收到他回复"
                        f"（最早距今{first_human}，最近一次距今{latest_human}）。"
                        "纯客观时间记录，怎么看、接不接着发全由我自己决定。"
                    )[:_SELF_HISTORY_CANDIDATE_MAX],
                    weight_bp=10_000, confidence_bp=10_000,
                ))
                candidate_refs.append("self-history:reply_gap")
                source_refs.extend(gap["source_event_refs"])
    if len(outbound) >= _SELF_HISTORY_OUTBOUND_MIN:
        texts = [text for _ref, text in outbound]
        repeats = len(texts) - len(set(texts))
        shown_texts = texts[-_SELF_HISTORY_TEXTS_SHOWN:]
        shown = " | ".join(f"「{text[:26]}」" for text in shown_texts)
        if len(texts) > len(shown_texts):
            shown = "…" + shown
        repeat_clause = (
            f"（其中有{repeats}句完全重复）" if repeats > 0 else ""
        )
        photo_clause_out = f"（含{photos_since_inbound}张照片）" if photos_since_inbound else ""
        out_prefix = (
            f"自他上次开口后，我已经发出了{len(outbound)}条消息{photo_clause_out}且他一直未回{repeat_clause}："
        )
        out_suffix = "。避免机械复读同一套话；是否继续或选silent全凭我自己。"
        max_shown_len = max(16, _SELF_HISTORY_CANDIDATE_MAX - len(out_prefix) - len(out_suffix))
        value = out_prefix + shown[:max_shown_len] + out_suffix
        candidates.append(
            InnerAdvisoryCandidate(
                candidate_ref="self-history:unanswered_outbound",
                value=value[:_SELF_HISTORY_CANDIDATE_MAX],
                weight_bp=10_000,
                confidence_bp=10_000,
            )
        )
        candidate_refs.append("self-history:unanswered_outbound")
        source_refs.extend(ref for ref, _text in outbound[-_SELF_HISTORY_TEXTS_SHOWN:])
    observations = getattr(projection, "message_observations", ()) or ()
    latest_inbound_rev = observations[-1].world_revision if observations else 0
    latest_inbound_at = next(
        (
            item.logical_time
            for item in reversed(getattr(projection, "committed_world_event_refs", ()) or ())
            if getattr(item, "world_revision", 0) == latest_inbound_rev
            and getattr(item, "event_type", None) == "ObservationRecorded"
        ),
        None,
    )
    silent_processes: list[tuple[datetime, str, object]] = []
    for proc in getattr(projection, "trigger_processes", ()) or ():
        if (
            getattr(proc, "process_kind", None) != "proactive_action_deliberation"
            or getattr(proc, "state", None) != "terminal"
            or getattr(proc, "runtime_outcome_ref", None) != "proactive:silent"
        ):
            continue
        src_ref = str(getattr(proc, "source_evidence_ref", "") or "").strip()
        proc_time = getattr(proc, "completed_at", None) or getattr(proc, "updated_at", None)
        if not isinstance(proc_time, datetime):
            lease = getattr(proc, "claim_lease", None)
            proc_time = getattr(lease, "acquired_at", None) if lease is not None else None
        if not isinstance(proc_time, datetime):
            continue
        if latest_inbound_at is not None and proc_time <= latest_inbound_at:
            continue
        silent_processes.append((proc_time, src_ref, proc))
    if silent_processes:
        silent_processes.sort(key=lambda item: item[0])
        latest_silent_at, latest_silent_src, _latest_proc = silent_processes[-1]
        since_silent = _format_duration_human(
            max(0, int((logical_time - latest_silent_at).total_seconds()))
        )
        matched_meaning = ""
        matched_ref = ""
        for app in reversed(getattr(projection, "appraisals", ()) or ()):
            acc_at = getattr(app, "accepted_at", None)
            if not isinstance(acc_at, datetime):
                continue
            if abs((acc_at - latest_silent_at).total_seconds()) <= 180:
                hyps = getattr(app, "hypotheses", ()) or ()
                if hyps:
                    raw_meaning = str(getattr(hyps[0], "meaning", "") or "").strip()
                    if raw_meaning:
                        matched_meaning = (
                            raw_meaning.replace("「", "“").replace("」", "”").replace("\n", " ")[:68]
                        )
                        orig = getattr(app, "origin", None)
                        matched_ref = str(getattr(orig, "accepted_event_ref", "") or "").strip()
                        break
        reason_clause = f"（当时想法：“{matched_meaning}”）" if matched_meaning else ""
        silent_value = (
            f"自他上次开口后，你已有{len(silent_processes)}次主动考虑过联系他但自己选择了不发"
            f"（最近一次在{since_silent}前{reason_clause}）。"
            "仅作客观自我连续记录，此刻发不发仍全由你自己决定。"
        )
        candidates.append(
            InnerAdvisoryCandidate(
                candidate_ref="self-history:recent_silent_restraint",
                value=silent_value[:_SELF_HISTORY_CANDIDATE_MAX],
                weight_bp=10_000,
                confidence_bp=10_000,
            )
        )
        candidate_refs.append("self-history:recent_silent_restraint")
        if matched_ref:
            source_refs.append(matched_ref)
        elif latest_silent_src:
            source_refs.append(latest_silent_src)
    if hopes:
        shown_hopes: list[str] = []
        for (
            _ref,
            hoped,
            not_before,
            _expires_at,
            pressure,
            importance,
            sent_text,
        ) in hopes[:_SELF_HISTORY_HOPES_SHOWN]:
            wait_seconds = int((not_before - logical_time).total_seconds())
            wake_clause = (
                f"约{_format_duration_human(max(0, wait_seconds))}后到期"
                if wait_seconds > 0
                else "之前设定的等待时间已到"
            )
            extras = [wake_clause]
            if pressure and importance:
                extras.append(f"p={pressure}/i={importance}")
            if isinstance(sent_text, str) and sent_text.strip():
                extras.append(f"当时发了「{sent_text.strip()[:16]}」")
            hope_cap = 28 if len(extras) > 1 else 42
            shown_hopes.append(f"「{hoped[:hope_cap]}」（{'，'.join(extras)}）")
        prefix = f"我心里还留着{len(hopes)}个在等回应的盼头："
        suffix = "。这只是当时记下的时间，不构成非得再找他的指令，全由我自己决定。"
        max_hopes_len = max(1, _SELF_HISTORY_CANDIDATE_MAX - len(prefix) - len(suffix))
        value = prefix + "；".join(shown_hopes)[:max_hopes_len] + suffix
        candidates.append(
            InnerAdvisoryCandidate(
                candidate_ref="self-history:living_hopes",
                value=value[:_SELF_HISTORY_CANDIDATE_MAX],
                weight_bp=10_000,
                confidence_bp=10_000,
            )
        )
        candidate_refs.append("self-history:living_hopes")
        source_refs.extend(
            ref for ref, _hoped, _nb, _exp, _p, _i, _sent in hopes[:_SELF_HISTORY_HOPES_SHOWN]
        )
    if not candidates:
        return ()
    clock = next((e for e in reversed(projection.committed_world_event_refs)
                  if e.event_type == "ClockAdvanced"), None)
    if clock is not None:
        source_refs.append(clock.event_id)
    deduped_refs = tuple(dict.fromkeys(ref for ref in source_refs if ref))[-32:]
    if not deduped_refs:
        return ()
    return (
        InnerAdvisoryProjection(
            advisory_id="advisory:proactive:self-history:" + _digest(
                [item.value for item in candidates]
            ),
            kind="proactive_self_history",
            source_refs=deduped_refs,
            candidate_refs=tuple(candidate_refs),
            candidates=tuple(candidates),
            confidence_bp=10_000,
            expiry=logical_time + timedelta(days=1),
            producer_version=_SELF_HISTORY_ADVISORY_VERSION,
        ),
    )
_CARE_FACT_PREDICATES = frozenset(
    {"schedule.commitment", "health.condition", "situation.recent"}
)
def _counterpart_recent_care_clause(projection: object) -> str:
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return ""
    matched: list[tuple[datetime, str]] = []
    for fact in getattr(projection, "facts", ()) or ():
        values = getattr(fact, "values", None)
        if values is None:
            continue
        if (
            getattr(values, "status", None) != "active"
            or getattr(values, "privacy_class", None) == "withhold"
            or not str(getattr(values, "subject_ref", "") or "").startswith("user:")
            or getattr(values, "predicate_code", None) not in _CARE_FACT_PREDICATES
        ):
            continue
        occ_at = getattr(fact, "updated_at", None) or getattr(fact, "committed_at", None)
        if not isinstance(occ_at, datetime):
            continue
        delta = logical_time - occ_at
        if timedelta(0) <= delta <= timedelta(days=7):
            matched.append((occ_at, str(values.predicate_code)))
    if not matched:
        return ""
    matched.sort(key=lambda item: item[0], reverse=True)
    newest_at = matched[0][0]
    hours_ago = max(1, int((logical_time - newest_at).total_seconds() // 3600))
    preds = ",".join(dict.fromkeys(pred for _at, pred in matched[:2]))
    return (
        f" Active counterpart {preds} fact(s) on record "
        f"(updated ~{hours_ago}h ago; see citeable facts)."
    )
def _proactive_prospective_cue_clause(projection: object) -> str:
    """Build a compact, strictly read-only objective prospective cue summary within [0..3] days."""
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime) or logical_time.tzinfo is None:
        return ""
    try:
        from collections.abc import Mapping
        from zoneinfo import ZoneInfo

        from .character_interior.latent_impulse_sampling import (
            _clean_snippet,
            _dedup_key,
            _parse_local_date,
            _resolve_prospective_date_window,
        )
        from .plugins.memory_atlas.spontaneous_recall import (
            _extract_prospective_anchor_clause,
        )
    except Exception:
        return ""

    zone = ZoneInfo("Asia/Shanghai")
    now_local_date = logical_time.astimezone(zone).date()
    ranked: list[tuple[int, int, str]] = []
    seq = 0

    for mu in getattr(projection, "memory_understandings", ()) or ():
        if isinstance(mu, Mapping):
            privacy = mu.get("privacy_class") or mu.get("privacy_ceiling")
            status = mu.get("status")
            facet = str(mu.get("facet") or "").strip()
            summary = _clean_snippet(mu.get("summary") or "", 46)
            spoken_date = _parse_local_date(
                mu.get("selected_at") or mu.get("updated_at") or mu.get("occurred_at")
            )
        else:
            privacy = getattr(mu, "privacy_class", None) or getattr(mu, "privacy_ceiling", None)
            status = getattr(mu, "status", None)
            facet = str(getattr(mu, "facet", "") or "").strip()
            summary = _clean_snippet(getattr(mu, "summary", "") or "", 46)
            spoken_date = _parse_local_date(
                getattr(mu, "selected_at", None)
                or getattr(mu, "updated_at", None)
                or getattr(mu, "occurred_at", None)
            )
        if privacy == "withhold" or status not in {None, "active"} or not summary:
            continue
        if not (facet == "prospective_concern" or facet.startswith("prospective")):
            continue
        matched = (
            _resolve_prospective_date_window(summary, spoken_date, now_local_date)
            if spoken_date is not None
            else None
        )
        if matched is not None:
            prio, tag, _probe = matched
            short_tag = tag.split("｜", 1)[0] + "]" if "｜" in tag else tag
            ranked.append((prio, seq, f"{short_tag}{summary}"))
        else:
            ranked.append((2, seq, f"[前瞻线索]{summary}"))
        seq += 1

    for fact in getattr(projection, "facts", ()) or ():
        values = getattr(fact, "values", None)
        if values is None:
            continue
        if (
            getattr(values, "status", None) != "active"
            or getattr(values, "privacy_class", None) == "withhold"
        ):
            continue
        subj = str(getattr(values, "subject_ref", "") or "").strip()
        if not subj.startswith(("user:", "counterpart")):
            continue
        raw_text = str(
            getattr(values, "source_excerpt", "") or getattr(values, "text", "") or ""
        ).strip()
        if not raw_text:
            continue
        occ_at = getattr(fact, "updated_at", None) or getattr(fact, "committed_at", None)
        spoken_date = _parse_local_date(occ_at)
        if spoken_date is None:
            continue
        cleaned = _clean_snippet(raw_text, 90)
        matched = _resolve_prospective_date_window(cleaned, spoken_date, now_local_date)
        if matched is None:
            continue
        prio, tag, probe_date = matched
        short_tag = tag.split("｜", 1)[0] + "]" if "｜" in tag else tag
        clause = _clean_snippet(
            _extract_prospective_anchor_clause(cleaned, spoken_date, probe_date),
            44,
        )
        ranked.append((prio, seq, f"{short_tag}{clause}"))
        seq += 1

    if not ranked:
        return ""
    ranked.sort(key=lambda item: (item[0], item[1]))
    chosen: list[str] = []
    seen_keys: set[str] = set()
    for _, _, cue in ranked:
        key = _dedup_key(cue)
        if key and key in seen_keys:
            continue
        if key:
            seen_keys.add(key)
        chosen.append(cue)
        if len(chosen) >= 2:
            break
    if not chosen:
        return ""
    prefix = " Prospective cues (read-only, optional): "
    body = " | ".join(chosen)
    max_body = max(16, 134 - len(prefix) - 1)
    if len(body) > max_body:
        body = body[: max_body - 1].rstrip(" |，、") + "…"
    return prefix + body + "."
def _proactive_personal_date_clause(
    projection: object,
    *,
    identity_frame: object | None = None,
) -> str:
    """Build a concise, strictly read-only factual personal/dyadic special date note (0..2 days)."""
    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime) or logical_time.tzinfo is None:
        return ""
    try:
        from .plugins.fate_world.walking_in import extract_personal_special_date_cues
    except Exception:
        return ""
    cues = extract_personal_special_date_cues(
        logical_time,
        biographical_context=getattr(projection, "biographical_context", None),
        facts=getattr(projection, "facts", ()) or (),
        memory_understandings=getattr(projection, "memory_understandings", ()) or (),
        identity_frame=identity_frame,
        committed_world_event_refs=getattr(projection, "committed_world_event_refs", ()) or (),
        message_observations=getattr(projection, "message_observations", ()) or (),
        lookahead_days=2,
    )
    if not cues:
        return ""
    body = "; ".join(cue.advisory_en for cue in cues[:2])
    if len(body) > 96:
        body = body[:95].rstrip(" ;,") + "…"
    return f" Personal date note: {body}."
def _hitch_living_hope(text: str, projection: object) -> str:
    hope = living_unanswered_hope(projection)
    if hope is None:
        return text
    seconds, spoken_since = counterpart_last_spoke_facts(
        projection, since_world_revision=hope.declared_world_revision
    )
    if spoken_since:
        return text
    clause = living_hope_hitch_clause(
        hoped_response=hope.hoped_response,
        seconds_since_he_last_spoke=seconds,
        projection=projection,
    )
    return clause + " " + text
def _proactive_opportunity_context(
    *,
    opportunity: "ProactiveOpportunity",
    event: WorldEvent,
    head: object | None,
    projection: object,
    identity_frame: object | None = None,
) -> str:
    kind = opportunity.source_kind
    if kind == "settled_world_event" and head is not None:
        return "Verified shareable settled occurrence: " + _canonical(
            {
                "occurrence_id": head.occurrence_id,
                "result_id": head.result_id,
                "result_payload_ref": head.result_payload_ref,
                "result_payload_hash": head.result_payload_hash,
                "participant_refs": head.participant_refs,
                "location_ref": head.location_ref,
                "settled_at": head.settled_at.isoformat() if head.settled_at else None,
                "visibility": head.visibility,
                "source_event_ref": event.event_id,
                "source_payload_hash": event.payload_hash,
            }
        )
    if kind == "spontaneous_contact":
        reasons = tuple(getattr(opportunity, "cadence_reason_codes", ()) or ())
        prefix = (
            "Active back-and-forth exchange went quiet for a few minutes after her reply; "
            "verified latest inbound message before the pause: "
            if "conversation:hot_dropoff" in reasons
            else "Verified latest inbound message before the idle gap: "
        )
        text = prefix + str(event.payload().get("text") or "[content unavailable]")[:1_024]
        if opportunity.stimulus_event_refs:
            text = (
                text
                + " Committed situation changes are readable materials, not a wakeup: "
                + _canonical(opportunity.stimulus_event_refs)
            )
        return _hitch_living_hope(text, projection)
    if kind == "ambient_presence":
        reasons = tuple(getattr(opportunity, "cadence_reason_codes", ()) or ())
        prospective_clause = _proactive_prospective_cue_clause(projection)
        personal_date_clause = _proactive_personal_date_clause(
            projection, identity_frame=identity_frame
        )
        if personal_date_clause and prospective_clause:
            base = "Ambient due (timing only; she decides)." + personal_date_clause
            rem = (
                _ADVISORY_VALUE_MAX
                - len(_ADVISORY_CHOICE_PREFIX)
                - len(kind)
                - 1
                - len(base)
            )
            if rem >= 24:
                clipped_prosp = (
                    prospective_clause
                    if len(prospective_clause) <= rem
                    else prospective_clause[: rem - 2].rstrip(" |，、.") + "…."
                )
                text = base + clipped_prosp
            else:
                text = base
        elif personal_date_clause:
            text = (
                "Ambient consideration due."
                + personal_date_clause
                + " Timing evidence only; she decides."
            )
        elif prospective_clause:
            text = (
                "Ambient consideration due (timing only; she decides)."
                + prospective_clause
            )
        else:
            if "occasion:counterpart_care" in reasons:
                text = (
                    "An ambient consideration opened during quiet hours while recent counterpart "
                    "situation/commitment facts remain active; timing evidence only, she decides."
                )
            else:
                text = (
                    "A durable ambient-presence consideration is due. The Clock is timing authority only; "
                    "relationship, current life, affect, commitments, and remembered context remain available "
                    "as non-directive context."
                )
            care_clause = _counterpart_recent_care_clause(projection)
            if care_clause:
                text = text + care_clause
        if opportunity.stimulus_event_refs:
            text = (
                text
                + " Committed situation changes are readable materials, not a wakeup: "
                + _canonical(opportunity.stimulus_event_refs)
            )
        return _hitch_living_hope(text, projection)
    if kind == "long_silence":
        seconds, _spoken = counterpart_last_spoke_facts(projection)
        prospective_clause = _proactive_prospective_cue_clause(projection)
        if prospective_clause:
            idle_bit = f" Idle {seconds}s." if seconds is not None else ""
            text = (
                "Long-silence due (timing only; she decides)."
                + idle_bit
                + prospective_clause
            )
        else:
            text = long_silence_opportunity_context()
            if seconds is not None:
                text = (
                    f"He has not spoken for {seconds}s since the last verified inbound. "
                    + text
                )
            care_clause = _counterpart_recent_care_clause(projection)
            if care_clause:
                text = text + care_clause
        if opportunity.stimulus_event_refs:
            text = (
                text
                + " Committed situation changes are readable materials, not a wakeup: "
                + _canonical(opportunity.stimulus_event_refs)
            )
        return _hitch_living_hope(text, projection)
    if kind == "post_silent":
        return _hitch_living_hope(
            (
                "She chose not to reply on the prior consideration. "
                "The host did not treat that as read-without-reply. "
                "It only opens another chance to think; she still decides."
            ),
            projection,
        )
    if kind == "situation_change":
        authored_thought = getattr(opportunity, "authored_outreach_thought", None)
        if isinstance(authored_thought, str) and authored_thought.strip():
            from .web_search_executor import WEB_SEARCH_FOLLOWUP_PREFIX

            stripped_thought = authored_thought.strip()
            if stripped_thought.startswith(WEB_SEARCH_FOLLOWUP_PREFIX):
                clean_search_thought = stripped_thought[:1550].strip()
                return (
                    f"{clean_search_thought}\n"
                    "顺着刚搜到的这份结果自然决定发不发、怎么说（注意像刚查完手机那样自然带出，不要装作本来就知道）；"
                    "转述刚搜到的公域公开信息可写 world_claims=[]；不想发也可以临时选 silent。"
                )
            clean_thought = stripped_thought[:130].strip()
            return (
                f"你刚才自己动了想找他说一句的念头：“{clean_thought}”。"
                "顺着这一个念头自然决定发不发、怎么说，不必拼凑别的话题；也可以临时选silent。"
            )
        return (
            "A bounded set of committed situation changes is available. "
            "It is timing and attention evidence only; derive any motive "
            "freely from the verified relationship, affect, current "
            "situation, life, memory, threads and commitments. Stimulus refs: "
            + _canonical(opportunity.stimulus_event_refs)
        )
    if kind == "expired_expectation":
        expired = expired_unanswered_expectation(
            projection, source_plan_id=opportunity.source_id
        )
        hoped = getattr(expired, "hoped_response", None) if expired is not None else None
        hope_text = hoped.strip()[:128] if isinstance(hoped, str) and hoped.strip() else ""
        seconds = None
        spoken_since = False
        if expired is not None:
            seconds, spoken_since = counterpart_last_spoke_facts(
                projection, since_world_revision=expired.declared_world_revision
            )
        chase_count = consecutive_unanswered_expired_chase_count(projection)
        chase_clause = ""
        if chase_count > 0:
            chase_clause = (
                f" You have already been woken {chase_count} time(s) for this hope "
                "without a verified reply from him."
            )
        if hope_text:
            return (
                expired_hope_advisory_value(
                    hoped_response=hope_text,
                    seconds_since_he_last_spoke=seconds,
                    spoken_since_declared=spoken_since,
                    projection=projection,
                    pressure=getattr(expired, "pressure", None),
                    importance=getattr(expired, "importance", None),
                    inviting_beat_text=getattr(expired, "inviting_beat_text", None),
                    chase_count=chase_count,
                )
                + chase_clause
            )
        return (
            "A reply she hoped for did not arrive before that hope expired. "
            "Timing evidence only; she still decides."
            + chase_clause
        )
    if kind == "thread":
        return _hitch_living_hope(
            (
                "A leftover she asked to return to is due. Timing evidence only; "
                "she still decides whether to speak, wait, or stay silent."
            ),
            projection,
        )
    if kind == "commitment":
        return (
            "A private commitment she left open is due. Timing evidence only; "
            "she still decides whether to speak, wait, or stay silent."
        )
    if kind == "revisit_intention":
        leftover = due_unfinished_revisit(
            projection, source_plan_id=opportunity.source_id
        )
        thought = getattr(leftover, "thought", None) if leftover is not None else None
        text = thought.strip()[:160] if isinstance(thought, str) and thought.strip() else ""
        if text:
            return (
                "Leftover she asked to return to: "
                + text
                + " Timing evidence only; she still decides."
            )
        return (
            "A leftover she asked to return to is due. Timing evidence only; "
            "she still decides."
        )
    if kind == "private_impression":
        return _hitch_living_hope(private_impression_opportunity_context(), projection)
    if kind == "later_expression_refresh":
        return later_refresh_opportunity_context(projection)
    return "A verified proactive opportunity exists."
def _proactive_expression_plan_change(proposal: DecisionProposal) -> TypedChange:
    changes = [
        item for item in proposal.proposed_changes if item.kind == "expression_plan_transition"
    ]
    if len(changes) != 1:
        raise ValueError("visible proactive choice requires one source-bound expression plan")
    return changes[0]
def _proactive_advisory_value(*, opportunity_context: str, source_kind: str) -> str:
    suffix = _ADVISORY_CHOICE_PREFIX + source_kind + "."
    budget = max(1, _ADVISORY_VALUE_MAX - len(suffix))
    return opportunity_context[:budget] + suffix
class ProactiveDraft(ExpressionDraft):
    impulse_summary: str = Field(min_length=1, max_length=240)
    appraisal_draft: dict[str, object] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
class _ProactiveGroundingViolation(ValueError):
    def __init__(self, *, code: str, path: str) -> None:
        super().__init__(code)
        self.code = code
        self.path = path
def _validate_proactive_grounding(
    *, draft: ProactiveDraft, request: ModelInput
) -> ProactiveDraft:
    if not draft.beats:
        return draft
    try:
        context = json.loads(request.model_content_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise _ProactiveGroundingViolation(
            code="proactive_grounding_context_invalid",
            path="model_content_json",
        ) from exc
    if not isinstance(context, dict):
        raise _ProactiveGroundingViolation(
            code="proactive_grounding_context_invalid",
            path="model_content_json",
        )
    del context
    try:
        return bind_proactive_world_claims(draft=draft, request=request)
    except ValueError as exc:
        message = str(exc)
        if "Context" in message:
            raise _ProactiveGroundingViolation(
                code="proactive_grounding_context_invalid",
                path="model_content_json",
            ) from exc
        raise _ProactiveGroundingViolation(
            code="proactive_world_claim_source_lane_mismatch",
            path="world_claims[].source_refs",
        ) from exc
def _proactive_source_review_raw(draft: ProactiveDraft) -> str:
    if not draft.beats:
        raise ValueError("proactive source review requires visible beats")
    value: dict[str, object] = {
        "timing_choice": draft.timing_choice,
        "beats": [item.model_dump(mode="json") for item in draft.beats],
        "stance": draft.stance,
        "brief_rationale": draft.brief_rationale,
        "impulse_summary": draft.impulse_summary,
        "confidence": draft.confidence,
        "world_claims": [claim.model_dump(mode="json") for claim in draft.world_claims],
    }
    if draft.timing_choice == "later":
        value.update(
            {
                "delay_seconds": draft.delay_seconds,
                "expires_after_seconds": draft.expires_after_seconds,
            }
        )
    return _canonical(value)
class _ProactiveSourceBindingError(ValueError):
    """A claimed proactive opportunity no longer binds committed authority."""
_PROACTIVE_INTERIOR_PASSTHROUGH_FAILURES = frozenset(
    {
        "role_faculty_unavailable",
        "provider_rejection",
        "required_tool_choice_unsupported",
        "authored_expression_reselection_invalid",
        "recall_choice_reselection_invalid",
        "affect_target_reselection_invalid",
        "proactive_claim_binding_invalid",
    }
)
_PROACTIVE_INTERIOR_RESELECTION_FAILURES = frozenset(
    {
        "authored_expression_reselection_invalid",
        "recall_choice_reselection_invalid",
        "affect_target_reselection_invalid",
        "role_result_schema_invalid",
        "role_result_not_json",
        "invalid_role_result",
        "invalid_role_result_after_correction",
    }
)
def map_character_interior_proactive_failure(failure: str) -> str:
    if failure in _PROACTIVE_INTERIOR_PASSTHROUGH_FAILURES:
        return failure
    if failure in _PROACTIVE_INTERIOR_RESELECTION_FAILURES:
        return "authored_expression_reselection_invalid"
    if "timeout" in failure:
        return "authored_subcall_timeout"
    return "authored_subcall_exception"
class _CharacterInteriorProactiveTransport:
    VERSION = "character-interior-proactive.1"
    def __init__(
        self,
        *,
        character_interior: CharacterInterior,
        world_id: str,
        actor_ref: str,
        target: str,
        expression_capabilities: ExpressionDraftCapabilities,
        identity_frame: CompanionIdentityFrame | None = None,
        source_closure_reviewer=None,
        report_relative_reviewer=None,
        visible_source_review_required: bool = False,
        counterpart_actor_ref: str | None = None,
        **_unused,
    ) -> None:
        del _unused
        if not world_id or not actor_ref or not target:
            raise ValueError("Interior proactive transport binding is incomplete")
        self._interior = character_interior
        self._world_id = world_id
        self._actor_ref = actor_ref
        self._target = target
        self._counterpart_actor_ref = counterpart_actor_ref
        self._capabilities = expression_capabilities
        self._identity_frame = identity_frame
        self._source_closure_reviewer = source_closure_reviewer
        self._report_relative_reviewer = report_relative_reviewer
        self._inventory_model = None
        self._visible_source_review_required = visible_source_review_required
        StructuredRoleToolContracts.precompile_proactive(
            expression_capabilities=expression_capabilities.prompt_value(),
        )
    def has_hedge_provider(self, _request: ModelInput) -> bool:
        return False
    async def prepare(
        self,
        *,
        attempt_id: str,
        trigger_ref: str,
        source_refs: tuple[str, ...],
        cursor: ProjectionCursor,
        model_content_json: str,
    ) -> None:
        try:
            context = json.loads(model_content_json)
            logical_time = datetime.fromisoformat(context["logical_time"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("proactive Interior opportunity lacks pinned logical time") from exc
        if logical_time.tzinfo is None or logical_time.utcoffset() is None:
            raise ValueError("proactive Interior logical time must be timezone-aware")
        if not source_refs or trigger_ref not in source_refs:
            raise ValueError("proactive Interior opportunity lacks trigger evidence")
        capability = self._capability_from_parts(
            attempt_id=attempt_id,
            trigger_ref=trigger_ref,
            source_refs=source_refs,
            model_content_json=model_content_json,
        )
        await self._interior.project(
            self._opportunity(
                attempt_id=attempt_id,
                trigger_ref=trigger_ref,
                source_refs=source_refs,
                cursor=cursor,
                logical_time=logical_time,
                capability=capability,
            )
        )
    def visible_review_protocol(self):
        faculty = self._interior._registry.for_purpose("proactive_contact")  # noqa: SLF001
        operation = getattr(faculty, "visible_review_protocol", None)
        return operation() if callable(operation) else None
    def ordinary_text_review_mode(self):
        faculty = self._interior._registry.for_purpose("proactive_contact")  # noqa: SLF001
        operation = getattr(faculty, "ordinary_text_review_mode", None)
        return operation() if callable(operation) else "blocking"
    def source_closure_review_enabled(self) -> bool:
        return self._visible_source_review_required or self._source_closure_reviewer is not None or self._inventory_model is not None
    async def recover(self, request: ModelInput, failure_code: str) -> ModelOutput:
        del failure_code
        return await self.propose(request)
    async def propose(self, request: ModelInput) -> ModelOutput:
        try:
            context = json.loads(request.model_content_json)
            logical_time = datetime.fromisoformat(context["logical_time"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("proactive Interior opportunity lacks pinned logical time") from exc
        if logical_time.tzinfo is None or logical_time.utcoffset() is None:
            raise ValueError("proactive Interior logical time must be timezone-aware")
        source_refs = tuple(dict.fromkeys(item.ref_id for item in request.trigger_evidence))
        if not source_refs or request.trigger_ref not in source_refs:
            raise ValueError("proactive Interior opportunity lacks trigger evidence")
        capability = self._capability(request=request, source_refs=source_refs)
        opportunity_identity = self._opportunity_identity(
            trigger_ref=request.trigger_ref,
            source_refs=source_refs,
        )
        from .character_interior.inbound_appraisal_wire import (
            use_verified_proactive_counterpart,
        )
        from .character_interior.contracts import (
            chat_disclosure_ledger_scope,
            lookup_chat_disclosure_ledger,
        )
        proactive_cursor = ProjectionCursor(
            world_revision=request.evaluated_world_revision,
            deliberation_revision=request.evaluated_deliberation_revision,
            ledger_sequence=request.evaluated_ledger_sequence,
        )
        with (
            use_verified_proactive_counterpart(self._counterpart_actor_ref),
            chat_disclosure_ledger_scope(
                lookup_chat_disclosure_ledger(
                    world_id=self._world_id,
                    cursor=proactive_cursor,
                ),
                world_id=self._world_id,
            ),
        ):
            decision = await self._interior.consider(
                self._opportunity(
                    attempt_id=request.attempt_id,
                    trigger_ref=request.trigger_ref,
                    source_refs=source_refs,
                    cursor=proactive_cursor,
                    logical_time=logical_time,
                    capability=capability,
                )
            )
            if decision.status == "technical_failure":
                failure = decision.failure_code or "unknown"
                mapped = map_character_interior_proactive_failure(failure)
                if self._visible_source_review_required and failure in {
                    "source_review_exception", "source_review_timeout",
                }:
                    mapped = failure
                consume = getattr(self._interior, "_consume_role_failure_evidence", None)
                evidence = (
                    consume(
                        inner_turn_id=decision.inner_turn_id,
                        failure_code=failure,
                    )
                    if callable(consume)
                    else None
                )
                cause = RuntimeError("character Interior proactive failure: " + failure)
                if evidence is None:
                    raise ValidationTechnicalFailure(mapped) from cause
                raise ValidationTechnicalFailure(
                    mapped,
                    model_call_id=evidence.model_call_id,
                    request_hash=evidence.request_hash,
                    attempted_model_id=evidence.attempted_model_id,
                    attempted_model_version=evidence.attempted_model_version,
                    usage=evidence.usage,  # type: ignore[arg-type]
                    provider_subcall_audits=evidence.provider_subcall_audits,  # type: ignore[arg-type]
                    authored_candidate_audits=evidence.authored_candidate_audits,  # type: ignore[arg-type]
                    physical_provider_audits=evidence.physical_provider_audits,  # type: ignore[arg-type]
                    original_failure_code=evidence.original_failure_code,
                    failure_detail=evidence.failure_detail,
                    rejected_raw_hash=evidence.rejected_raw_hash,
                    rejected_raw_excerpt=evidence.rejected_raw_excerpt,
                ) from cause
            if decision.status != "decided" or decision.decision is None:
                raise ValueError(
                    "proactive Interior result lacks an explicit decision payload"
                )
            if self._visible_source_review_required:
                from .visible_source_proactive import restore_output
                output = restore_output(decision=decision, request=request)
                return output.model_copy(update={
                    "character_interior_lineage": recorded_character_interior_lineage(
                        decision, purpose="proactive_contact",
                        subject_ref=decision.opportunity_ref,
                        capability_ref=capability.capability_ref,
                        causal_opportunity=opportunity_identity,
                    )
                })
            draft = self._draft(decision=decision)
            try:
                draft = _validate_proactive_grounding(draft=draft, request=request)
            except _ProactiveGroundingViolation as violation:
                if violation.code == "proactive_grounding_context_invalid":
                    raise
                grounding = "rejected"
            else:
                grounding = await self._grounding_outcome(draft=draft, request=request)
            proposal = _materialize_interior_proactive_draft(
                draft=draft,
                request=request,
                target=self._target,
                expression_capabilities=self._capabilities,
                grounding_outcome=grounding,
            )
            lineage = decision.author_lineage
            if lineage is None:
                raise ValueError("proactive Interior decision lacks author lineage")
            return ModelOutput(
                model_id=lineage.model_id,
                model_version=lineage.model_version,
                raw_proposal=proposal.model_dump(mode="json"),
                winning_model_call_id=lineage.model_call_id,
                winning_request_hash=lineage.request_hash.removeprefix("sha256:"),
                character_interior_lineage=recorded_character_interior_lineage(
                    decision,
                    purpose="proactive_contact",
                    subject_ref=decision.opportunity_ref,
                    capability_ref=capability.capability_ref,
                    causal_opportunity=opportunity_identity,
                ),
            )
    def _capability(
        self,
        *,
        request: ModelInput,
        source_refs: tuple[str, ...],
    ) -> _InteriorCapabilityManifest:
        manifest = self._capability_from_parts(
            attempt_id=request.attempt_id,
            trigger_ref=request.trigger_ref,
            source_refs=source_refs,
            model_content_json=request.model_content_json,
            trigger_message=request.trigger_message,
        )
        if not self._visible_source_review_required:
            return manifest
        from .visible_source_proactive import CAPABILITY_PREFIX, qualify_capability
        payload = qualify_capability(
            payload=manifest.payload, request=request,
            world_id=self._world_id, actor_ref=self._actor_ref,
        )
        raw = _canonical(payload)
        hashed = hashlib.sha256(raw.encode()).hexdigest()
        return _InteriorCapabilityManifest(
            capability_ref=CAPABILITY_PREFIX + hashed,
            capability_kind="proactive_contact", payload_json=raw,
            payload_hash="sha256:" + hashed, source_refs=source_refs,
        )
    def _capability_from_parts(
        self,
        *,
        attempt_id: str,
        trigger_ref: str,
        source_refs: tuple[str, ...],
        model_content_json: str,
        trigger_message: TriggerMessage | None = None,
    ) -> _InteriorCapabilityManifest:
        payload = {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": self._capabilities.prompt_value(),
            "source_opportunity": _proactive_source_frame(model_content_json),
            "target_ref": self._target,
        }
        if isinstance(self._counterpart_actor_ref, str) and self._counterpart_actor_ref:
            payload["counterpart_ref"] = self._counterpart_actor_ref
        payload["world_claim_source_lanes"] = compile_proactive_world_claim_source_lanes(
            model_content_json=model_content_json, trigger_ref=trigger_ref,
            trigger_message=trigger_message,
        ).model_dump(mode="json")
        payload_json = _canonical(payload)
        return _InteriorCapabilityManifest(
            capability_ref=f"capability:proactive:{attempt_id}",
            capability_kind="proactive_contact",
            payload_json=payload_json,
            payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
            source_refs=source_refs,
        )
    def _opportunity(
        self,
        *,
        attempt_id: str,
        trigger_ref: str,
        source_refs: tuple[str, ...],
        cursor: ProjectionCursor,
        logical_time: datetime,
        capability: _InteriorCapabilityManifest,
    ) -> InteriorOpportunity:
        opportunity_identity = self._opportunity_identity(
            trigger_ref=trigger_ref,
            source_refs=source_refs,
        )
        return InteriorOpportunity(
            opportunity_ref=opportunity_identity.opportunity_ref,
            inner_turn_ref=attempt_id,
            world_id=self._world_id,
            actor_ref=self._actor_ref,
            trigger_ref=trigger_ref,
            cursor=cursor,
            logical_time=logical_time,
            purpose="proactive_contact",
            source_refs=source_refs,
            capability_manifest=capability,
            context_note=(
                "A source-bound proactive contact opportunity is due; the character "
                "freely owns now, later, silent, wording, message count, and whether "
                "this turn also opens or updates lasting Affect."
            ),
            occasion=mint_quiet_gap(
                source_event_ref=trigger_ref,
                created_at=logical_time,
                merge_key=attempt_id,
            ),
        )
    def _opportunity_identity(
        self,
        *,
        trigger_ref: str,
        source_refs: tuple[str, ...],
    ):
        return CausalOpportunityRuntime(
            world_id=self._world_id,
            actor_ref=self._actor_ref,
            purpose="proactive_contact",
        ).identity_for_refs(source_refs, epoch=trigger_ref)
    def _draft(self, *, decision) -> ProactiveDraft:
        return proactive_draft_from_role_result(
            decision=decision, expression_capabilities=self._capabilities
        )
    async def _grounding_outcome(
        self,
        *,
        draft: ProactiveDraft,
        request: ModelInput,
    ) -> Literal["not_required", "accepted", "rejected"]:
        if not draft.beats:
            return "not_required"
        if self._source_closure_reviewer is None:
            return "not_required"
        result = await review_expression_with_candidate_external_coverage(
            reviewer=self._source_closure_reviewer,
            inventory_model=None,
            report_relative_reviewer=self._report_relative_reviewer,
            request=request,
            raw=_proactive_source_review_raw(draft),
            identity_frame=self._identity_frame,
            model_visible_context_json=request.model_content_json,
            allow_report_relative_adjudication=True,
        )
        if result.review is None:
            return "not_required"
        return "accepted" if result.review.decision == "supported" else "rejected"
def proactive_draft_from_role_result(*, decision, expression_capabilities) -> ProactiveDraft:
    outer = decision.decision
    if (
        not isinstance(outer, dict)
        or outer.get("contract") != "character-interior-purpose-decision.1"
        or outer.get("purpose") != "proactive_contact"
    ):
        raise ValueError("proactive Interior decision envelope is invalid")
    raw = outer.get("payload")
    if not isinstance(raw, dict) or raw.get("contract") != (
        "character-interior-proactive-contact-decision.1"
    ):
        raise ValueError("proactive Interior decision payload is invalid")
    if not decision.summary:
        raise ValueError("proactive Interior private turn state is out of bounds")
    attended = tuple(decision.attended_source_refs[:8])
    value = dict(raw)
    value.pop("contract")
    value["private_turn_state"] = {
        "inner_state_summary": decision.summary,
        "attended_source_refs": list(attended),
    }
    normalized = bind_proactive_expression_wire(normalize_expression_draft_wire(value))
    draft = ProactiveDraft.model_validate_json(_canonical(normalized), strict=True)
    validate_expression_draft_capabilities(
        draft=draft,
        capabilities=expression_capabilities,
        provider_message_id=None,
    )
    return draft
def _proactive_appraisal_raw(*, draft: ProactiveDraft) -> str | None:
    if draft.appraisal_draft is not None:
        return json.dumps(draft.appraisal_draft, ensure_ascii=False, separators=(",", ":"))
    return None
def _materialize_interior_proactive_draft(
    *,
    draft: ProactiveDraft,
    request: ModelInput,
    target: str,
    expression_capabilities: ExpressionDraftCapabilities,
    grounding_outcome: Literal["not_required", "accepted", "rejected"],
) -> DecisionProposal:
    try:
        validate_expression_private_turn_state(
            value=draft.model_dump(mode="json"),
            request=request,
            capabilities=expression_capabilities,
        )
    except PrivateTurnStateValidationError as exc:
        if exc.code != "private_turn_state.unpinned_source" or draft.private_turn_state is None:
            raise
        draft = draft.model_copy(
            update={
                "private_turn_state": draft.private_turn_state.model_copy(
                    update={"attended_source_refs": ()}
                )
            }
        )
        validate_expression_private_turn_state(
            value=draft.model_dump(mode="json"),
            request=request,
            capabilities=expression_capabilities,
        )
    identity_draft = draft.model_dump(mode="json")
    identity_draft.pop("private_turn_state", None)
    identity = _digest(
        {
            "contract": "character-interior-proactive-materialization.1",
            "capability_profile": expression_capabilities.profile_id,
            "call_id": request.call_id,
            "trigger_ref": request.trigger_ref,
            "world_revision": request.evaluated_world_revision,
            "draft": identity_draft,
        }
    )
    source_kind = _proactive_source_kind(request.model_content_json)
    source_evidence = next(
        (
            item
            for item in request.trigger_evidence
            if item.ref_id == request.trigger_ref and item.source_world_revision is not None
        ),
        None,
    )
    if source_kind is None or source_evidence is None:
        raise ValueError("proactive Interior draft lacks verified source authority")
    decision = ProactiveOpportunityDecision(
        source_kind=source_kind,
        source_event_ref=source_evidence.ref_id,
        source_payload_hash=source_evidence.immutable_hash,
        source_world_revision=source_evidence.source_world_revision,
        disposition=(
            "grounding_rejected"
            if grounding_outcome == "rejected"
            else {
                "now": "engage_now",
                "later": "engage_later",
                "silent": "silent_after_consideration",
            }[draft.timing_choice]
        ),
        decision_origin=("grounding_gate" if grounding_outcome == "rejected" else "model"),
    )
    evidence_by_ref = {item.ref_id: item for item in request.trigger_evidence}
    effective_media_source_refs = draft.media_source_refs
    if draft.media_source_refs:
        try:
            media_evidence = _bound_context_event_evidence(
                cited=set(draft.media_source_refs),
                request=request,
            )
        except ValueError:
            media_evidence = ()
        for item in media_evidence:
            evidence_by_ref.setdefault(item.ref_id, item)
        effective_media_source_refs = tuple(
            ref for ref in draft.media_source_refs if ref in evidence_by_ref
        )
    common = dict(
        proposal_id=f"proposal:proactive:{identity}",
        trigger_ref=request.trigger_ref,
        evaluated_world_revision=request.evaluated_world_revision,
        evidence_refs=tuple(evidence_by_ref.values()),
        confidence=draft.confidence,
        brief_rationale=draft.brief_rationale,
        private_turn_state=draft.private_turn_state,
        behavior_tendency=(
            "remain_silent"
            if draft.timing_choice == "silent"
            else "respond"
            if draft.timing_choice == "now"
            else "defer"
        ),
        stance=draft.stance,
        display_strategy=(
            "withhold_for_now" if draft.timing_choice == "silent" else "model_selected_expression"
        ),
        timing_choice=draft.timing_choice,
        proactive_opportunity_decision=decision,
        impulse_summary=draft.impulse_summary,
        proactive_grounding_outcome=grounding_outcome,
    )
    state_changes: tuple[TypedChange, ...] = ()
    appraisals = ()
    affect_tendencies = ()
    affect_decision: Literal["no_change", "propose"] = "no_change"
    appraisal_raw = _proactive_appraisal_raw(draft=draft)
    if appraisal_raw is not None:
        from .character_interior.inbound_appraisal_wire import (
            _decision_proposal_from_draft as materialize_appraisal_proposal,
        )
        try:
            appraisal_proposal = materialize_appraisal_proposal(
                raw=appraisal_raw, request=request
            )
        except (TypeError, ValueError) as exc:
            if "relationship_signal requires a verified counterpart" in str(exc):
                raise
            appraisal_proposal = None
        if appraisal_proposal is not None:
            state_changes = tuple(
                item
                for item in appraisal_proposal.proposed_changes
                if item.kind
                in {
                    "appraisal_transition",
                    "affect_transition",
                    "relationship_signal",
                    "relationship_commitment",
                }
            )
            appraisals = appraisal_proposal.appraisals
            affect_tendencies = appraisal_proposal.affect_tendencies
            affect_decision = appraisal_proposal.affect_decision
    common.update(
        appraisals=appraisals,
        affect_tendencies=affect_tendencies,
        affect_decision=affect_decision,
    )
    if draft.timing_choice == "silent" or grounding_outcome == "rejected":
        from .proposal_envelope import SilentRevisitSpec
        return DecisionProposal(
            **common,
            proposed_changes=state_changes,
            silent_revisit=(
                SilentRevisitSpec(
                    thought=draft.revisit.thought,
                    wait_seconds=draft.revisit.wait_seconds,
                    expires_after_seconds=draft.revisit.expires_after_seconds,
                )
                if draft.timing_choice == "silent"
                and grounding_outcome != "rejected"
                and draft.revisit is not None
                else None
            ),
        )
    due_window = None
    if draft.timing_choice == "later":
        assert draft.delay_seconds is not None and draft.expires_after_seconds is not None
        logical_time = datetime.fromisoformat(
            json.loads(request.model_content_json)["logical_time"]
        )
        due_window = (
            logical_time + timedelta(seconds=draft.delay_seconds),
            logical_time + timedelta(seconds=draft.expires_after_seconds),
        )
    change_id = f"change:proactive:{identity}"
    beat_drafts, intents = materialize_expression_plan_beats(
        draft=draft,
        identity=identity,
        namespace="proactive",
        change_id=change_id,
        target=target,
        provider_message_id=None,
        effective_windows=tuple(due_window for _ in draft.beats),
        text_now_action_kind="proactive_message",
    )
    plan_id = f"plan:proactive:{identity}"
    expression_payload: dict[str, object] = {
        "plan_id": plan_id,
        "overall_intent": "followup" if due_window else "proactive_message",
        "ordering_policy": "dependencies",
        "terminal_policy": "settle",
        "beat_drafts": beat_drafts,
        "response_expectation": (
            draft.response_expectation.model_dump(mode="json")
            if draft.response_expectation is not None
            else None
        ),
        "revisit": (
            draft.revisit.model_dump(mode="json") if draft.revisit is not None else None
        ),
        "proactive_source_plan_binding_v2": ProactiveExpressionPlanSourceBindingV2(
            source_kind=source_kind,
            source_event_ref=source_evidence.ref_id,
            source_payload_hash=source_evidence.immutable_hash,
            source_world_revision=source_evidence.source_world_revision,
            plan_id=plan_id,
            beat_payload_hashes=[intent.payload_hash for intent in intents],
            target_ref=target,
        ).model_dump(mode="json"),
        "world_claims": [item.model_dump(mode="json") for item in draft.world_claims],
        **(
            {
                "media_request": draft.media_request,
                "media_source_refs": list(effective_media_source_refs),
            }
            if draft.media_request != "none"
            else {}
        ),
    }
    if request.visible_source_requirement_json is not None:
        from .visible_source_runtime import REQUIRED_POLICY
        expression_payload["visible_source_review_policy"] = REQUIRED_POLICY
    if len(intents) == 1:
        expression_payload["proactive_source_binding"] = ProactiveExpressionSourceBinding(
            source_kind=source_kind,
            source_event_ref=source_evidence.ref_id,
            source_payload_hash=source_evidence.immutable_hash,
            source_world_revision=source_evidence.source_world_revision,
            response_payload_hash=intents[0].payload_hash,
            target_ref=target,
        ).model_dump(mode="json")
    change = TypedChange(
        change_id=change_id,
        kind="expression_plan_transition",
        target_id=plan_id,
        transition="accept",
        evidence_refs=(),
        payload=CanonicalTypedPayload.from_value(
            payload_schema="expression_plan_transition.v1",
            value=expression_payload,
        ),
    )
    return DecisionProposal(
        **common,
        proposed_changes=(*state_changes, change),
        action_intents=tuple(intents),
    )
def _proactive_source_kind(model_content_json: str) -> str | None:
    frame = _proactive_source_frame(model_content_json)
    kind = frame.get("source_kind") if frame is not None else None
    return kind if isinstance(kind, str) else None
def _proactive_source_frame(model_content_json: str) -> dict[str, object] | None:
    try:
        context = json.loads(model_content_json)
        items = context["slices"]["advisories"]["items"]
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(items, list):
        return None
    frames: list[dict[str, object]] = []
    for item in items:
        value = item.get("value") if isinstance(item, dict) else None
        if not isinstance(value, dict) or value.get("kind") != "proactive_opportunity":
            continue
        refs = value.get("candidate_refs")
        if not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], str):
            return None
        kind = refs[0].split(":", 1)[0]
        if kind in {
            "settled_world_event",
            "thread",
            "commitment",
            "spontaneous_contact",
            "ambient_presence",
            "long_silence",
            "post_silent",
            "situation_change",
            "expired_expectation",
            "revisit_intention",
            "private_impression",
            "later_expression_refresh",
        }:
            candidates = value.get("candidates")
            candidate = (
                candidates[0]
                if isinstance(candidates, list)
                and len(candidates) == 1
                and isinstance(candidates[0], dict)
                else None
            )
            guidance = candidate.get("value") if candidate is not None else None
            source_refs = value.get("source_refs")
            if not isinstance(guidance, str) or not isinstance(source_refs, list):
                return None
            frames.append(
                {
                    "source_kind": kind,
                    "candidate_ref": refs[0],
                    "guidance": guidance,
                    "source_refs": source_refs,
                }
            )
    return frames[0] if len(frames) == 1 else None
class ProactiveOpportunity(FrozenModel):
    source_kind: Literal[
        "settled_world_event",
        "thread",
        "commitment",
        "spontaneous_contact",
        "ambient_presence",
        "long_silence",
        "post_silent",
        "situation_change",
        "expired_expectation",
        "revisit_intention",
        "private_impression",
        "later_expression_refresh",
    ]
    source_id: str
    source_event_ref: str
    source_event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_world_revision: int = Field(ge=1)
    trace_id: str
    correlation_id: str
    created_at: datetime
    consideration_id: str | None = None
    consideration_epoch: int = Field(default=0, ge=0)
    scheduled_for: datetime | None = None
    cadence_reason_codes: tuple[str, ...] = ()
    retry_ordinal: int = Field(default=0, ge=0)
    stimulus_event_refs: tuple[str, ...] = ()
    authored_impulse_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    authored_outreach_thought: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
def _unique_committed_stimulus_refs(
    projection: object,
    stimulus_event_refs: tuple[str, ...],
) -> tuple[object, ...]:
    unique_ids = tuple(dict.fromkeys(stimulus_event_refs))
    wanted = unique_ids if len(unique_ids) <= 8 else (unique_ids[0], *unique_ids[-7:])
    by_event_id: dict[str, object] = {}
    for ref in getattr(projection, "committed_world_event_refs", ()):
        event_id = getattr(ref, "event_id", None)
        if isinstance(event_id, str) and event_id in wanted:
            by_event_id.setdefault(event_id, ref)
    return tuple(by_event_id[event_id] for event_id in wanted if event_id in by_event_id)
class ProactiveDeliberationTurn:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        capsule_compiler: ContextCapsuleCompiler,
        character_interior: CharacterInterior,
        router: ModelRouterAdapter,
        target: str,
        expression_capabilities: ExpressionDraftCapabilities,
        identity_frame: CompanionIdentityFrame | None = None,
        source_closure_reviewer=None,
        report_relative_reviewer=None,
        visible_source_review_required: bool = False,
        companion_actor_ref: str,
        counterpart_actor_ref: str | None = None,
        budget_policy: InteractiveTurnBudgetPolicy | None = None,
        **_unused,
    ) -> None:
        del _unused
        transport = _CharacterInteriorProactiveTransport(
            character_interior=character_interior,
            world_id=ledger.world_id,
            actor_ref=companion_actor_ref,
            target=target,
            expression_capabilities=expression_capabilities,
            identity_frame=identity_frame,
            source_closure_reviewer=source_closure_reviewer,
            report_relative_reviewer=report_relative_reviewer,
            visible_source_review_required=visible_source_review_required,
            counterpart_actor_ref=counterpart_actor_ref,
        )
        self._transport = transport
        deliberation = compose_production_deliberation(
            lane_id="proactive",
            router=router,
            main_model=transport,
            expression_action_kinds=expression_capabilities.action_kinds,
            visible_source_review_required=visible_source_review_required,
        )
        self._ledger = ledger
        self._capsules = capsule_compiler
        self._deliberation = deliberation
        self._actor = companion_actor_ref
        self._character_interior = character_interior
        self._budget_policy = budget_policy
        self._recorder = ProposalAuditRecorder(ledger=ledger)
        self._review_counterpart_actor_ref = counterpart_actor_ref if visible_source_review_required else None
    async def audit(
        self,
        *,
        opportunity: ProactiveOpportunity,
        cursor: ProjectionCursor,
        attempt_id: str | None = None,
    ) -> ProposalAuditCommit:
        stored = await self._lookup(opportunity.source_event_ref)
        committed_ref = await self._resolve_source_ref(
            event_id=opportunity.source_event_ref,
            at_world_revision=cursor.world_revision,
        )
        if (
            stored is None
            or committed_ref is None
            or committed_ref.payload_hash != opportunity.source_event_hash
            or committed_ref.world_revision != opportunity.source_world_revision
            or stored[1].ledger_sequence > cursor.ledger_sequence
        ):
            raise _ProactiveSourceBindingError("proactive source is not exact committed authority")
        projection = await self._project_at(cursor)
        event = stored[0]
        head = None
        if opportunity.source_kind == "settled_world_event":
            head = next(
                (
                    item
                    for item in projection.world_occurrences
                    if item.occurrence_id == opportunity.source_id
                ),
                None,
            )
            valid_source = (
                event.event_type == "WorldOccurrenceSettled"
                and head is not None
                and head.status == "settled"
                and head.visibility in {"public", "shareable"}
                and self._actor in head.participant_refs
                and head.settlement_event_ref == event.event_id
                and head.settlement_payload_hash == event.payload_hash
                and head.settlement_world_revision == opportunity.source_world_revision
            )
        elif opportunity.source_kind == "thread":
            head = next(
                (item for item in projection.threads if item.thread_id == opportunity.source_id),
                None,
            )
            transition = next(
                (
                    item
                    for item in reversed(projection.thread_transitions)
                    if head is not None
                    and item.thread_id == head.thread_id
                    and item.entity_revision == head.entity_revision
                    and item.values_after == head.values
                ),
                None,
            )
            valid_source = (
                event.event_type in {"ThreadOpened", "ThreadUpdated"}
                and head is not None
                and head.values.status == "open"
                and transition is not None
                and event.event_id in thread_due_schedule_sources(projection, thread=head)
            )
        elif opportunity.source_kind == "commitment":
            head = next(
                (
                    item
                    for item in projection.commitments
                    if item.commitment_id == opportunity.source_id
                ),
                None,
            )
            transition = next(
                (
                    item
                    for item in reversed(projection.commitment_transitions)
                    if head is not None
                    and item.commitment_id == head.commitment_id
                    and item.accepted_event_ref == event.event_id
                    and item.entity_revision <= head.entity_revision
                    and item.values_after.due_window == head.values.due_window
                    and item.values_after.status in {"open", "due"}
                ),
                None,
            )
            valid_source = (
                event.event_type in {"PrivateCommitmentOpened", "PrivateCommitmentDue"}
                and head is not None
                and head.values.status in {"open", "due"}
                and transition is not None
                and transition.accepted_event_ref == event.event_id
            )
        elif opportunity.source_kind == "spontaneous_contact":
            message = next(
                (
                    item
                    for item in projection.message_observations
                    if item.observation_id == opportunity.source_id
                ),
                None,
            )
            valid_source = (
                event.event_type == "ObservationRecorded"
                and message is not None
                and message.world_revision == opportunity.source_world_revision
                and projection.message_observations[-1] == message
            )
        elif opportunity.source_kind == "expired_expectation":
            expired = expired_unanswered_expectation(
                projection, source_plan_id=opportunity.source_id
            )
            valid_source = (
                event.event_type == "ExecutionReceiptRecorded"
                and expired is not None
                and expired.plan_id == opportunity.source_id
                and expired.receipt_event_id == opportunity.source_event_ref
            )
        elif opportunity.source_kind == "revisit_intention":
            leftover = due_unfinished_revisit(
                projection, source_plan_id=opportunity.source_id
            )
            valid_source = (
                event.event_type == "ExecutionReceiptRecorded"
                and leftover is not None
                and leftover.plan_id == opportunity.source_id
                and leftover.receipt_event_id == opportunity.source_event_ref
            )
        elif opportunity.source_kind == "ambient_presence":
            valid_source = event.event_type == "ClockAdvanced"
        elif opportunity.source_kind == "long_silence":
            valid_source = event.event_type == "ClockAdvanced"
        elif opportunity.source_kind == "post_silent":
            prior_process = next(
                (
                    item
                    for item in projection.trigger_processes
                    if item.process_kind == "proactive_action_deliberation"
                    and item.trigger_id == opportunity.source_id
                    and item.state == "terminal"
                    and item.runtime_outcome_ref == "proactive:silent"
                    and item.source_evidence_ref == event.event_id
                ),
                None,
            )
            completion = await self._find_trigger_completion(opportunity.source_id)
            completion_payload = completion.payload() if completion is not None else {}
            valid_source = (
                event.event_type == "ClockAdvanced"
                and prior_process is not None
                and completion is not None
                and completion_payload.get("trigger_id") == opportunity.source_id
                and completion_payload.get("runtime_outcome_ref") == "proactive:silent"
                and completion.causation_id == event.event_id
            )
        elif opportunity.source_kind == "situation_change":
            is_authored_impulse = (
                (opportunity.consideration_id or "").startswith(
                    AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX
                )
                or AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON
                in opportunity.cadence_reason_codes
            )
            if is_authored_impulse:
                valid_source = (
                    event.event_type in AUTHORED_OUTREACH_SOURCE_EVENT_TYPES
                    and opportunity.stimulus_event_refs == (event.event_id,)
                    and committed_ref.world_revision <= cursor.world_revision
                    and isinstance(opportunity.authored_outreach_thought, str)
                    and bool(opportunity.authored_outreach_thought.strip())
                    and (
                        event.event_type not in _ACTOR_SCOPED_SITUATION_EVENT_TYPES
                        or situation_stimulus_is_observable(
                            projection=projection,
                            event=event,
                            actor_ref=self._actor,
                        )
                    )
                )
            else:
                stimulus_refs = tuple(
                    next(
                        (
                            ref
                            for ref in projection.committed_world_event_refs
                            if ref.event_id == stimulus_ref
                        ),
                        None,
                    )
                    for stimulus_ref in opportunity.stimulus_event_refs
                )
                stimulus_events: list[WorldEvent | None] = []
                for ref in stimulus_refs:
                    located = await self._lookup(ref.event_id) if ref is not None else None
                    stimulus_events.append(located[0] if located is not None else None)
                anchor_ref = stimulus_refs[0] if stimulus_refs else None
                tail_refs = stimulus_refs[1:] if len(stimulus_refs) > 1 else ()
                in_window_tail = [
                    ref
                    for ref in tail_refs
                    if ref is not None
                    and anchor_ref is not None
                    and ref.world_revision > anchor_ref.world_revision
                ]
                carried_tail = [
                    ref
                    for ref in tail_refs
                    if ref is not None
                    and anchor_ref is not None
                    and ref.world_revision < anchor_ref.world_revision
                ]
                valid_source = (
                    event.event_type in SITUATION_STIMULUS_EVENT_TYPES
                    and bool(opportunity.stimulus_event_refs)
                    and opportunity.stimulus_event_refs[0] == event.event_id
                    and len(set(opportunity.stimulus_event_refs))
                    == len(opportunity.stimulus_event_refs)
                    and anchor_ref is not None
                    and all(ref is not None for ref in stimulus_refs)
                    and all(item is not None for item in stimulus_events)
                    and tuple(in_window_tail) + tuple(carried_tail) == tuple(tail_refs)
                    and all(
                        left.world_revision < right.world_revision
                        for left, right in zip(
                            in_window_tail,
                            in_window_tail[1:],
                            strict=False,
                        )
                    )
                    and all(
                        left.world_revision < right.world_revision
                        for left, right in zip(
                            carried_tail,
                            carried_tail[1:],
                            strict=False,
                        )
                    )
                    and anchor_ref.event_type in SITUATION_STIMULUS_EVENT_TYPES
                    and anchor_ref.world_revision <= cursor.world_revision
                    and all(
                        ref.event_type in SITUATION_STIMULUS_EVENT_TYPES
                        and ref.world_revision <= cursor.world_revision
                        and event.logical_time
                        <= ref.logical_time
                        < event.logical_time + timedelta(minutes=10)
                        for ref in in_window_tail
                    )
                    and all(
                        ref.event_type == "ExternalPerceptionRecorded"
                        and ref.world_revision <= cursor.world_revision
                        and event.logical_time - CARRIED_PERCEPTION_WINDOW
                        <= ref.logical_time
                        <= event.logical_time
                        for ref in carried_tail
                    )
                    and all(
                        item is not None
                        and situation_stimulus_is_observable(
                            projection=projection,
                            event=item,
                            actor_ref=self._actor,
                        )
                        for item in stimulus_events
                    )
                )
        elif opportunity.source_kind == "private_impression":
            valid_source = private_impression_source_binds_head(
                projection=projection, event=event, opportunity=opportunity
            )
        elif opportunity.source_kind == "later_expression_refresh":
            valid_source = later_refresh_source_binds_head(
                projection=projection, event=event, opportunity=opportunity
            )
        else:
            valid_source = False
        if not valid_source:
            raise _ProactiveSourceBindingError(
                "proactive source does not bind the current domain head"
            )
        opportunity_context = _proactive_opportunity_context(
            opportunity=opportunity,
            event=event,
            head=head,
            projection=projection,
            identity_frame=getattr(self._transport, "_identity_frame", None),
        )
        context_trigger_ref = opportunity.source_event_ref
        query = query_from_projection(
            projection, actor_ref=self._actor, trigger_ref=context_trigger_ref
        )
        if opportunity.source_kind == "situation_change":
            evidence_refs = _unique_committed_stimulus_refs(
                projection, opportunity.stimulus_event_refs
            )
            bounded_stimulus_event_refs = tuple(ref.event_id for ref in evidence_refs)
        else:
            hitch_refs = (
                _unique_committed_stimulus_refs(
                    projection, opportunity.stimulus_event_refs
                )
                if opportunity.stimulus_event_refs
                else ()
            )
            evidence_refs = (committed_ref, *hitch_refs)
            bounded_stimulus_event_refs = tuple(ref.event_id for ref in hitch_refs)
        advisory = InnerAdvisoryProjection(
            advisory_id="advisory:proactive:" + _digest(opportunity.model_dump(mode="json")),
            kind="proactive_opportunity",
            source_refs=(
                bounded_stimulus_event_refs
                if opportunity.source_kind == "situation_change"
                else (
                    (opportunity.source_event_ref, *bounded_stimulus_event_refs)
                    if bounded_stimulus_event_refs
                    else (opportunity.source_event_ref,)
                )
            ),
            candidate_refs=(f"{opportunity.source_kind}:{opportunity.source_id}",),
            candidates=(
                InnerAdvisoryCandidate(
                    candidate_ref=f"{opportunity.source_kind}:{opportunity.source_id}",
                    value=_proactive_advisory_value(
                        opportunity_context=opportunity_context,
                        source_kind=opportunity.source_kind,
                    ),
                    weight_bp=10_000,
                    confidence_bp=10_000,
                ),
            ),
            confidence_bp=10_000,
            expiry=(projection.logical_time or stored[0].logical_time) + timedelta(days=1),
            producer_version="proactive-opportunity-matrix.1",
        )
        try:
            invitation_advisories = pending_shared_private_invitation_advisories(projection)
        except (TypeError, ValueError):
            invitation_advisories = ()
        capsule = await asyncio.to_thread(
            self._capsules.compile_for_deliberation_with_advisories,
            query,
            (advisory, *invitation_advisories),
            model_content_profile="proactive_decision",
        )
        resolved_attempt_id = attempt_id or "attempt:proactive:" + _digest(
            {
                "trigger": opportunity.source_event_ref,
                "cursor": cursor.model_dump(mode="json"),
            }
        )
        trigger_evidence = tuple(
            ProposalEvidenceRef(
                ref_id=ref.event_id,
                evidence_kind="committed_world_event",
                source_world_revision=ref.world_revision,
                immutable_hash="sha256:" + ref.payload_hash,
            )
            for ref in evidence_refs
        )
        try:
            await self._transport.prepare(
                attempt_id=resolved_attempt_id,
                trigger_ref=opportunity.source_event_ref,
                source_refs=tuple(ref.ref_id for ref in trigger_evidence),
                cursor=cursor,
                model_content_json=capsule.capsule.model_content_json,
            )
        except Exception:
            _LOG.debug("proactive Interior projection warmup deferred", exc_info=True)
        result = await self._deliberation.deliberate(
            capsule,
            attempt_id=resolved_attempt_id,
            trigger_evidence=trigger_evidence,
            visible_review_participants=(VisibleReviewParticipantBinding(
                contract="visible-review-participant-binding.1",
                world_id=self._ledger.world_id, actor_ref=self._actor,
                counterpart_actor_ref=self._review_counterpart_actor_ref,
                capsule_id=capsule.capsule.capsule_id, trigger_ref=opportunity.source_event_ref,
                world_revision=cursor.world_revision, deliberation_revision=cursor.deliberation_revision,
                ledger_sequence=cursor.ledger_sequence,
            ) if self._review_counterpart_actor_ref is not None else None),
            budget=(self._budget_policy.start() if self._budget_policy is not None else None),
        )
        projection_time = projection.logical_time or stored[0].logical_time
        context = ProposalAuditContext(
            world_id=self._ledger.world_id,
            trigger_ref=opportunity.source_event_ref,
            logical_time=projection_time,
            created_at=projection_time,
            actor=self._actor,
            source="world-runtime:proactive-turn",
            trace_id=opportunity.trace_id,
            causation_id=opportunity.source_event_ref,
            correlation_id=opportunity.correlation_id,
            evaluated_world_revision=cursor.world_revision,
            expected_commit_world_revision=cursor.world_revision,
            expected_deliberation_revision=cursor.deliberation_revision,
            expected_ledger_sequence=cursor.ledger_sequence,
        )
        try:
            if self._ledger.blocks_event_loop:
                return await asyncio.to_thread(self._recorder.record, result, context)
            return self._recorder.record(result, context)
        except (ConcurrencyConflict, IdempotencyConflict):
            raise
    async def _lookup(self, event_id: str):
        return (
            await asyncio.to_thread(self._ledger.lookup_event_commit, event_id)
            if self._ledger.blocks_event_loop
            else self._ledger.lookup_event_commit(event_id)
        )
    async def _find_trigger_completion(self, trigger_id: str):
        finder = getattr(self._ledger, "find_trigger_completion", None)
        if not callable(finder):
            return None
        return (
            await asyncio.to_thread(finder, trigger_id)
            if self._ledger.blocks_event_loop
            else finder(trigger_id)
        )
    async def _project_at(self, cursor: ProjectionCursor):
        return (
            await asyncio.to_thread(self._ledger.project_at, cursor)
            if self._ledger.blocks_event_loop
            else self._ledger.project_at(cursor)
        )
    async def _resolve_source_ref(self, *, event_id: str, at_world_revision: int):
        if self._ledger.blocks_event_loop:
            resolved = await asyncio.to_thread(
                self._ledger.resolve_committed_event_refs,
                (event_id,),
                at_world_revision=at_world_revision,
            )
        else:
            resolved = self._ledger.resolve_committed_event_refs(
                (event_id,), at_world_revision=at_world_revision
            )
        return resolved.get(event_id)
class ProactiveActionRunResult(FrozenModel):
    status: Literal[
        "idle",
        "opened",
        "owned_elsewhere",
        "silent",
        "grounding_rejected",
        "authorized",
        "failed_safe",
        "budget_exhausted",
        "stale",
        "completed_existing",
        "retry_wait",
    ]
    source_ref: str | None = None
    proposal_id: str | None = None
    action_id: str | None = None
    authorized_action_ids: tuple[str, ...] = ()
    reason_code: str | None = None
    next_retry_at: datetime | None = None
    retry_ordinal: int = Field(default=0, ge=0)
class ProactiveTechnicalRetryState(FrozenModel):
    consideration_id: str
    trigger_ref: str
    source_evidence_ref: str
    retry_ordinal: int = Field(ge=1)
    consecutive_technical_failures: int = Field(ge=1)
    last_failed_at: datetime
    next_retry_at: datetime
    last_failure_code: str | None = None
    last_failure_world_revision: int = Field(ge=1)
    retry_process_state: Literal["pending", "open", "claimed"] = "pending"
class ProactiveActionRuntime:
    PROCESS_KIND = "proactive_action_deliberation"
    FAILURE_BACKOFF_SECONDS = TECHNICAL_RETRY_BACKOFF_SECONDS
    _RETIRED_BINDER_FAILURE_CODES = frozenset(
        {
            "proactive_claim_binding_invalid",
            "backup_proactive_claim_binding_invalid",
        }
    )
    _RETIRED_BINDER_MODEL_VERSIONS = frozenset({"proactive-draft-adapter.1"})
    _TERMINAL_VALIDATION_FAILURE_CODES = frozenset(
        {
            "source_review_timeout",
            "source_review_exception",
            "authored_subcall_timeout",
            "authored_subcall_exception",
            "role_faculty_unavailable",
            "provider_rejection",
            "required_tool_choice_unsupported",
            "recall_choice_reselection_invalid",
            "authored_expression_reselection_invalid",
            "proactive_claim_binding_invalid",
            "affect_target_reselection_invalid",
            "inventory_invalid",
            "coverage_invalid",
        }
    )
    _NON_RETRYABLE_VALIDATION_FAILURE_CODES = frozenset(
        {
            "authored_expression_reselection_invalid",
            "recall_choice_reselection_invalid",
            "proactive_claim_binding_invalid",
            "affect_target_reselection_invalid",
            "inventory_invalid",
            "coverage_invalid",
            "required_tool_choice_unsupported",
        }
    )
    _SEMANTIC_TERMINAL_OUTCOMES = frozenset(
        {
            "proactive:silent",
            "proactive:grounding-rejected",
        }
    )
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        turn: ProactiveDeliberationTurn,
        batch_issuer: AcceptedLedgerBatchIssuer,
        policy: ExpressionPlanBudgetPolicy,
        owner_id: str,
        lease_seconds: int = 120,
        social_initiative: SocialInitiativeCompiler | None = None,
        immediate_emotion_worker=None,
        inbound_relationship_worker=None,
        outreach_impulse_store: CharacterOutreachImpulseStore | None = None,
    ) -> None:
        if not owner_id or lease_seconds <= 0 or policy.category != "proactive":
            raise ValueError("proactive runtime requires owner, lease, and proactive budget policy")
        self.ledger = ledger
        self._turn = turn
        self._recorder = ExpressionPlanAtomicRecorder(batch_issuer=batch_issuer)
        self._policy = policy
        self._owner = owner_id
        self._lease_seconds = lease_seconds
        self._social_initiative = social_initiative
        self._emotion_worker = immediate_emotion_worker
        self._relationship_worker = inbound_relationship_worker
        self._outreach_impulse_store = outreach_impulse_store
    async def advance_due_once(self) -> ProactiveActionRunResult:
        projection = await self._project()
        opportunity = await self._next_opportunity(projection)
        if opportunity is None:
            return ProactiveActionRunResult(status="idle")
        projection = await self._project()
        checked_considerations: set[str] = set()
        while True:
            consideration_id = self._consideration_id(opportunity)
            retry_ordinal, next_retry_at = self._retry_state(
                projection=projection,
                opportunity=opportunity,
                consideration_id=consideration_id,
            )
            logical_time = projection.logical_time or opportunity.created_at
            if next_retry_at is not None and logical_time < next_retry_at:
                checked_considerations.add(consideration_id)
                alternate = await self._next_opportunity(
                    projection,
                    excluded_consideration_ids=frozenset(checked_considerations),
                )
                if alternate is not None:
                    opportunity = alternate
                    continue
                return ProactiveActionRunResult(
                    status="retry_wait",
                    source_ref=opportunity.source_event_ref,
                    reason_code="proactive.technical_failure_backoff",
                    next_retry_at=next_retry_at,
                    retry_ordinal=retry_ordinal,
                )
            break
        opportunity = opportunity.model_copy(update={"retry_ordinal": retry_ordinal})
        model_attempt_id = self._model_attempt_id(
            consideration_id=consideration_id,
            retry_ordinal=retry_ordinal,
        )
        trigger_id = self._trigger_id(
            consideration_id=consideration_id,
            retry_ordinal=retry_ordinal,
        )
        process = next(
            (item for item in projection.trigger_processes if item.trigger_id == trigger_id), None
        )
        if process is None:
            await self._open(
                opportunity=opportunity, trigger_id=trigger_id, cursor=self._cursor(projection)
            )
            return ProactiveActionRunResult(
                status="opened", source_ref=opportunity.source_event_ref
            )
        if process.state == "terminal":
            return ProactiveActionRunResult(
                status="completed_existing", source_ref=opportunity.source_event_ref
            )
        active = await self._claim(process=process, opportunity=opportunity, projection=projection)
        if active is None:
            return ProactiveActionRunResult(
                status="owned_elsewhere", source_ref=opportunity.source_event_ref
            )
        current = await self._project()
        commit: ProposalAuditCommit | None = None
        audit = next(
            (
                item
                for item in current.proposal_audits
                if item.attempt_id == model_attempt_id
                and item.proposal_kind == "decision"
                and item.proposal_id.startswith("proposal:proactive:")
            ),
            None,
        )
        durable_failure_ref = self._durable_failure_ref(
            projection=current, attempt_id=model_attempt_id
        )
        if audit is None and durable_failure_ref is not None:
            await self._complete(
                process=active,
                opportunity=opportunity,
                outcome="deliberation-failed:" + durable_failure_ref,
            )
            return ProactiveActionRunResult(
                status="failed_safe",
                source_ref=opportunity.source_event_ref,
                reason_code="proactive.deliberation_failed",
            )
        if audit is None:
            try:
                commit = await self._turn.audit(
                    opportunity=opportunity,
                    cursor=self._cursor(current),
                    attempt_id=model_attempt_id,
                )
            except _ProactiveSourceBindingError:
                await self._complete(
                    process=active,
                    opportunity=opportunity,
                    outcome="source-binding-invalid",
                )
                return ProactiveActionRunResult(
                    status="failed_safe",
                    source_ref=opportunity.source_event_ref,
                    reason_code="proactive.source_binding_invalid",
                )
            except ConcurrencyConflict:
                return ProactiveActionRunResult(
                    status="stale", source_ref=opportunity.source_event_ref
                )
            current = await self._project()
            if commit.proposal_id is None:
                durable_failure = next(
                    (
                        item
                        for item in current.model_result_audits
                        if item.model_result_ref == commit.model_result_ref
                        and item.attempt_id == model_attempt_id
                        and item.proposal_hash is None
                    ),
                    None,
                )
                if durable_failure is None:
                    raise RuntimeError("proactive deliberation failure lacks durable model audit")
                await self._complete(
                    process=active,
                    opportunity=opportunity,
                    outcome="deliberation-failed:" + commit.model_result_ref,
                )
                return ProactiveActionRunResult(
                    status="failed_safe",
                    source_ref=opportunity.source_event_ref,
                    reason_code="proactive.deliberation_failed",
                )
            audit = next(
                (
                    item
                    for item in current.proposal_audits
                    if item.proposal_id == commit.proposal_id
                    and item.proposal_id.startswith("proposal:proactive:")
                ),
                None,
            )
        if audit is None:
            raise RuntimeError("proactive deliberation produced no durable audit")
        proposal = validate_proposal_envelope(json.loads(audit.proposal_json))
        if (
            not isinstance(proposal, DecisionProposal)
            or proposal.trigger_ref != opportunity.source_event_ref
        ):
            raise ValueError("proactive audit has the wrong proposal family")
        self._validate_opportunity_decision(
            opportunity=opportunity,
            proposal=proposal,
        )
        self._validate_source_acceptance(
            opportunity=opportunity,
            proposal=proposal,
        )
        current = await self._project()
        intent_order = {
            f"{proposal.proposal_id}:{intent.intent_id}": index
            for index, intent in enumerate(proposal.action_intents)
        }
        existing_actions = sorted(
            (
                item
                for item in current.actions
                if item.intent_ref.startswith(proposal.proposal_id + ":")
            ),
            key=lambda item: (intent_order.get(item.intent_ref, 999), item.action_id),
        )
        existing = existing_actions[0] if existing_actions else None
        if existing is not None:
            await self._settle_authored_emotion(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
            await self._complete(
                process=active, opportunity=opportunity, outcome=f"authorized:{existing.action_id}"
            )
            return ProactiveActionRunResult(
                status="completed_existing",
                source_ref=opportunity.source_event_ref,
                proposal_id=proposal.proposal_id,
                action_id=existing.action_id,
                authorized_action_ids=tuple(item.action_id for item in existing_actions),
            )
        if proposal.proactive_grounding_outcome == "rejected":
            await self._settle_authored_emotion(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
            await self._complete(
                process=active,
                opportunity=opportunity,
                outcome="grounding-rejected",
            )
            return ProactiveActionRunResult(
                status="grounding_rejected",
                source_ref=opportunity.source_event_ref,
                proposal_id=proposal.proposal_id,
                reason_code="proactive.grounding_rejected",
            )
        if proposal.timing_choice == "silent" or not proposal.action_intents:
            await self._settle_authored_emotion(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
            await self._hitch_paid_proactive_side_effects(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
            await self._complete(process=active, opportunity=opportunity, outcome="silent")
            if proposal.silent_revisit is not None:
                try:
                    rev = proposal.silent_revisit
                    proj_after = await self._project()
                    comp_ref = next(
                        (
                            ref
                            for ref in reversed(proj_after.committed_world_event_refs)
                            if ref.event_type == "TriggerProcessCompleted"
                        ),
                        None,
                    )
                    base_time = proj_after.logical_time or opportunity.created_at
                    if comp_ref is not None and base_time is not None:
                        store = self._outreach_impulse_store or outreach_impulse_store_for_ledger(
                            self.ledger
                        )
                        ttl = max(60, int(rev.expires_after_seconds) - int(rev.wait_seconds))
                        kwargs = dict(
                            actor_ref=self._policy.actor,
                            source_purpose="silent_revisit",
                            source_event_ref=comp_ref.event_id,
                            source_event_hash=comp_ref.payload_hash,
                            thought=rev.thought,
                            created_at=base_time + timedelta(seconds=int(rev.wait_seconds)),
                            ttl_seconds=ttl,
                        )
                        if getattr(self.ledger, "blocks_event_loop", False):
                            await asyncio.to_thread(store.record, **kwargs)
                        else:
                            store.record(**kwargs)
                except Exception:
                    _LOG.warning("failed to record proactive silent_revisit impulse", exc_info=True)
            return ProactiveActionRunResult(
                status="silent",
                source_ref=opportunity.source_event_ref,
                proposal_id=proposal.proposal_id,
            )
        account = next(
            (
                item
                for item in current.budget_accounts
                if item.account_id == self._policy.account_id
            ),
            None,
        )
        if account is None:
            await self._settle_authored_emotion(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
            await self._complete(
                process=active,
                opportunity=opportunity,
                outcome="budget-exhausted:account-unavailable",
            )
            return ProactiveActionRunResult(
                status="budget_exhausted",
                source_ref=opportunity.source_event_ref,
                proposal_id=proposal.proposal_id,
                reason_code="proactive.budget_account_unavailable",
            )
        cursor = self._cursor(current)
        projection_time = current.logical_time or opportunity.created_at
        try:
            material = derive_expression_plan_material(
                audit=audit,
                cursor=cursor,
                world_id=self.ledger.world_id,
                policy=self._policy,
                account=account,
                logical_time=projection_time,
                created_at=projection_time,
                trace_id=opportunity.trace_id,
                correlation_id=opportunity.correlation_id,
                model_result_audits=current.model_result_audits,
            )
        except ExpressionPlanAcceptanceError as exc:
            if exc.code in {
                "expression_plan_acceptance.budget_unavailable",
                "expression_plan_acceptance.budget_account_unavailable",
            }:
                await self._settle_authored_emotion(
                    proposal=proposal, audit=audit, opportunity=opportunity
                )
                await self._complete(
                    process=active, opportunity=opportunity, outcome="budget-exhausted:abandoned"
                )
                return ProactiveActionRunResult(
                    status="budget_exhausted",
                    source_ref=opportunity.source_event_ref,
                    proposal_id=proposal.proposal_id,
                    reason_code=exc.code,
                )
            if exc.code == "expression_plan_acceptance.stale_revision":
                await self._complete(
                    process=active, opportunity=opportunity, outcome="stale-superseded"
                )
                return ProactiveActionRunResult(
                    status="stale",
                    source_ref=opportunity.source_event_ref,
                    proposal_id=proposal.proposal_id,
                    reason_code=exc.code,
                )
            raise
        handle = self._recorder.prepare_batch(
            acceptance_id="acceptance:proactive:" + _digest(proposal.proposal_id),
            material=material,
            actor=self._policy.actor,
            source="world-v2:proactive-action-runtime",
        )
        try:
            if self.ledger.blocks_event_loop:
                await asyncio.to_thread(self.ledger.commit_accepted, handle, expected_cursor=cursor)
            else:
                self.ledger.commit_accepted(handle, expected_cursor=cursor)
        except ConcurrencyConflict:
            raced = await self._project()
            existing = next(
                (
                    item
                    for item in raced.actions
                    if item.intent_ref.startswith(proposal.proposal_id + ":")
                ),
                None,
            )
            if existing is None:
                await self._complete(
                    process=active, opportunity=opportunity, outcome="stale-superseded"
                )
                return ProactiveActionRunResult(
                    status="stale",
                    source_ref=opportunity.source_event_ref,
                    proposal_id=proposal.proposal_id,
                )
        authorized_action_ids = tuple(item.action.action_id for item in material.beats)
        action_id = (
            existing.action_id if existing is not None else material.beats[0].action.action_id
        )
        await self._settle_authored_emotion(
            proposal=proposal, audit=audit, opportunity=opportunity
        )
        display_source_event = await self._resolve_proactive_display_source_event(
            proposal_id=proposal.proposal_id,
            material=material,
            existing=existing,
        )
        await self._hitch_paid_proactive_side_effects(
            proposal=proposal,
            audit=audit,
            opportunity=opportunity,
            declared_display_source_event=display_source_event,
            external_effect_landed=display_source_event is not None,
        )
        await self._complete(
            process=active, opportunity=opportunity, outcome=f"authorized:{action_id}"
        )
        return ProactiveActionRunResult(
            status="authorized",
            source_ref=opportunity.source_event_ref,
            proposal_id=proposal.proposal_id,
            action_id=action_id,
            authorized_action_ids=authorized_action_ids,
        )
    async def drain_one(self) -> ProactiveActionRunResult:
        return await self.advance_due_once()
    async def _resolve_proactive_display_source_event(
        self,
        *,
        proposal_id: str,
        material,
        existing,
    ) -> WorldEvent | None:
        visible_beats = [item for item in material.beats if item.action.kind != "typing"]
        if not visible_beats:
            return None
        manifest = build_expression_plan_manifest(
            acceptance_id="acceptance:proactive:" + _digest(proposal_id),
            material=material,
        )
        for item in visible_beats:
            candidate_id = expression_plan_event_id(
                manifest_hash=manifest.manifest_hash,
                role="action",
                stable_id=item.action.action_id,
            )
            located = await self._lookup(candidate_id)
            if located is not None:
                return located[0]
        if existing is None:
            return None
        projection = await self._project()
        for ref in reversed(projection.committed_world_event_refs):
            if ref.event_type != "ActionAuthorized":
                continue
            located = await self._lookup(ref.event_id)
            if located is None:
                continue
            action = located[0].payload().get("action")
            if not isinstance(action, dict) or action.get("kind") == "typing":
                continue
            intent_ref = action.get("intent_ref")
            if action.get("action_id") == existing.action_id or (
                isinstance(intent_ref, str) and intent_ref.startswith(proposal_id + ":")
            ):
                return located[0]
        return None
    async def _hitch_paid_proactive_side_effects(
        self,
        *,
        proposal: DecisionProposal,
        audit,
        opportunity,
        declared_display_source_event: WorldEvent | None = None,
        external_effect_landed: bool = False,
    ) -> None:
        """Land keep_impression and declared_display after same-turn appraisal.
        noticed stays on private_turn_state because world moment witnessing
        belongs to ObservationRecorded, while proactive declared_display is
        bound to the committed non-typing ActionAuthorized event.
        """
        state = proposal.private_turn_state
        if state is None:
            return
        if getattr(state, "keep_impression", None) is True:
            await self._hitch_proactive_impression(
                state=state, audit=audit, opportunity=opportunity
            )
        expected_recipient_ref = ""
        if declared_display_source_event is not None:
            action_payload = declared_display_source_event.payload().get("action")
            if isinstance(action_payload, dict) and isinstance(
                action_payload.get("target"), str
            ):
                expected_recipient_ref = action_payload["target"]
        hitch_kwargs = {
            "ledger": self.ledger,
            "world_id": self.ledger.world_id,
            "state": state,
            "source_event": declared_display_source_event,
            "expected_recipient_ref": expected_recipient_ref,
            "proposal_id": proposal.proposal_id,
            "external_effect_landed": external_effect_landed,
            "channel_label": "paid proactive",
            "log": _LOG,
        }
        if self.ledger.blocks_event_loop:
            await asyncio.to_thread(hitch_declared_display, **hitch_kwargs)
        else:
            hitch_declared_display(**hitch_kwargs)
    async def _hitch_proactive_impression(
        self,
        *,
        state,
        audit,
        opportunity,
    ) -> None:
        summary = getattr(state, "stuck_with_me", None)
        if not isinstance(summary, str) or not summary.strip():
            return
        interior = getattr(self._turn, "_character_interior", None)
        hitch = getattr(interior, "_hitch_paid_inbound_impression", None)
        if not callable(hitch):
            return
        model_result_ref = getattr(audit, "model_result_ref", None)
        if not isinstance(model_result_ref, str) or not model_result_ref:
            return
        located = await self._lookup(opportunity.source_event_ref)
        if located is None:
            return
        source_event = located[0]
        try:
            await hitch(
                keep_impression=True,
                reflection_summary=summary,
                model_result_ref=model_result_ref,
                source_event=source_event,
            )
        except Exception:
            _LOG.warning(
                "paid proactive impression hitch failed source=%s",
                opportunity.source_event_ref,
                exc_info=True,
            )
    async def _settle_authored_emotion(
        self, *, proposal: DecisionProposal, audit, opportunity=None
    ) -> None:
        worker = self._emotion_worker
        if worker is None:
            if opportunity is not None:
                await self._settle_authored_relationship(
                    proposal=proposal, audit=audit, opportunity=opportunity
                )
            return
        if not any(item.kind == "appraisal_transition" for item in proposal.proposed_changes):
            if opportunity is not None:
                await self._settle_authored_relationship(
                    proposal=proposal, audit=audit, opportunity=opportunity
                )
            return
        located = await self._lookup(audit.event_ref)
        if located is None:
            raise RuntimeError("proactive proposal audit event is unavailable")
        audit_cursor = ProjectionCursor(
            world_revision=located[1].world_revision,
            deliberation_revision=located[1].deliberation_revision,
            ledger_sequence=located[1].ledger_sequence,
        )
        current = await self._project()
        current_cursor = self._cursor(current)
        def run():
            return worker.process(
                world_id=self.ledger.world_id,
                audit_cursor=audit_cursor,
                proposal_id=proposal.proposal_id,
                current_cursor=(current_cursor if current_cursor != audit_cursor else None),
            )
        try:
            if self.ledger.blocks_event_loop:
                await asyncio.to_thread(run)
            else:
                run()
        except ValueError as exc:
            _LOG.warning(
                "proactive authored appraisal could not settle proposal=%s error=%s",
                proposal.proposal_id,
                exc,
            )
        if opportunity is not None:
            await self._settle_authored_relationship(
                proposal=proposal, audit=audit, opportunity=opportunity
            )
    async def _settle_authored_relationship(
        self, *, proposal: DecisionProposal, audit, opportunity
    ) -> None:
        """Land hitchhiked us_deltas through the inbound relationship worker.
        Continuity settlement still requires an ObservationRecorded trigger,
        which spontaneous_contact has. Other source kinds keep the authored
        signal on the proposal and skip settlement.
        """
        worker = self._relationship_worker
        if worker is None or not any(
            item.kind == "relationship_signal" for item in proposal.proposed_changes
        ):
            return
        process = getattr(worker, "process", None)
        if not callable(process):
            return
        located = await self._lookup(opportunity.source_event_ref)
        if located is None:
            return
        source_event = located[0]
        audit_located = await self._lookup(audit.event_ref)
        if audit_located is None:
            return
        current = await self._project()
        try:
            await process(
                world_id=self.ledger.world_id,
                audit_cursor=ProjectionCursor(
                    world_revision=audit_located[1].world_revision,
                    deliberation_revision=audit_located[1].deliberation_revision,
                    ledger_sequence=audit_located[1].ledger_sequence,
                ),
                current_cursor=self._cursor(current),
                proposal_id=proposal.proposal_id,
                source_event=source_event,
            )
        except Exception:
            _LOG.warning(
                "proactive relationship hitch failed source=%s type=%s",
                opportunity.source_event_ref,
                getattr(source_event, "event_type", None),
                exc_info=True,
            )
    def _validate_event_share_acceptance(
        self,
        *,
        opportunity: ProactiveOpportunity,
        proposal: DecisionProposal,
    ) -> None:
        if opportunity.source_kind != "settled_world_event":
            return
        if proposal.timing_choice == "silent" or not proposal.action_intents:
            return
        change = _proactive_expression_plan_change(proposal)
        payload = change.payload.value()
        raw_plan_claim = payload.get("event_share_plan_claim_v2")
        if raw_plan_claim is not None:
            try:
                plan_claim = EventSharePlanClaimBindingV2.model_validate(raw_plan_claim)
            except Exception as exc:
                raise ValueError("proactive event share lacks a source-bound plan claim") from exc
            drafts = payload.get("beat_drafts")
            if not isinstance(drafts, list) or len(drafts) != len(proposal.action_intents):
                raise ValueError("proactive event share plan does not bind each beat")
            expected_hash = "sha256:" + opportunity.source_event_hash
            if (
                change.evidence_refs != (opportunity.source_event_ref,)
                or plan_claim.source_event_ref != opportunity.source_event_ref
                or plan_claim.source_payload_hash != expected_hash
                or plan_claim.source_world_revision != opportunity.source_world_revision
                or plan_claim.recipient_ref not in self._policy.allowed_targets
                or len(plan_claim.beats) != len(drafts)
            ):
                raise ValueError(
                    "proactive event share plan claim does not match source and recipient"
                )
            for claim_beat, draft, intent in zip(
                plan_claim.beats, drafts, proposal.action_intents, strict=True
            ):
                if (
                    not isinstance(draft, dict)
                    or claim_beat.beat_id != draft.get("beat_id")
                    or claim_beat.claim_text != draft.get("inline_text")
                    or claim_beat.payload_hash != intent.payload_hash
                    or plan_claim.recipient_ref != intent.target
                ):
                    raise ValueError("proactive event share plan claim does not bind each effect")
            return
        if len(proposal.action_intents) != 1:
            raise ValueError("legacy proactive event share requires one expression")
        try:
            claim = EventShareClaimBinding.model_validate(payload.get("event_share_claim"))
        except Exception as exc:
            raise ValueError("proactive event share lacks a source-bound claim") from exc
        drafts = payload.get("beat_drafts")
        draft = drafts[0] if isinstance(drafts, list) and len(drafts) == 1 else None
        text = draft.get("inline_text") if isinstance(draft, dict) else None
        intent = proposal.action_intents[0]
        expected_hash = "sha256:" + opportunity.source_event_hash
        if (
            change.evidence_refs != (opportunity.source_event_ref,)
            or claim.claim_text != text
            or claim.source_event_ref != opportunity.source_event_ref
            or claim.source_payload_hash != expected_hash
            or claim.source_world_revision != opportunity.source_world_revision
            or claim.recipient_ref != intent.target
            or claim.recipient_ref not in self._policy.allowed_targets
        ):
            raise ValueError("proactive event share claim does not match source and recipient")
    def _validate_source_acceptance(
        self,
        *,
        opportunity: ProactiveOpportunity,
        proposal: DecisionProposal,
    ) -> None:
        if proposal.timing_choice == "silent" or not proposal.action_intents:
            return
        change = _proactive_expression_plan_change(proposal)
        payload = change.payload.value()
        raw_plan_binding = payload.get("proactive_source_plan_binding_v2")
        if raw_plan_binding is not None:
            try:
                binding_v2 = ProactiveExpressionPlanSourceBindingV2.model_validate(raw_plan_binding)
            except Exception as exc:
                raise ValueError("proactive expression lacks an exact plan source binding") from exc
            plan_id = payload.get("plan_id")
            if (
                binding_v2.source_kind != opportunity.source_kind
                or binding_v2.source_event_ref != opportunity.source_event_ref
                or binding_v2.source_payload_hash != "sha256:" + opportunity.source_event_hash
                or binding_v2.source_world_revision != opportunity.source_world_revision
                or binding_v2.plan_id != plan_id
                or tuple(binding_v2.beat_payload_hashes)
                != tuple(intent.payload_hash for intent in proposal.action_intents)
                or binding_v2.target_ref not in self._policy.allowed_targets
                or any(intent.target != binding_v2.target_ref for intent in proposal.action_intents)
            ):
                raise ValueError(
                    "proactive expression plan binding does not match source and recipient"
                )
            return
        if len(proposal.action_intents) != 1:
            raise ValueError("legacy visible proactive choice requires one expression")
        try:
            binding = ProactiveExpressionSourceBinding.model_validate(
                payload.get("proactive_source_binding")
            )
        except Exception as exc:
            raise ValueError("proactive expression lacks an exact source binding") from exc
        intent = proposal.action_intents[0]
        if (
            binding.source_kind != opportunity.source_kind
            or binding.source_event_ref != opportunity.source_event_ref
            or binding.source_payload_hash != "sha256:" + opportunity.source_event_hash
            or binding.source_world_revision != opportunity.source_world_revision
            or binding.response_payload_hash != intent.payload_hash
            or binding.target_ref != intent.target
            or binding.target_ref not in self._policy.allowed_targets
        ):
            raise ValueError("proactive expression binding does not match source and recipient")
    @staticmethod
    def _validate_opportunity_decision(
        *, opportunity: ProactiveOpportunity, proposal: DecisionProposal
    ) -> None:
        decision = proposal.proactive_opportunity_decision
        expected_disposition = (
            "grounding_rejected"
            if proposal.proactive_grounding_outcome == "rejected"
            else {
                "now": "engage_now",
                "later": "engage_later",
                "silent": "silent_after_consideration",
            }[proposal.timing_choice]
        )
        if (
            decision is None
            or decision.source_kind != opportunity.source_kind
            or decision.source_event_ref != opportunity.source_event_ref
            or decision.source_payload_hash != "sha256:" + opportunity.source_event_hash
            or decision.source_world_revision != opportunity.source_world_revision
            or decision.disposition != expected_disposition
        ):
            raise ValueError("proactive decision does not bind the considered opportunity")
    @classmethod
    def _durable_failure_ref(cls, *, projection, attempt_id: str) -> str | None:  # type: ignore[no-untyped-def]
        for item in reversed(projection.model_result_audits):
            if item.attempt_id != attempt_id or item.proposal_hash is not None:
                continue
            if cls._is_durable_technical_failure(item):
                return item.model_result_ref
        return None
    @classmethod
    def _is_durable_technical_failure(cls, item) -> bool:  # type: ignore[no-untyped-def]
        if item.parent_model_call_id is not None:
            return False
        try:
            audit = json.loads(item.audit_json)
        except (AttributeError, json.JSONDecodeError):
            return False
        return (
            audit.get("status") == "recovery_failed"
            or audit.get("failure_code") in cls._TERMINAL_VALIDATION_FAILURE_CODES
            or (
                audit.get("status") in {"main_invalid", "main_exception", "main_timeout"}
                and audit.get("model_id") is None
            )
        )
    @staticmethod
    def _consideration_id(opportunity: ProactiveOpportunity) -> str:
        return opportunity.consideration_id or "consideration:proactive:" + _digest(
            {
                "source": opportunity.source_event_ref,
                "kind": opportunity.source_kind,
            }
        )
    @staticmethod
    def _model_attempt_id(*, consideration_id: str, retry_ordinal: int) -> str:
        return "attempt:proactive:" + _digest(
            {
                "consideration": consideration_id,
                "retry_ordinal": retry_ordinal,
            }
        )
    def _trigger_id(self, *, consideration_id: str, retry_ordinal: int) -> str:
        return self._trigger_id_for_world(
            world_id=self.ledger.world_id,
            consideration_id=consideration_id,
            retry_ordinal=retry_ordinal,
        )
    @staticmethod
    def _trigger_id_for_world(*, world_id: str, consideration_id: str, retry_ordinal: int) -> str:
        return "trigger:proactive:" + _digest(
            {
                "world": world_id,
                "consideration": consideration_id,
                "retry_ordinal": retry_ordinal,
            }
        )
    @classmethod
    def _technical_retry_evidence(cls, projection):  # type: ignore[no-untyped-def]
        refs = {item.event_id: item for item in projection.committed_world_event_refs}
        processes_by_id = {item.trigger_id: item for item in projection.trigger_processes}
        completion_positions = {
            trigger_id: index for index, trigger_id in enumerate(projection.completed_trigger_ids)
        }
        durable_failures = {
            (item.attempt_id, item.model_result_ref): item
            for item in projection.model_result_audits
            if item.proposal_hash is None and cls._is_durable_technical_failure(item)
        }
        return refs, processes_by_id, completion_positions, durable_failures
    @classmethod
    def _technical_retry_state(
        cls,
        *,
        projection,
        consideration_id: str,
        fallback_failed_at: datetime | None = None,
        retry_evidence=None,
    ) -> ProactiveTechnicalRetryState | None:  # type: ignore[no-untyped-def]
        trigger_ref = "proactive-consideration:" + consideration_id
        refs, processes_by_id, completion_positions, durable_failures = (
            cls._technical_retry_evidence(projection)
            if retry_evidence is None else retry_evidence
        )
        failures: list[tuple[datetime, int, str | None, str | None, str]] = []
        retry_ordinal = 0
        last_failure_completion_position: int | None = None
        source_evidence_ref: str | None = None
        retry_process_state: Literal["pending", "open", "claimed"] = "pending"
        while True:
            trigger_id = cls._trigger_id_for_world(
                world_id=projection.world_id,
                consideration_id=consideration_id,
                retry_ordinal=retry_ordinal,
            )
            process = processes_by_id.get(trigger_id)
            if process is None:
                break
            if (
                process.process_kind == cls.PROCESS_KIND
                and process.trigger_ref == trigger_ref
                and process.state in {"open", "claimed"}
            ):
                retry_process_state = process.state
                break
            if (
                process.process_kind != cls.PROCESS_KIND
                or process.trigger_ref != trigger_ref
                or process.state != "terminal"
                or not str(process.runtime_outcome_ref).startswith("proactive:deliberation-failed:")
            ):
                return None
            attempt_id = cls._model_attempt_id(
                consideration_id=consideration_id,
                retry_ordinal=retry_ordinal,
            )
            result_ref = str(process.runtime_outcome_ref).removeprefix(
                "proactive:deliberation-failed:"
            )
            failure = durable_failures.get((attempt_id, result_ref))
            if failure is None:
                return None
            event_ref = refs.get(failure.event_ref)
            failed_at = (
                event_ref.logical_time
                if event_ref is not None
                else (
                    process.claim_lease.acquired_at
                    if process.claim_lease is not None
                    else fallback_failed_at
                )
            )
            if failed_at is None:
                return None
            failure_revision = (
                event_ref.world_revision
                if event_ref is not None
                else failure.evaluated_world_revision
            )
            try:
                audit_value = json.loads(failure.audit_json)
            except (TypeError, json.JSONDecodeError):
                audit_value = {}
            failure_code = audit_value.get("failure_code")
            attempted_model_version = audit_value.get("attempted_model_version")
            failures.append(
                (
                    failed_at,
                    failure_revision,
                    failure_code if isinstance(failure_code, str) else None,
                    (attempted_model_version if isinstance(attempted_model_version, str) else None),
                    process.source_evidence_ref or "",
                )
            )
            completion_position = completion_positions.get(process.trigger_id)
            if completion_position is not None:
                last_failure_completion_position = completion_position
            source_evidence_ref = process.source_evidence_ref
            retry_ordinal += 1
        if not failures or not source_evidence_ref:
            return None
        source_ref = refs.get(source_evidence_ref)
        domain_kind = (
            scheduled_domain_consideration_kind(source_ref.event_type, consideration_id)
            if source_ref is not None
            else None
        )
        for process in projection.trigger_processes:
            outcome = str(process.runtime_outcome_ref)
            completion_position = completion_positions.get(process.trigger_id)
            if (
                domain_kind is None
                and last_failure_completion_position is not None
                and completion_position is not None
                and completion_position > last_failure_completion_position
                and process.process_kind == cls.PROCESS_KIND
                and process.state == "terminal"
                and (
                    outcome in cls._SEMANTIC_TERMINAL_OUTCOMES
                    or outcome.startswith("proactive:authorized:")
                )
            ):
                return None
        (
            last_failed_at,
            last_failure_revision,
            last_failure_code,
            last_failure_model_version,
            _,
        ) = failures[-1]
        if last_failure_code in cls._NON_RETRYABLE_VALIDATION_FAILURE_CODES:
            return None
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        if domain_kind is not None and current_scheduled_domain_source_id(
            projection, source_kind=domain_kind, source_event_ref=source_evidence_ref,
        ) is None:
            return None
        if latest_message_revision > last_failure_revision and domain_kind is None:
            return None
        delay = (
            0
            if cls._is_retired_binder_failure(
                failure_code=last_failure_code,
                attempted_model_version=last_failure_model_version,
            )
            else cls.FAILURE_BACKOFF_SECONDS[
                min(retry_ordinal - 1, len(cls.FAILURE_BACKOFF_SECONDS) - 1)
            ]
        )
        return ProactiveTechnicalRetryState(
            consideration_id=consideration_id,
            trigger_ref=trigger_ref,
            source_evidence_ref=source_evidence_ref,
            retry_ordinal=retry_ordinal,
            consecutive_technical_failures=retry_ordinal,
            last_failed_at=last_failed_at,
            next_retry_at=last_failed_at + timedelta(seconds=delay),
            last_failure_code=last_failure_code,
            last_failure_world_revision=last_failure_revision,
            retry_process_state=retry_process_state,
        )
    def _retry_state(
        self,
        *,
        projection,
        opportunity: ProactiveOpportunity,
        consideration_id: str,
    ) -> tuple[int, datetime | None]:  # type: ignore[no-untyped-def]
        state = self._technical_retry_state(
            projection=projection,
            consideration_id=consideration_id,
            fallback_failed_at=opportunity.created_at,
        )
        if state is None:
            return 0, None
        return state.retry_ordinal, state.next_retry_at
    @classmethod
    def _is_retired_binder_failure(
        cls,
        *,
        failure_code: str | None,
        attempted_model_version: str | None,
    ) -> bool:
        return (
            failure_code in cls._RETIRED_BINDER_FAILURE_CODES
            and attempted_model_version in cls._RETIRED_BINDER_MODEL_VERSIONS
        )
    @staticmethod
    def _audit_status(audit_json: str) -> str | None:
        try:
            value = json.loads(audit_json)
        except (TypeError, json.JSONDecodeError):
            return None
        status = value.get("status")
        return status if isinstance(status, str) else None
    async def _next_opportunity(
        self,
        projection,
        *,
        excluded_consideration_ids: frozenset[str] = frozenset(),
    ) -> ProactiveOpportunity | None:
        logical_time = projection.logical_time
        if self._social_initiative is not None:
            social_exclusions = set(excluded_consideration_ids)
            while True:
                if social_exclusions:
                    social = await self._social_initiative.next_opportunity(
                        projection,
                        excluded_consideration_ids=frozenset(social_exclusions),
                    )
                else:
                    social = await self._social_initiative.next_opportunity(projection)
                if social is None:
                    break
                opportunity = ProactiveOpportunity.model_validate(social.model_dump())
                consideration_id = self._consideration_id(opportunity)
                if consideration_id in social_exclusions:
                    break
                has_terminal_process = any(
                    item.process_kind == self.PROCESS_KIND
                    and item.trigger_ref == "proactive-consideration:" + consideration_id
                    and item.state == "terminal"
                    for item in projection.trigger_processes
                )
                if (
                    has_terminal_process
                    and self._technical_retry_state(
                        projection=projection,
                        consideration_id=consideration_id,
                        fallback_failed_at=opportunity.created_at,
                    )
                    is None
                ):
                    social_exclusions.add(consideration_id)
                    continue
                return opportunity
        candidates: list[tuple[datetime, str, str, str]] = []
        legacy_settlement_recovery_refs = {
            item.source_evidence_ref
            for item in projection.trigger_processes
            if item.process_kind == self.PROCESS_KIND
            and item.state != "terminal"
            and item.source_evidence_ref is not None
        }
        for occurrence in projection.world_occurrences if legacy_settlement_recovery_refs else ():
            if (
                occurrence.status == "settled"
                and occurrence.settlement_event_ref
                and occurrence.visibility in {"public", "shareable"}
                and occurrence.settlement_event_ref in legacy_settlement_recovery_refs
                and self._policy.actor in getattr(occurrence, "participant_refs", ())
            ):
                candidates.append(
                    (
                        occurrence.settled_at or logical_time,
                        "settled_world_event",
                        occurrence.occurrence_id,
                        occurrence.settlement_event_ref,
                    )
                )
        if logical_time is not None and self._social_initiative is None:
            for thread in projection.threads:
                values = thread.values
                if (
                    values.status == "open"
                    and values.due_window is not None
                    and values.due_window.opens_at <= logical_time < values.due_window.closes_at
                ):
                    already_materialized = any(
                        commitment.values.status in {"open", "due"}
                        and commitment.values.subject_ref == values.subject_ref
                        and commitment.values.due_window == values.due_window
                        and commitment.values.anchor_evidence_refs == values.anchor_evidence_refs
                        and any(
                            action.action_id
                            == commitment.values.fulfillment_contract.expected_action_id
                            for action in projection.actions
                        )
                        for commitment in projection.commitments
                    )
                    if already_materialized:
                        continue
                    latest = next(
                        (
                            item
                            for item in reversed(projection.thread_transitions)
                            if item.thread_id == thread.thread_id
                            and item.entity_revision == thread.entity_revision
                            and item.values_after == thread.values
                        ),
                        None,
                    )
                    if latest is None:
                        raise ValueError("proactive thread head lacks its exact latest transition")
                    candidates.append(
                        (
                            values.due_window.opens_at,
                            "thread",
                            thread.thread_id,
                            latest.accepted_event_ref,
                        )
                    )
            for commitment in projection.commitments:
                values = commitment.values
                bound_action = next(
                    (
                        item
                        for item in projection.actions
                        if item.action_id == values.fulfillment_contract.expected_action_id
                    ),
                    None,
                )
                if (
                    values.status in {"open", "due"}
                    and values.due_window.opens_at <= logical_time < values.due_window.closes_at
                    and bound_action is None
                ):
                    latest = next(
                        (
                            item
                            for item in reversed(projection.commitment_transitions)
                            if item.commitment_id == commitment.commitment_id
                            and item.entity_revision == commitment.entity_revision
                            and item.values_after == commitment.values
                        ),
                        None,
                    )
                    if latest is None:
                        raise ValueError(
                            "proactive commitment head lacks its exact latest transition"
                        )
                    candidates.append(
                        (
                            values.due_window.opens_at,
                            "commitment",
                            commitment.commitment_id,
                            latest.accepted_event_ref,
                        )
                    )
        if not candidates:
            return None
        active_retry_sources = {
            item.source_evidence_ref for item in proactive_technical_retry_states(projection)
        }
        terminal_sources = {
            item.source_evidence_ref
            for item in projection.trigger_processes
            if item.process_kind == self.PROCESS_KIND
            and item.state == "terminal"
            and (
                not str(item.runtime_outcome_ref).startswith("proactive:deliberation-failed:")
                or item.source_evidence_ref not in active_retry_sources
            )
        }
        failed_source_revisions = {}
        for item in projection.trigger_processes:
            if (
                item.process_kind != self.PROCESS_KIND
                or item.state != "terminal"
                or not str(item.runtime_outcome_ref).startswith("proactive:deliberation-failed:")
                or item.source_evidence_ref is None
            ):
                continue
            failure_revision, _failed_at = technical_failure_point(
                projection=projection, process=item
            )
            if failure_revision is not None:
                failed_source_revisions[item.source_evidence_ref] = max(
                    failure_revision,
                    failed_source_revisions.get(item.source_evidence_ref, 0),
                )
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        for _at, source_kind, source_id, event_ref in sorted(
            candidates, key=lambda item: (item[0], item[3])
        ):
            if event_ref in terminal_sources:
                continue
            located = await self._lookup(event_ref)
            if located is None:
                continue
            event, _commit = located
            committed_ref = next(
                (
                    item
                    for item in projection.committed_world_event_refs
                    if item.event_id == event_ref
                ),
                None,
            )
            if committed_ref is None or committed_ref.payload_hash != event.payload_hash:
                raise ValueError("proactive projection source lacks exact committed authority")
            allowed = (
                source_kind == "settled_world_event"
                and event.event_type == "WorldOccurrenceSettled"
                or source_kind == "thread"
                and event.event_type in {"ThreadOpened", "ThreadUpdated"}
                or source_kind == "commitment"
                and event.event_type in {"PrivateCommitmentOpened", "PrivateCommitmentDue"}
            )
            if not allowed:
                raise ValueError("proactive projection source has an invalid authority event")
            opportunity = ProactiveOpportunity(
                source_kind=source_kind,
                source_id=source_id,
                source_event_ref=event_ref,
                source_event_hash=event.payload_hash,
                source_world_revision=committed_ref.world_revision,
                trace_id=event.trace_id,
                correlation_id=event.correlation_id,
                created_at=event.created_at,
            )
            consideration_id = self._consideration_id(opportunity)
            if (
                event_ref in failed_source_revisions
                and latest_message_revision > failed_source_revisions[event_ref]
                and scheduled_domain_consideration_kind(event.event_type, consideration_id) is None
            ):
                continue
            if consideration_id in excluded_consideration_ids:
                continue
            return opportunity
        return None
    async def _open(
        self, *, opportunity: ProactiveOpportunity, trigger_id: str, cursor: ProjectionCursor
    ) -> None:
        process = TriggerProcess(
            trigger_id=trigger_id,
            trigger_ref="proactive-consideration:" + self._consideration_id(opportunity),
            process_kind=self.PROCESS_KIND,
            source_evidence_ref=opportunity.source_event_ref,
            state="open",
        )
        payload = {"process": process.model_dump(mode="json")}
        await self._commit_event(
            event_type="TriggerProcessOpened",
            payload=payload,
            event_id="event:proactive:opened:" + _digest(payload),
            idempotency_key=domain_idempotency_key(
                event_type="TriggerProcessOpened", world_id=self.ledger.world_id, payload=payload
            ),
            opportunity=opportunity,
            cursor=cursor,
            commit_id="commit:proactive:opened:" + _digest(payload),
        )
    async def _claim(
        self, *, process: TriggerProcess, opportunity: ProactiveOpportunity, projection
    ) -> TriggerProcess | None:
        at = projection.logical_time or opportunity.created_at
        if process.state == "claimed" and process.claim_lease is not None:
            if process.claim_lease.owner_id == self._owner and at <= process.claim_lease.expires_at:
                return process
            if at < process.claim_lease.expires_at:
                return None
        attempt_id = "attempt:proactive-worker:" + _digest(
            {"trigger": process.trigger_id, "attempt": len(process.attempt_ids) + 1}
        )
        claimed = process.model_copy(
            update={
                "state": "claimed",
                "claim_lease": ClaimLease(
                    owner_id=self._owner,
                    attempt_id=attempt_id,
                    acquired_at=at,
                    expires_at=at + timedelta(seconds=self._lease_seconds),
                ),
                "attempt_ids": (*process.attempt_ids, attempt_id),
            }
        )
        event_type = (
            "TriggerProcessClaimed" if process.state == "open" else "TriggerProcessReclaimed"
        )
        payload = {"process": claimed.model_dump(mode="json")}
        try:
            await self._commit_event(
                event_type=event_type,
                payload=payload,
                event_id="event:proactive:claim:" + _digest(payload),
                idempotency_key=(
                    domain_idempotency_key(
                        event_type=event_type, world_id=self.ledger.world_id, payload=payload
                    )
                    or "world-v2:proactive-claim:"
                    + _digest(
                        {
                            "world": self.ledger.world_id,
                            "event_type": event_type,
                            "payload": payload,
                        }
                    )
                ),
                opportunity=opportunity,
                cursor=self._cursor(projection),
                commit_id="commit:proactive:claim:" + _digest(payload),
            )
        except ConcurrencyConflict:
            return None
        return claimed
    async def _complete(
        self, *, process: TriggerProcess, opportunity: ProactiveOpportunity, outcome: str
    ) -> None:
        if process.claim_lease is None:
            raise ValueError("proactive completion requires a claimed process")
        projection = await self._project()
        current = next(
            (
                item
                for item in projection.trigger_processes
                if item.trigger_id == process.trigger_id
            ),
            None,
        )
        if current is not None and current.state == "terminal":
            await self._consume_authored_outreach_impulse(
                opportunity=opportunity,
                outcome=outcome,
                consumed_at=projection.logical_time or opportunity.created_at,
            )
            return
        completed_at = projection.logical_time or opportunity.created_at
        payload = {
            "trigger_id": process.trigger_id,
            "owner_id": process.claim_lease.owner_id,
            "attempt_id": process.claim_lease.attempt_id,
            "completed_at": completed_at.isoformat(),
            "runtime_outcome_ref": f"proactive:{outcome}",
        }
        await self._commit_event(
            event_type="TriggerProcessCompleted",
            payload=payload,
            event_id="event:proactive:completed:" + _digest(payload),
            idempotency_key="world-v2:proactive-completed:"
            + _digest({"world": self.ledger.world_id, "payload": payload}),
            opportunity=opportunity,
            cursor=self._cursor(projection),
            commit_id="commit:proactive:completed:" + _digest(payload),
        )
        await self._consume_authored_outreach_impulse(
            opportunity=opportunity,
            outcome=outcome,
            consumed_at=completed_at,
        )
    async def _consume_authored_outreach_impulse(
        self,
        *,
        opportunity: ProactiveOpportunity,
        outcome: str,
        consumed_at: datetime,
    ) -> None:
        if not opportunity.authored_impulse_id or outcome.startswith("deliberation-failed:"):
            return
        store = self._outreach_impulse_store or outreach_impulse_store_for_ledger(
            self.ledger
        )
        kwargs = dict(
            impulse_id=opportunity.authored_impulse_id,
            consumed_by_consideration_id=self._consideration_id(opportunity),
            consumed_at=consumed_at,
        )
        if getattr(self.ledger, "blocks_event_loop", False):
            await asyncio.to_thread(store.mark_consumed, **kwargs)
        else:
            store.mark_consumed(**kwargs)
    async def _commit_event(
        self,
        *,
        event_type: str,
        payload: dict[str, object],
        event_id: str,
        idempotency_key: str | None,
        opportunity: ProactiveOpportunity,
        cursor: ProjectionCursor,
        commit_id: str,
    ) -> None:
        if idempotency_key is None:
            raise ValueError("proactive lifecycle event lacks identity")
        projection_time = (await self._project()).logical_time or opportunity.created_at
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=self.ledger.world_id,
            event_type=event_type,
            logical_time=projection_time,
            created_at=projection_time,
            actor=self._owner,
            source="world-v2:proactive-action-runtime",
            trace_id=opportunity.trace_id,
            causation_id=opportunity.source_event_ref,
            correlation_id=opportunity.correlation_id,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        kwargs = dict(events=(event,), expected_cursor=cursor, commit_id=commit_id)
        if self.ledger.blocks_event_loop:
            await asyncio.to_thread(self.ledger.commit_at_cursor, **kwargs)
        else:
            self.ledger.commit_at_cursor(**kwargs)
    async def _project(self):
        return (
            await asyncio.to_thread(self.ledger.project)
            if self.ledger.blocks_event_loop
            else self.ledger.project()
        )
    async def _lookup(self, event_id: str):
        return (
            await asyncio.to_thread(self.ledger.lookup_event_commit, event_id)
            if self.ledger.blocks_event_loop
            else self.ledger.lookup_event_commit(event_id)
        )
    @staticmethod
    def _cursor(projection) -> ProjectionCursor:
        return ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
def proactive_technical_retry_states(projection) -> tuple[ProactiveTechnicalRetryState, ...]:  # type: ignore[no-untyped-def]
    process_order = {
        item.trigger_ref: index
        for index, item in enumerate(projection.trigger_processes)
        if item.process_kind == ProactiveActionRuntime.PROCESS_KIND
        and item.state == "terminal"
        and str(item.runtime_outcome_ref).startswith("proactive:deliberation-failed:")
    }
    consideration_ids = {
        item.trigger_ref.removeprefix("proactive-consideration:")
        for item in projection.trigger_processes
        if item.process_kind == ProactiveActionRuntime.PROCESS_KIND
        and item.trigger_ref.startswith("proactive-consideration:")
        and item.state == "terminal"
        and str(item.runtime_outcome_ref).startswith("proactive:deliberation-failed:")
    }
    if not consideration_ids:
        return ()
    retry_evidence = ProactiveActionRuntime._technical_retry_evidence(projection)
    states = tuple(
        state
        for consideration_id in consideration_ids
        if (
            state := ProactiveActionRuntime._technical_retry_state(
                projection=projection,
                consideration_id=consideration_id,
                retry_evidence=retry_evidence,
            )
        )
        is not None
    )
    return tuple(
        sorted(
            states,
            key=lambda item: (
                process_order.get(item.trigger_ref, -1),
                item.trigger_ref,
            ),
        )
    )
def next_proactive_retry_due(projection) -> datetime | None:  # type: ignore[no-untyped-def]
    states = proactive_technical_retry_states(projection)
    current = states[-1] if states else None
    return min(
        (
            item.next_retry_at
            for item in states
            if item.retry_process_state == "pending"
            and (
                item is current
                or item.consideration_id.startswith((
                    "consideration:social-initiative:due-thread:",
                    "consideration:social-initiative:due-commitment:",
                ))
            )
        ),
        default=None,
    )
__all__ = [
    "ProactiveActionRunResult",
    "ProactiveActionRuntime",
    "ProactiveDeliberationTurn",
    "ProactiveDraft",
    "ProactiveOpportunity",
    "ProactiveTechnicalRetryState",
    "next_proactive_retry_due",
    "proactive_technical_retry_states",
]
