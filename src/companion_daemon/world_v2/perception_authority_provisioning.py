"""Operator provisioning for the World v2 perception enforcement chain.
A perception ``ActionAuthorized`` is reducible only when the ledger already
holds the perception vertical's full enforcement authority: root-signed actor
authorities, a read-only ``perception_tool`` capability for the companion, the
user's consent covering ``data:image_content``, and a privacy policy naming
the companion and platform adapter as the only viewers.  Nothing in runtime
composition may manufacture that authority, so this module mirrors the media
lane's explicit, idempotent operator provisioning command.
The chain is deliberately vision-only: transcription stays unprovisioned (and
therefore fail-closed) until an audio archive exists.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import timedelta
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
from .schemas import WorldEvent
_LOG = logging.getLogger(__name__)
PERCEPTION_VISION_CAPABILITY_ID = "capability:world-v2:perception-vision"
PERCEPTION_CONSENT_ID = "consent:world-v2:perception"
PERCEPTION_PRIVACY_POLICY_ID = "privacy:world-v2:perception"
_USER_AUTHORITY_ID = "authority:world-v2:perception-user"
_OPERATOR_AUTHORITY_ID = "authority:world-v2:perception-operator"
def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
__all__ = [
    "PERCEPTION_CONSENT_ID",
    "PERCEPTION_PRIVACY_POLICY_ID",
    "PERCEPTION_VISION_CAPABILITY_ID",
    ]
