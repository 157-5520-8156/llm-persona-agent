from __future__ import annotations
import hashlib
import json
from pydantic import Field, model_validator
from .media_conversation_window import is_reask_eligible
from .media_selection import MediaSelection, media_selection_hash
from .media_v2 import PhotoCandidate, media_digest
from .plugins.media_embodiment.performance_language import (
    validate_performance_language_for_candidate,
)
from .proposal_audit_schemas import ModelResultRecordedPayload
from .schema_core import FrozenModel
from .schemas import LedgerProjection
MEDIA_SELECTION_PROPOSAL_POLICY_VERSION = "media-selection-proposal.1"
MEDIA_SELECTION_PROPOSAL_POLICY_DIGEST = hashlib.sha256(
    json.dumps(
        {
            "contract": MEDIA_SELECTION_PROPOSAL_POLICY_VERSION,
            "candidate": "available_p1_source_bound_candidate",
            "selection": "public_life_share_preview_only",
            "model_can": "choose_one_existing_candidate_or_no_op",
            "model_cannot": ("freeze_opportunity", "allocate_budget", "send_media"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
MEDIA_SELECTION_P2_PROPOSAL_POLICY_VERSION = "media-selection-proposal.2"
MEDIA_SELECTION_P2_PROPOSAL_POLICY_DIGEST = hashlib.sha256(
    json.dumps(
        {
            "contract": MEDIA_SELECTION_P2_PROPOSAL_POLICY_VERSION,
            "candidate": "available_source_bound_character_candidate",
            "selection": "ordinary_character_preview_only",
            "model_can": "choose_one_existing_candidate_or_no_op",
            "model_cannot": (
                "freeze_opportunity", "allocate_budget", "send_media",
                "choose_capture_authority", "add_recipient_or_private_basis",
            ),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
MEDIA_SELECTION_P3_PROPOSAL_POLICY_VERSION = "media-selection-proposal.3"
MEDIA_SELECTION_P3_PROPOSAL_POLICY_DIGEST = hashlib.sha256(
    json.dumps(
        {
            "contract": MEDIA_SELECTION_P3_PROPOSAL_POLICY_VERSION,
            "candidate": "available_source_bound_recipient_scoped_character_candidate",
            "selection": "recipient_scoped_private_character_preview",
            "model_can": "choose_existing_candidate_recipient_and_basis_token",
            "model_cannot": (
                "freeze_opportunity", "allocate_budget", "send_media", "choose_lane",
                "choose_capture_authority", "invent_relationship_context",
            ),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
def _selection_policy_digest(selection: MediaSelection) -> str:
    if selection.family == "life_share":
        return MEDIA_SELECTION_PROPOSAL_POLICY_DIGEST
    if (
        selection.delivery_mode == "preview"
        and selection.media_privacy_ceiling == "ordinary"
        and selection.expression_charge_ceiling == "none"
        and selection.recipient_ref is None
        and selection.private_expression_basis_ref is None
    ):
        return MEDIA_SELECTION_P2_PROPOSAL_POLICY_DIGEST
    return MEDIA_SELECTION_P3_PROPOSAL_POLICY_DIGEST
def _is_p3_selection(selection: MediaSelection) -> bool:
    return (
        selection.family == "character_media"
        and selection.delivery_mode == "preview"
        and selection.media_privacy_ceiling == "intimate"
        and selection.expression_charge_ceiling in {"subtle", "charged", "veiled"}
        and selection.recipient_ref is not None
        and selection.private_expression_basis_ref is not None
    )
def media_candidate_authority_hash(candidate: PhotoCandidate) -> str:
    return media_digest(candidate.model_dump(mode="json"))
def media_selection_proposed_change_hash(
    *,
    change_id: str,
    candidate_id: str,
    expected_candidate_revision: int,
    candidate_authority_hash: str,
    evaluated_world_revision: int,
    evaluated_deliberation_revision: int,
    evaluated_ledger_sequence: int,
    selection_hash: str,
    catalog_version: str,
) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "candidate_authority_hash": candidate_authority_hash,
                "candidate_id": candidate_id,
                "catalog_version": catalog_version,
                "change_id": change_id,
                "evaluated_deliberation_revision": evaluated_deliberation_revision,
                "evaluated_ledger_sequence": evaluated_ledger_sequence,
                "evaluated_world_revision": evaluated_world_revision,
                "expected_candidate_revision": expected_candidate_revision,
                "selection_hash": selection_hash,
            }
        ).encode("utf-8")
    ).hexdigest()
class MediaSelectionProposalRecordedPayload(FrozenModel):
    proposal_id: str = Field(min_length=1, max_length=256)
    change_id: str = Field(min_length=1, max_length=256)
    evaluated_world_revision: int = Field(ge=0)
    evaluated_deliberation_revision: int = Field(ge=0)
    evaluated_ledger_sequence: int = Field(ge=0)
    candidate_id: str = Field(min_length=1, max_length=256)
    expected_candidate_revision: int = Field(ge=1)
    candidate_authority_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    selection: MediaSelection
    selection_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog_version: str = Field(min_length=1, max_length=128)
    proposed_change_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    model: str = Field(min_length=1, max_length=256)
    raw_output_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    normalized_output_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    character_interior_model_result: ModelResultRecordedPayload | None = None
    @model_validator(mode="after")
    def proposal_is_closed(self) -> "MediaSelectionProposalRecordedPayload":
        if self.selection.candidate_id != self.candidate_id:
            raise ValueError("media selection proposal selection must bind candidate")
        if self.selection_hash != media_selection_hash(self.selection):
            raise ValueError("media selection proposal selection hash is invalid")
        expected_policy = _selection_policy_digest(self.selection)
        if self.policy_digest != expected_policy:
            raise ValueError("media selection proposal policy is not installed")
        if (
            self.policy_digest == MEDIA_SELECTION_P3_PROPOSAL_POLICY_DIGEST
            and not _is_p3_selection(self.selection)
        ):
            raise ValueError("media selection proposal P3 selection shape is invalid")
        if self.proposed_change_hash != media_selection_proposed_change_hash(
            change_id=self.change_id,
            candidate_id=self.candidate_id,
            expected_candidate_revision=self.expected_candidate_revision,
            candidate_authority_hash=self.candidate_authority_hash,
            evaluated_world_revision=self.evaluated_world_revision,
            evaluated_deliberation_revision=self.evaluated_deliberation_revision,
            evaluated_ledger_sequence=self.evaluated_ledger_sequence,
            selection_hash=self.selection_hash,
            catalog_version=self.catalog_version,
        ):
            raise ValueError("media selection proposal change hash is invalid")
        return self
class MediaSelectionProposalError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = f"media_selection_proposal.{code}"
        super().__init__(self.code)
class MediaSelectionProposalCompiler:
    def __init__(self, *, catalog_version: str) -> None:
        if not catalog_version:
            raise ValueError("media selection proposal requires a catalog version")
        self._catalog_version = catalog_version
    def compile(
        self,
        *,
        projection: LedgerProjection,
        selection: MediaSelection,
        model: str,
        raw_output_hash: str,
        normalized_output_hash: str,
        character_interior_model_result: ModelResultRecordedPayload | None = None,
    ) -> MediaSelectionProposalRecordedPayload:
        candidate = next(
            (item for item in projection.photo_candidates if item.candidate_id == selection.candidate_id),
            None,
        )
        if (
            candidate is None
            or projection.logical_time is None
            or (
                candidate.status != "available"
                and not is_reask_eligible(
                    projection,
                    candidate=candidate,
                    logical_time=projection.logical_time,
                )
            )
            or candidate.opened_at is None
            or candidate.expires_at is None
            or candidate.expires_at <= projection.logical_time
            or candidate.opened_event_ref is None
            or candidate.opened_event_payload_hash is None
            or not candidate.source_events
        ):
            raise MediaSelectionProposalError("candidate_not_current")
        p1 = (
            selection.family,
            selection.delivery_mode,
            selection.media_privacy_ceiling,
            selection.expression_charge_ceiling,
        ) == ("life_share", "preview", "ordinary", "none")
        p2 = (
            (selection.family, selection.delivery_mode, selection.media_privacy_ceiling,
             selection.expression_charge_ceiling) == ("character_media", "preview", "ordinary", "none")
            and selection.recipient_ref is None
            and selection.private_expression_basis_ref is None
            and candidate.character_media_contract is not None
        )
        p3 = (
            _is_p3_selection(selection)
            and candidate.character_media_contract is not None
            and candidate.privacy_ceiling in {"personal", "private"}
        )
        if not p1 and not p2 and not p3:
            raise MediaSelectionProposalError("unsupported_selection_surface")
        if candidate.family != selection.family:
            raise MediaSelectionProposalError("selection_family_does_not_match_candidate")
        if selection.performance_language is not None:
            try:
                validate_performance_language_for_candidate(
                    selection.performance_language.model_dump(mode="json", exclude_none=True),
                    candidate=candidate,
                    is_private_recipient=p3,
                )
            except ValueError as exc:
                raise MediaSelectionProposalError("invalid_performance_language") from exc
        candidate_hash = media_candidate_authority_hash(candidate)
        selection_hash = media_selection_hash(selection)
        identity = media_digest(
            {
                "candidate_authority_hash": candidate_hash,
                "catalog_version": self._catalog_version,
                "cursor": {
                    "world_revision": projection.world_revision,
                    "deliberation_revision": projection.deliberation_revision,
                    "ledger_sequence": projection.ledger_sequence,
                },
                "selection_hash": selection_hash,
                "world_id": projection.world_id,
            }
        )
        change_id = "change:media-selection:" + identity
        return MediaSelectionProposalRecordedPayload(
            proposal_id="proposal:media-selection:" + identity,
            change_id=change_id,
            evaluated_world_revision=projection.world_revision,
            evaluated_deliberation_revision=projection.deliberation_revision,
            evaluated_ledger_sequence=projection.ledger_sequence,
            candidate_id=candidate.candidate_id,
            expected_candidate_revision=candidate.entity_revision,
            candidate_authority_hash=candidate_hash,
            selection=selection,
            selection_hash=selection_hash,
            catalog_version=self._catalog_version,
            proposed_change_hash=media_selection_proposed_change_hash(
                change_id=change_id,
                candidate_id=candidate.candidate_id,
                expected_candidate_revision=candidate.entity_revision,
                candidate_authority_hash=candidate_hash,
                evaluated_world_revision=projection.world_revision,
                evaluated_deliberation_revision=projection.deliberation_revision,
                evaluated_ledger_sequence=projection.ledger_sequence,
                selection_hash=selection_hash,
                catalog_version=self._catalog_version,
            ),
            policy_digest=(
                MEDIA_SELECTION_PROPOSAL_POLICY_DIGEST
                if p1 else MEDIA_SELECTION_P2_PROPOSAL_POLICY_DIGEST if p2
                else MEDIA_SELECTION_P3_PROPOSAL_POLICY_DIGEST
            ),
            model=model,
            raw_output_hash=raw_output_hash,
            normalized_output_hash=normalized_output_hash,
            character_interior_model_result=character_interior_model_result,
        )
__all__ = [
    "MEDIA_SELECTION_PROPOSAL_POLICY_DIGEST", "MEDIA_SELECTION_P2_PROPOSAL_POLICY_DIGEST",
    "MEDIA_SELECTION_P3_PROPOSAL_POLICY_DIGEST", "MEDIA_SELECTION_PROPOSAL_POLICY_VERSION",
    "MEDIA_SELECTION_P3_PROPOSAL_POLICY_VERSION",
    "MediaSelectionProposalRecordedPayload",
    "MediaSelectionProposalCompiler",
    "MediaSelectionProposalError",
    "media_candidate_authority_hash",
    "media_selection_proposed_change_hash",
]
