"""Fail-closed content-level mutual consent and adult eligibility contract (B10 / B57 / B61).

Hard architectural invariants (ADR-0010, CONTEXT.md):
- Separates general relationship warmth/stage (`close_friend` / `ambiguous` / `lover`)
  from explicit, revocable, content-level mutual consent (`counterpart_consented`,
  `character_willing`, `intimacy_tier`, `revoked_at`, `cooling_off`, `source_event_refs`).
- `ambiguous` remains organically reachable through slow-variable progression without
  a rigid commitment lock; `lover` requires verified mutual `we_are` commitment lineage
  (`RelationshipCommitmentProjection`) with delivery proof.
- Warmth, closeness, trust, or even `lover` stage NEVER fabricate or imply content-level
  adult consent.
- Unilateral veto & instant revocation: either party's refusal, withdrawal, consent
  revocation, or active intimate boundary immediately revokes eligibility with zero
  multi-turn negotiation, and enforces a configurable cooling-off window after revocation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from .schema_core import FrozenModel, canonicalize_json_value

INTIMATE_CONSENT_CONTRACT_VERSION = "intimate-consent-contract.1"
ADULT_MEDIA_CAPABILITY_ID = "capability:world-v2:adult-media"
ADULT_MEDIA_CONSENT_ID = "consent:world-v2:adult-media"
ADULT_MEDIA_CAPABILITY_KIND = "media_render"
ADULT_MEDIA_ACTION_SCOPE = "media_render"

DEFAULT_CONSENT_COOLING_OFF_SECONDS = 3_600

IntimacyTier = Literal["romantic_warmth", "suggestive_intimate", "explicit_adult"]
RelationshipStageLabel = Literal[
    "stranger", "acquaintance", "friend", "close_friend", "ambiguous", "lover"
]
VetoActor = Literal["none", "counterpart", "character", "boundary"]

_ADULT_TIERS = frozenset({"suggestive_intimate", "explicit_adult"})
_SUGGESTIVE_STAGE_FLOOR = frozenset({"close_friend", "ambiguous", "lover"})
_WARMTH_STAGE_FLOOR = frozenset({"close_friend", "ambiguous", "lover"})

INTIMATE_BOUNDARY_EXACT_SCOPES = frozenset(
    {
        "intimate",
        "intimacy",
        "adult",
        "adult_media",
        "intimate_media",
        "explicit_adult",
        "sexual_suggestive",
        "sexual_content",
        "physical_intimacy",
        "all_intimacy",
    }
)
INTIMATE_BOUNDARY_PREFIXES = (
    "boundary:intimate",
    "boundary:adult",
    "boundary:sexual",
    "scope:intimate",
    "scope:adult",
    "scope:sexual",
    "intimate:",
    "adult:",
)


def _canonical_digest(value: object) -> str:
    payload = json.dumps(
        canonicalize_json_value(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_aware(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _window_covers(values: object, at_logical_time: datetime) -> bool:
    valid_from = getattr(values, "valid_from", None)
    expires_at = getattr(values, "expires_at", None)
    at_utc = _as_utc(at_logical_time)
    if isinstance(valid_from, datetime) and _is_aware(valid_from):
        if _as_utc(valid_from) > at_utc:
            return False
    elif valid_from is not None:
        return False
    if expires_at is None:
        return True
    if not isinstance(expires_at, datetime) or not _is_aware(expires_at):
        return False
    return at_utc < _as_utc(expires_at)


def is_intimate_boundary_scope(scope_ref: str | None) -> bool:
    if not isinstance(scope_ref, str) or not scope_ref.strip():
        return False
    normalized = scope_ref.strip().lower()
    if normalized in INTIMATE_BOUNDARY_EXACT_SCOPES:
        return True
    return any(normalized.startswith(prefix) for prefix in INTIMATE_BOUNDARY_PREFIXES)


class WeAreStageVerification(FrozenModel):
    subject_ref: str = Field(min_length=1, max_length=256)
    stage: RelationshipStageLabel
    is_ambiguous_unlocked: bool
    is_lover_mutually_confirmed: bool
    verified_commitment_ids: tuple[str, ...] = ()
    source_event_refs: tuple[str, ...] = ()
    stage_note: str = Field(min_length=1, max_length=128)


class AdultEligibilityAttestation(FrozenModel):
    eligible: bool
    deployment_enabled: bool
    capability_active: bool
    capability_grant_id: str | None = None
    capability_event_ref: str | None = None
    consent_grant_active: bool
    consent_grant_id: str | None = None
    consent_grantor_ref: str | None = None
    consent_event_ref: str | None = None
    revocable: bool
    reason_code: str = Field(min_length=1, max_length=128)


class MutualIntimateConsentContract(FrozenModel):
    schema_version: Literal["intimate-consent-contract.1"] = (
        INTIMATE_CONSENT_CONTRACT_VERSION
    )
    recipient_ref: str = Field(min_length=1, max_length=256)
    character_ref: str = Field(min_length=1, max_length=256)
    intimacy_tier: IntimacyTier
    authorized: bool
    reason_code: str = Field(min_length=1, max_length=128)
    relationship_stage: RelationshipStageLabel | None = None
    we_are_verification: WeAreStageVerification | None = None
    adult_eligibility: AdultEligibilityAttestation
    counterpart_consented: bool
    character_willing: bool
    unilateral_veto_active: bool
    veto_actor: VetoActor = "none"
    revoked_at: datetime | None = None
    cooling_off: bool = False
    cooling_off_until: datetime | None = None
    ambiguous_courtship_allowed: bool = Field(default=False, exclude_if=lambda v: not v)
    evaluated_at: datetime
    source_event_refs: tuple[str, ...] = ()
    contract_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def contract_is_consistent_and_hashed(self) -> "MutualIntimateConsentContract":
        if not _is_aware(self.evaluated_at):
            raise ValueError("intimate consent evaluated_at must be timezone-aware")
        if self.recipient_ref == self.character_ref:
            raise ValueError("intimate consent recipient must not equal character subject")
        if self.authorized:
            if self.unilateral_veto_active or self.cooling_off:
                raise ValueError("authorized consent contract cannot have active veto or cooling_off")
            if self.intimacy_tier in _ADULT_TIERS and (
                not self.counterpart_consented
                or not self.character_willing
                or not self.adult_eligibility.eligible
            ):
                raise ValueError("adult tier authorization requires mutual consent and adult eligibility")
            if self.intimacy_tier == "explicit_adult" and (
                self.we_are_verification is None
                or (
                    not self.we_are_verification.is_lover_mutually_confirmed
                    and not (
                        self.ambiguous_courtship_allowed
                        and self.we_are_verification.is_ambiguous_unlocked
                    )
                )
            ):
                raise ValueError("explicit_adult tier requires verified mutual we_are lover confirmation")
        expected = _canonical_digest(
            self.model_dump(mode="json", exclude={"contract_digest"}, exclude_none=True)
        )
        if self.contract_digest != expected:
            raise ValueError("intimate consent contract digest does not bind its contents")
        return self


def _build_contract(**fields: object) -> MutualIntimateConsentContract:
    draft = MutualIntimateConsentContract.model_construct(
        schema_version=INTIMATE_CONSENT_CONTRACT_VERSION,
        contract_digest="0" * 64,
        **fields,
    )
    digest = _canonical_digest(
        draft.model_dump(mode="json", exclude={"contract_digest"}, exclude_none=True)
    )
    return MutualIntimateConsentContract(
        **fields,  # type: ignore[arg-type]
        contract_digest=digest,
    )


def verify_we_are_stage(
    projection: object,
    *,
    subject_ref: str,
) -> WeAreStageVerification | None:
    from .relationship_reducers import (
        COMMITMENT_ONLY_RELATIONSHIP_STAGES,
        relationship_stage_is_mutually_confirmed_we_are,
    )
    states = tuple(getattr(projection, "relationship_states", ()) or ())
    matches = tuple(
        item for item in states if getattr(item, "subject_ref", None) == subject_ref
    )
    if len(matches) != 1:
        return None
    state = matches[0]
    stage = getattr(state, "stage", None)
    if stage not in {
        "stranger",
        "acquaintance",
        "friend",
        "close_friend",
        "ambiguous",
        "lover",
    }:
        return None
    commitments = tuple(getattr(projection, "relationship_commitments", ()) or ())
    is_lover_confirmed = relationship_stage_is_mutually_confirmed_we_are(
        state=state,
        commitments=commitments,
        required_stage="lover",
    )
    verified_ids: list[str] = []
    source_refs: list[str] = []
    origin = getattr(state, "origin", None)
    origin_ref = getattr(origin, "accepted_event_ref", None) if origin is not None else None
    if isinstance(origin_ref, str) and origin_ref:
        source_refs.append(origin_ref)
    state_commitment_refs = set(getattr(state, "commitment_refs", ()) or ())
    for item in commitments:
        cid = getattr(item, "commitment_id", None)
        if (
            cid in state_commitment_refs
            and getattr(item, "subject_ref", None) == subject_ref
            and getattr(item, "status", None) == "active"
        ):
            if isinstance(cid, str):
                verified_ids.append(cid)
            c_origin = getattr(item, "origin", None)
            c_ref = getattr(c_origin, "accepted_event_ref", None) if c_origin is not None else None
            if isinstance(c_ref, str) and c_ref:
                source_refs.append(c_ref)
            proof = getattr(item, "delivery_proof", None)
            r_ref = getattr(proof, "receipt_event_ref", None) if proof is not None else None
            if isinstance(r_ref, str) and r_ref:
                source_refs.append(r_ref)
    if stage == "lover":
        stage_note = (
            "verified_lover_commitment"
            if is_lover_confirmed
            else "lover_missing_commitment_proof"
        )
    elif stage == "ambiguous":
        stage_note = (
            "ambiguous_organic_unlocked"
            if "ambiguous" not in COMMITMENT_ONLY_RELATIONSHIP_STAGES
            else "ambiguous_commitment_stage"
        )
    else:
        stage_note = f"stage_{stage}"
    return WeAreStageVerification(
        subject_ref=subject_ref,
        stage=stage,
        is_ambiguous_unlocked=stage in {"ambiguous", "lover"},
        is_lover_mutually_confirmed=is_lover_confirmed,
        verified_commitment_ids=tuple(dict.fromkeys(verified_ids)),
        source_event_refs=tuple(dict.fromkeys(source_refs)),
        stage_note=stage_note,
    )


def detect_unilateral_intimate_boundary_veto(
    projection: object,
    *,
    subject_ref: str | None,
    at_logical_time: datetime,
) -> tuple[bool, tuple[str, ...], datetime | None]:
    """Detect any active, non-expired intimate/adult boundary veto for ``subject_ref``."""
    at_utc = _as_utc(at_logical_time)
    source_refs: list[str] = []
    latest_opened: datetime | None = None
    for boundary in getattr(projection, "boundaries", ()) or ():
        if getattr(boundary, "status", None) != "active":
            continue
        b_subject = getattr(boundary, "subject_ref", None)
        if subject_ref is not None and b_subject != subject_ref:
            continue
        if not is_intimate_boundary_scope(getattr(boundary, "scope_ref", None)):
            continue
        expires_at = getattr(boundary, "expires_at", None)
        if isinstance(expires_at, datetime) and _is_aware(expires_at):
            if at_utc >= _as_utc(expires_at):
                continue
        origin = getattr(boundary, "origin", None)
        ref = getattr(origin, "accepted_event_ref", None) if origin is not None else None
        if isinstance(ref, str) and ref:
            source_refs.append(ref)
        updated_at = getattr(boundary, "updated_at", None) or getattr(boundary, "opened_at", None)
        if isinstance(updated_at, datetime) and _is_aware(updated_at):
            if latest_opened is None or _as_utc(updated_at) > _as_utc(latest_opened):
                latest_opened = updated_at
    return bool(source_refs or latest_opened is not None), tuple(dict.fromkeys(source_refs)), latest_opened


def is_adult_media_consent_id(consent_id: str | None) -> bool:
    """Return True for the primary adult-media consent ID or a namespaced successor grant."""
    if not isinstance(consent_id, str) or not consent_id:
        return False
    return consent_id == ADULT_MEDIA_CONSENT_ID or consent_id.startswith(
        f"{ADULT_MEDIA_CONSENT_ID}:"
    )


def _select_latest_adult_media_consent(
    projection: object,
    *,
    recipient_ref: str | None,
) -> object | None:
    """Select the latest adult-media consent grant (fail-closed: revoked wins timestamp ties)."""
    matching = [
        item
        for item in (getattr(projection, "consent_grants", ()) or ())
        if is_adult_media_consent_id(getattr(item, "consent_id", None))
    ]
    if not matching:
        return None
    if recipient_ref is not None:
        by_recipient = [
            item
            for item in matching
            if getattr(getattr(item, "values", None), "grantor_ref", None) == recipient_ref
        ]
        if by_recipient:
            matching = by_recipient

    def _sort_key(item: object) -> tuple[datetime, int, int, str]:
        updated = getattr(item, "updated_at", None)
        updated_utc = (
            _as_utc(updated)
            if isinstance(updated, datetime) and _is_aware(updated)
            else datetime.min.replace(tzinfo=UTC)
        )
        status = getattr(getattr(item, "values", None), "status", None)
        revoked_priority = 1 if status == "revoked" else 0
        rev = int(getattr(item, "entity_revision", 0) or 0)
        cid = str(getattr(item, "consent_id", "") or "")
        return (updated_utc, revoked_priority, rev, cid)

    return max(matching, key=_sort_key)


def detect_consent_revocation_and_cooling_off(
    projection: object,
    *,
    at_logical_time: datetime,
    recipient_ref: str | None = None,
    cooling_off_seconds: int = DEFAULT_CONSENT_COOLING_OFF_SECONDS,
) -> tuple[datetime | None, bool, datetime | None, tuple[str, ...]]:
    """Inspect adult consent grant & transition history for revocation and cooling-off."""
    revoked_at: datetime | None = None
    source_refs: list[str] = []

    for consent in getattr(projection, "consent_grants", ()) or ():
        if not is_adult_media_consent_id(getattr(consent, "consent_id", None)):
            continue
        values = getattr(consent, "values", None)
        grantor = getattr(values, "grantor_ref", None) if values is not None else None
        if recipient_ref is not None and grantor != recipient_ref:
            continue
        if getattr(values, "status", None) == "revoked":
            updated_at = getattr(consent, "updated_at", None)
            if isinstance(updated_at, datetime) and _is_aware(updated_at):
                if revoked_at is None or _as_utc(updated_at) > _as_utc(revoked_at):
                    revoked_at = updated_at
            origin = getattr(consent, "origin", None)
            ev_ref = getattr(origin, "event_ref", None) if origin is not None else None
            if isinstance(ev_ref, str) and ev_ref:
                source_refs.append(ev_ref)

    for transition in getattr(projection, "consent_transitions", ()) or ():
        if not is_adult_media_consent_id(getattr(transition, "consent_id", None)):
            continue
        if getattr(transition, "operation", None) != "revoke":
            continue
        values_after = getattr(transition, "values_after", None)
        grantor = getattr(values_after, "grantor_ref", None) if values_after is not None else None
        if recipient_ref is not None and grantor is not None and grantor != recipient_ref:
            continue
        changed_at = getattr(transition, "changed_at", None)
        if isinstance(changed_at, datetime) and _is_aware(changed_at):
            if revoked_at is None or _as_utc(changed_at) > _as_utc(revoked_at):
                revoked_at = changed_at
        origin = getattr(transition, "origin", None)
        ev_ref = getattr(origin, "event_ref", None) if origin is not None else None
        if isinstance(ev_ref, str) and ev_ref:
            source_refs.append(ev_ref)

    if revoked_at is None or cooling_off_seconds <= 0:
        return revoked_at, False, None, tuple(dict.fromkeys(source_refs))

    cooling_until = revoked_at + timedelta(seconds=cooling_off_seconds)
    cooling_active = _as_utc(at_logical_time) < _as_utc(cooling_until)
    return revoked_at, cooling_active, cooling_until, tuple(dict.fromkeys(source_refs))


def _resolve_character_willingness(
    *,
    projection: object,
    recipient_ref: str,
    at_logical_time: datetime,
    declared_display: object | None,
    ledger: object | None,
) -> tuple[bool, str | None, datetime | None, tuple[str, ...]]:
    """Return (character_willing, media_intent, withdrawn_at, source_event_refs)."""
    from .declared_display_contract import (
        DECLARED_DISPLAY_EVENT_TYPES,
        DECLARED_DISPLAY_RECORDED,
        DECLARED_DISPLAY_WITHDRAWN,
        DeclaredDisplayRecordedPayload,
        DeclaredDisplayWithdrawnPayload,
        live_declared_display,
    )
    source_refs: list[str] = []
    withdrawn_at: datetime | None = None
    live_display = declared_display

    if ledger is not None:
        live_display = live_declared_display(
            ledger=ledger,
            projection=projection,
            recipient_ref=recipient_ref,
            at_logical_time=at_logical_time,
        )
        for ref in getattr(projection, "committed_world_event_refs", ()) or ():
            if getattr(ref, "event_type", None) not in DECLARED_DISPLAY_EVENT_TYPES:
                continue
            event_id = getattr(ref, "event_id", None)
            payload_hash = getattr(ref, "payload_hash", None)
            if not isinstance(event_id, str) or not isinstance(payload_hash, str):
                continue
            located = ledger.lookup_event_commit(event_id)
            if located is None or located[0].payload_hash != payload_hash:
                continue
            event = located[0]
            if event.event_type == DECLARED_DISPLAY_WITHDRAWN:
                try:
                    w = DeclaredDisplayWithdrawnPayload.model_validate_json(event.payload_json)
                except ValueError:
                    continue
                if w.recipient_ref == recipient_ref:
                    source_refs.append(event.event_id)
                    if _is_aware(w.withdrawn_at) and (
                        withdrawn_at is None or _as_utc(w.withdrawn_at) > _as_utc(withdrawn_at)
                    ):
                        withdrawn_at = w.withdrawn_at
            elif event.event_type == DECLARED_DISPLAY_RECORDED:
                try:
                    r = DeclaredDisplayRecordedPayload.model_validate_json(event.payload_json)
                except ValueError:
                    continue
                if r.recipient_ref == recipient_ref and live_display is not None:
                    if getattr(live_display, "event_id", None) == event.event_id:
                        source_refs.append(event.event_id)
    else:
        display_event_id = getattr(live_display, "event_id", None) if live_display is not None else None
        display_rev: int | None = None
        latest_withdrawn_rev: int | None = None
        for ref in getattr(projection, "committed_world_event_refs", ()) or ():
            etype = getattr(ref, "event_type", None)
            ev_id = getattr(ref, "event_id", None)
            rev = getattr(ref, "world_revision", None)
            at = getattr(ref, "logical_time", None)
            if etype == DECLARED_DISPLAY_RECORDED and ev_id == display_event_id:
                display_rev = rev if isinstance(rev, int) else None
                if isinstance(ev_id, str):
                    source_refs.append(ev_id)
            elif etype == DECLARED_DISPLAY_WITHDRAWN:
                if isinstance(ev_id, str):
                    source_refs.append(ev_id)
                if isinstance(rev, int) and (latest_withdrawn_rev is None or rev > latest_withdrawn_rev):
                    latest_withdrawn_rev = rev
                if isinstance(at, datetime) and _is_aware(at) and (
                    withdrawn_at is None or _as_utc(at) > _as_utc(withdrawn_at)
                ):
                    withdrawn_at = at
        if live_display is not None and latest_withdrawn_rev is not None:
            if display_rev is None or latest_withdrawn_rev > display_rev:
                live_display = None
        if live_display is not None and isinstance(display_event_id, str) and display_event_id:
            source_refs.append(display_event_id)

    if live_display is None:
        return False, None, withdrawn_at, tuple(dict.fromkeys(source_refs))
    if getattr(live_display, "recipient_ref", None) != recipient_ref:
        return False, None, withdrawn_at, tuple(dict.fromkeys(source_refs))
    intent = getattr(live_display, "media_intent", None)
    if intent not in {"sexual_suggestive", "explicit_adult"}:
        return False, None, withdrawn_at, tuple(dict.fromkeys(source_refs))
    return True, intent, withdrawn_at, tuple(dict.fromkeys(source_refs))


def evaluate_adult_eligibility(
    *,
    enabled: bool,
    projection: object,
    at_logical_time: datetime | None,
    recipient_ref: str | None = None,
) -> AdultEligibilityAttestation:
    if not enabled:
        return AdultEligibilityAttestation(
            eligible=False,
            deployment_enabled=False,
            capability_active=False,
            consent_grant_active=False,
            revocable=False,
            reason_code="adult_media_disabled",
        )
    if at_logical_time is None or not _is_aware(at_logical_time):
        return AdultEligibilityAttestation(
            eligible=False,
            deployment_enabled=True,
            capability_active=False,
            consent_grant_active=False,
            revocable=False,
            reason_code="logical_time_invalid",
        )
    capability = next(
        (
            item
            for item in (getattr(projection, "capability_grants", ()) or ())
            if getattr(item, "grant_id", None) == ADULT_MEDIA_CAPABILITY_ID
        ),
        None,
    )
    consent = _select_latest_adult_media_consent(projection, recipient_ref=recipient_ref)
    cap_values = getattr(capability, "values", None) if capability is not None else None
    cap_origin = getattr(capability, "origin", None) if capability is not None else None
    cap_event_ref = getattr(cap_origin, "event_ref", None) if cap_origin is not None else None
    cap_active = (
        cap_values is not None
        and getattr(cap_values, "state", None) == "active"
        and getattr(cap_values, "capability_kind", None) == ADULT_MEDIA_CAPABILITY_KIND
        and _window_covers(cap_values, at_logical_time)
    )

    consent_values = getattr(consent, "values", None) if consent is not None else None
    consent_origin = getattr(consent, "origin", None) if consent is not None else None
    consent_event_ref = (
        getattr(consent_origin, "event_ref", None) if consent_origin is not None else None
    )
    consent_grantor = (
        getattr(consent_values, "grantor_ref", None) if consent_values is not None else None
    )
    consent_status = (
        getattr(consent_values, "status", None) if consent_values is not None else None
    )
    consent_revocable = bool(
        consent_values is not None and getattr(consent_values, "revocable", True) is not False
    )
    consent_scope_ok = consent_values is not None and (
        ADULT_MEDIA_ACTION_SCOPE in tuple(getattr(consent_values, "action_scope_refs", ()) or ())
    )
    consent_window_ok = consent_values is not None and _window_covers(
        consent_values, at_logical_time
    )
    recipient_ok = recipient_ref is None or consent_grantor == recipient_ref

    consent_active = (
        consent_values is not None
        and consent_status == "active"
        and consent_revocable
        and consent_scope_ok
        and consent_window_ok
        and recipient_ok
    )

    if not cap_active:
        reason = "adult_capability_missing_or_inactive"
    elif consent_values is None:
        reason = "counterpart_consent_missing"
    elif consent_status == "revoked":
        reason = "counterpart_consent_revoked"
    elif not consent_revocable:
        reason = "counterpart_consent_not_revocable"
    elif not recipient_ok:
        reason = "counterpart_consent_recipient_mismatch"
    elif not consent_scope_ok:
        reason = "counterpart_consent_scope_missing"
    elif consent_status != "active" or not consent_window_ok:
        reason = "counterpart_consent_window_closed"
    else:
        reason = "adult_eligible"

    return AdultEligibilityAttestation(
        eligible=cap_active and consent_active,
        deployment_enabled=True,
        capability_active=cap_active,
        capability_grant_id=ADULT_MEDIA_CAPABILITY_ID if capability is not None else None,
        capability_event_ref=cap_event_ref if isinstance(cap_event_ref, str) else None,
        consent_grant_active=consent_active,
        consent_grant_id=(
            str(getattr(consent, "consent_id", ADULT_MEDIA_CONSENT_ID))
            if consent is not None
            else None
        ),
        consent_grantor_ref=consent_grantor if isinstance(consent_grantor, str) else None,
        consent_event_ref=consent_event_ref if isinstance(consent_event_ref, str) else None,
        revocable=consent_revocable,
        reason_code=reason,
    )


def evaluate_mutual_intimate_consent(
    *,
    enabled: bool,
    projection: object,
    character_ref: str,
    recipient_ref: str,
    intimacy_tier: IntimacyTier,
    at_logical_time: datetime,
    declared_display: object | None = None,
    ledger: object | None = None,
    cooling_off_seconds: int = DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    character_actively_sharing: bool = False,
    allow_character_reconsideration: bool = False,
    allow_ambiguous_courtship: bool = False,
) -> MutualIntimateConsentContract:
    """Deterministically evaluate content-level mutual consent fail-closed."""
    if not _is_aware(at_logical_time):
        raise ValueError("at_logical_time must be timezone-aware")
    if not character_ref or not recipient_ref or character_ref == recipient_ref:
        raise ValueError("character_ref and recipient_ref must be distinct non-empty refs")

    we_are = verify_we_are_stage(projection, subject_ref=recipient_ref)
    stage = we_are.stage if we_are is not None else None
    adult_elig = evaluate_adult_eligibility(
        enabled=enabled,
        projection=projection,
        at_logical_time=at_logical_time,
        recipient_ref=recipient_ref,
    )
    boundary_veto, boundary_refs, boundary_at = detect_unilateral_intimate_boundary_veto(
        projection,
        subject_ref=recipient_ref,
        at_logical_time=at_logical_time,
    )
    consent_revoked_at, consent_cooling, consent_cooling_until, revocation_refs = (
        detect_consent_revocation_and_cooling_off(
            projection,
            at_logical_time=at_logical_time,
            recipient_ref=recipient_ref,
            cooling_off_seconds=cooling_off_seconds,
        )
    )
    character_willing, media_intent, withdrawn_at, display_refs = _resolve_character_willingness(
        projection=projection,
        recipient_ref=recipient_ref,
        at_logical_time=at_logical_time,
        declared_display=declared_display,
        ledger=ledger,
    )

    revoked_candidates = [
        ts for ts in (consent_revoked_at, withdrawn_at) if isinstance(ts, datetime)
    ]
    latest_revoked_at = (
        max(revoked_candidates, key=_as_utc) if revoked_candidates else None
    )
    if character_actively_sharing:
        character_willing = True
    withdrawal_cooling_until = (
        withdrawn_at + timedelta(seconds=cooling_off_seconds)
        if (
            not allow_character_reconsideration
            and withdrawn_at is not None
            and cooling_off_seconds > 0
        )
        else None
    )
    withdrawal_cooling = (
        withdrawal_cooling_until is not None
        and _as_utc(at_logical_time) < _as_utc(withdrawal_cooling_until)
    )

    cooling_candidates = [
        ts
        for ts, active in (
            (consent_cooling_until, consent_cooling),
            (withdrawal_cooling_until, withdrawal_cooling),
        )
        if active and ts is not None
    ]
    cooling_off = bool(cooling_candidates)
    cooling_off_until = (
        max(cooling_candidates, key=_as_utc) if cooling_candidates else None
    )

    source_refs: list[str] = []
    if we_are is not None:
        source_refs.extend(we_are.source_event_refs)
    if adult_elig.capability_event_ref:
        source_refs.append(adult_elig.capability_event_ref)
    if adult_elig.consent_event_ref:
        source_refs.append(adult_elig.consent_event_ref)
    source_refs.extend(boundary_refs)
    source_refs.extend(revocation_refs)
    source_refs.extend(display_refs)
    dedup_refs = tuple(sorted(set(source_refs)))

    counterpart_consented = adult_elig.consent_grant_active and not consent_cooling

    def make_result(
        *,
        authorized: bool,
        reason_code: str,
        veto_active: bool = False,
        veto_actor: VetoActor = "none",
        effective_cooling: bool = cooling_off,
        effective_cooling_until: datetime | None = cooling_off_until,
    ) -> MutualIntimateConsentContract:
        return _build_contract(
            recipient_ref=recipient_ref,
            character_ref=character_ref,
            intimacy_tier=intimacy_tier,
            authorized=authorized,
            reason_code=reason_code,
            relationship_stage=stage,
            we_are_verification=we_are,
            adult_eligibility=adult_elig,
            counterpart_consented=counterpart_consented,
            character_willing=character_willing,
            unilateral_veto_active=veto_active,
            veto_actor=veto_actor,
            revoked_at=latest_revoked_at or boundary_at,
            cooling_off=effective_cooling,
            cooling_off_until=effective_cooling_until,
            ambiguous_courtship_allowed=allow_ambiguous_courtship,
            evaluated_at=at_logical_time,
            source_event_refs=dedup_refs,
        )

    # 1. Fail-closed unilateral boundary veto (applies across ALL intimacy tiers!)
    if boundary_veto:
        return make_result(
            authorized=False,
            reason_code="unilateral_boundary_veto_active",
            veto_active=True,
            veto_actor="boundary",
        )

    # 2. Relationship existence & floor
    if we_are is None or stage is None:
        return make_result(
            authorized=False,
            reason_code="relationship_missing",
        )

    # 3. Non-adult romantic warmth tier (clearly separated from adult sexual consent!)
    if intimacy_tier == "romantic_warmth":
        if stage not in _WARMTH_STAGE_FLOOR:
            return make_result(
                authorized=False,
                reason_code="relationship_stage_below_floor",
            )
        return make_result(
            authorized=True,
            reason_code="authorized_romantic_warmth_non_adult",
            veto_active=False,
            veto_actor="none",
            effective_cooling=False,
            effective_cooling_until=None,
        )

    # 4. Adult tiers (`suggestive_intimate` / `explicit_adult`):
    #    Check explicit revocation & unilateral withdrawal first (fail closed immediately!)
    if adult_elig.reason_code == "counterpart_consent_revoked":
        return make_result(
            authorized=False,
            reason_code="counterpart_consent_revoked",
            veto_active=True,
            veto_actor="counterpart",
        )
    if not allow_character_reconsideration and withdrawn_at is not None and not character_willing:
        return make_result(
            authorized=False,
            reason_code="character_willingness_withdrawn",
            veto_active=True,
            veto_actor="character",
        )
    if cooling_off:
        veto_actor: VetoActor = (
            "counterpart" if consent_cooling else "character"
        )
        return make_result(
            authorized=False,
            reason_code="cooling_off_active",
            veto_active=True,
            veto_actor=veto_actor,
        )

    # 5. Adult Eligibility attestation (deployment switch + capability + revocable counterpart consent)
    if not adult_elig.eligible:
        return make_result(
            authorized=False,
            reason_code=adult_elig.reason_code,
        )

    # 6. Relationship stage floor & mutual `we_are` confirmation for explicit_adult
    if intimacy_tier == "suggestive_intimate":
        if stage not in _SUGGESTIVE_STAGE_FLOOR:
            return make_result(
                authorized=False,
                reason_code="relationship_stage_below_floor",
            )
    elif intimacy_tier == "explicit_adult":
        if not we_are.is_lover_mutually_confirmed and not (
            allow_ambiguous_courtship and stage in {"ambiguous", "lover"}
        ):
            return make_result(
                authorized=False,
                reason_code="lover_we_are_confirmation_missing",
            )

    # 7. Character active willingness — in live turns, active selection itself attests willingness.
    if not character_willing:
        return make_result(
            authorized=False,
            reason_code="character_willingness_missing",
        )
    if (
        intimacy_tier == "explicit_adult"
        and not character_actively_sharing
        and media_intent != "explicit_adult"
    ):
        return make_result(
            authorized=False,
            reason_code="character_willingness_tier_insufficient",
        )

    return make_result(
        authorized=True,
        reason_code="authorized",
        veto_active=False,
        veto_actor="none",
        effective_cooling=False,
        effective_cooling_until=None,
    )


__all__ = [
    "ADULT_MEDIA_ACTION_SCOPE",
    "ADULT_MEDIA_CAPABILITY_ID",
    "ADULT_MEDIA_CAPABILITY_KIND",
    "ADULT_MEDIA_CONSENT_ID",
    "AdultEligibilityAttestation",
    "DEFAULT_CONSENT_COOLING_OFF_SECONDS",
    "INTIMATE_BOUNDARY_EXACT_SCOPES",
    "INTIMATE_BOUNDARY_PREFIXES",
    "INTIMATE_CONSENT_CONTRACT_VERSION",
    "IntimacyTier",
    "MutualIntimateConsentContract",
    "RelationshipStageLabel",
    "VetoActor",
    "WeAreStageVerification",
    "detect_consent_revocation_and_cooling_off",
    "detect_unilateral_intimate_boundary_veto",
    "evaluate_adult_eligibility",
    "evaluate_mutual_intimate_consent",
    "is_intimate_boundary_scope",
    "verify_we_are_stage",
]
