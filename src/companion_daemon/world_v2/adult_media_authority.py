from __future__ import annotations

from datetime import datetime

from .intimate_consent_contract import (
    ADULT_MEDIA_ACTION_SCOPE,
    ADULT_MEDIA_CAPABILITY_ID,
    ADULT_MEDIA_CAPABILITY_KIND,
    ADULT_MEDIA_CONSENT_ID,
    DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    IntimacyTier,
    MutualIntimateConsentContract,
    detect_consent_revocation_and_cooling_off,
    detect_unilateral_intimate_boundary_veto,
    evaluate_adult_eligibility,
    evaluate_mutual_intimate_consent,
)


def evaluate_adult_media_authority(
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
) -> MutualIntimateConsentContract:
    """Evaluate the full fail-closed content-level mutual consent contract."""
    return evaluate_mutual_intimate_consent(
        enabled=enabled,
        projection=projection,
        character_ref=character_ref,
        recipient_ref=recipient_ref,
        intimacy_tier=intimacy_tier,
        at_logical_time=at_logical_time,
        declared_display=declared_display,
        ledger=ledger,
        cooling_off_seconds=cooling_off_seconds,
    )


def adult_media_is_authorized(
    *,
    enabled: bool,
    projection: object,
    at_logical_time: datetime | None,
    recipient_ref: str | None = None,
    character_ref: str | None = None,
    intimacy_tier: IntimacyTier | None = None,
    declared_display: object | None = None,
    ledger: object | None = None,
    cooling_off_seconds: int = DEFAULT_CONSENT_COOLING_OFF_SECONDS,
) -> bool:
    """Fail-closed adult media authorization with unilateral veto and optional mutual consent.

    When ``intimacy_tier`` is provided (along with ``recipient_ref`` and ``character_ref``),
    enforces the full content-level ``MutualIntimateConsentContract`` (separation of
    warmth/stage from explicit revocable mutual consent, verified ``we_are`` ``lover``
    confirmation for ``explicit_adult``, unilateral veto, and cooling-off).

    In legacy 3-argument mode (``enabled``, ``projection``, ``at_logical_time``), preserves
    backward-compatible capability/consent checks while additionally enforcing:
    - consent must be revocable (no blanket permanent consent),
    - zero active unilateral intimate/adult boundary vetoes,
    - zero active post-revocation cooling-off windows.
    """
    if not enabled or at_logical_time is None:
        return False
    if intimacy_tier is not None:
        if not recipient_ref or not character_ref:
            return False
        contract = evaluate_mutual_intimate_consent(
            enabled=enabled,
            projection=projection,
            character_ref=character_ref,
            recipient_ref=recipient_ref,
            intimacy_tier=intimacy_tier,
            at_logical_time=at_logical_time,
            declared_display=declared_display,
            ledger=ledger,
            cooling_off_seconds=cooling_off_seconds,
        )
        return contract.authorized

    attestation = evaluate_adult_eligibility(
        enabled=enabled,
        projection=projection,
        at_logical_time=at_logical_time,
        recipient_ref=recipient_ref,
    )
    if not attestation.eligible:
        return False
    effective_recipient = recipient_ref or attestation.consent_grantor_ref
    boundary_veto, _b_refs, _b_at = detect_unilateral_intimate_boundary_veto(
        projection,
        subject_ref=effective_recipient,
        at_logical_time=at_logical_time,
    )
    if boundary_veto:
        return False
    _revoked_at, cooling_off, _cooling_until, _r_refs = (
        detect_consent_revocation_and_cooling_off(
            projection,
            at_logical_time=at_logical_time,
            recipient_ref=effective_recipient,
            cooling_off_seconds=cooling_off_seconds,
        )
    )
    if cooling_off:
        return False
    return True


__all__ = [
    "ADULT_MEDIA_ACTION_SCOPE",
    "ADULT_MEDIA_CAPABILITY_ID",
    "ADULT_MEDIA_CAPABILITY_KIND",
    "ADULT_MEDIA_CONSENT_ID",
    "adult_media_is_authorized",
    "evaluate_adult_media_authority",
]
