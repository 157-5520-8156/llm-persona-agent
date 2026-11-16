"""Operator provisioning for the World v2 media-provider enforcement chain.
A media ``ActionAuthorized`` is reducible only when the ledger already holds
the full enforcement vertical: root-signed actor authorities, an operator
capability, user consent, a privacy policy, and one ``ProviderMediaGrant``
per media capability kind.  Nothing in the runtime composition may
manufacture that authority, so this module gives the deployment operator an
explicit, idempotent provisioning command instead.
The deployment root *private* key never lives in this repository.  The
operator supplies the ed25519 seed (hex) whose verify key is already pinned
in :mod:`actor_authority_events`; an unknown key is rejected before anything
is written.  Every event this module writes is verified by the same reducers
that verify it on replay, so a wrong chain fails at provisioning time rather
than poisoning the ledger.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Mapping
from nacl.signing import SigningKey
from .actor_authority_events import (
    ROOT_KEYSET_DIGEST,
    ROOT_KEYSET_VERSION,
    ROOT_PUBLIC_KEYS,
    actor_authority_mutation_hash,
    root_envelope_signature_message,
)
from .actor_authority_reducers import ACTOR_AUTHORITY_POLICY_DIGEST
from .authorization_events import (
    CAPABILITY_POLICY_DIGEST,
    CONSENT_POLICY_DIGEST,
    ENFORCEMENT_EXTERNAL_PRINCIPAL_AUTH_POLICY_DIGEST,
    PRIVACY_POLICY_DIGEST,
    authorization_intent_hash,
    authorization_mutation_hash,
    authorization_scope_hash,
)
from .event_identity import domain_idempotency_key
from .media_provider_grants import ProviderMediaGrantRecordedPayload
from .schemas import ProviderMediaGrant, WorldEvent
_LOG = logging.getLogger(__name__)
MEDIA_PLANNING_GRANT_ID = "grant:world-v2:media-planning"
MEDIA_RENDER_GRANT_ID = "grant:world-v2:media-render"
MEDIA_INSPECTION_GRANT_ID = "grant:world-v2:media-inspection"
MEDIA_REPAIR_GRANT_ID = "grant:world-v2:media-repair"
MEDIA_SELECTION_ACCEPTANCE_ACTOR = "worker:world-v2:media-selection-acceptance"
MEDIA_CONTINUATION_ACTOR = "worker:world-v2:media-continuation"
_USER_AUTHORITY_ID = "authority:world-v2:media-user"
_OPERATOR_AUTHORITY_ID = "authority:world-v2:media-operator"
_CAPABILITY_IDS = {
    "media_planning": "capability:world-v2:media-planning",
    "media_render": "capability:world-v2:media-render",
    "media_inspection": "capability:world-v2:media-inspection",
    "media_repair": "capability:world-v2:media-repair",
}
_CONSENT_IDS = {
    MEDIA_SELECTION_ACCEPTANCE_ACTOR: "consent:world-v2:media-selection",
    MEDIA_CONTINUATION_ACTOR: "consent:world-v2:media-continuation",
}
_PRIVACY_POLICY_ID = "privacy:world-v2:media"
_GRANT_MATRIX: tuple[tuple[str, str, str, str], ...] = (
    (MEDIA_PLANNING_GRANT_ID, "media_planning", MEDIA_SELECTION_ACCEPTANCE_ACTOR, "provider:media-planner"),
    (MEDIA_RENDER_GRANT_ID, "media_render", MEDIA_CONTINUATION_ACTOR, "provider:media-renderer"),
    (MEDIA_INSPECTION_GRANT_ID, "media_inspection", MEDIA_CONTINUATION_ACTOR, "provider:media-inspector"),
    (MEDIA_REPAIR_GRANT_ID, "media_repair", MEDIA_CONTINUATION_ACTOR, "provider:media-renderer"),
)
def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
__all__ = [
    "MEDIA_CONTINUATION_ACTOR",
    "MEDIA_INSPECTION_GRANT_ID",
    "MEDIA_PLANNING_GRANT_ID",
    "MEDIA_REPAIR_GRANT_ID",
    "MEDIA_RENDER_GRANT_ID",
    "MEDIA_SELECTION_ACCEPTANCE_ACTOR",
    ]
