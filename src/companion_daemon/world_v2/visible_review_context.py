from __future__ import annotations
import hashlib
import json
from .context_capsule import ContextCapsule
from .deliberation import ModelInput
from .recent_dialogue import trigger_dialogue_text
from .selected_source_context import compile_selected_fact_dialogue_context
VISIBLE_SELECTED_SOURCE_PROOF_CONTRACT = "visible-review-selected-source-proof.1"
def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
def _counterpart_actor(request: ModelInput, entries: list[dict]) -> str | None:
    trigger = request.trigger_message
    if trigger is None:
        return None
    if trigger.event_ref != request.trigger_ref:
        raise ValueError("visible selected proof trigger does not bind the original request")
    for entry in entries:
        if entry["lane"] != "recent_dialogue":
            continue
        value = entry["item"]["value"]
        matching = [
            claim for claim in value["source_claims"]
            if claim["authority_event_ref"] == trigger.event_ref
        ]
        if not matching:
            continue
        claim = matching[0]
        expected_text = trigger_dialogue_text(trigger)
        if (
            value["dialogue_id"] != f"dialogue:observation:{trigger.observation_ref}"
            or value.get("speaker_ref") != trigger.actor
            or value["speaker"] != "counterpart"
            or value["delivery_state"] != "observed"
            or value["text"] != expected_text
            or claim["authority_world_revision"] != trigger.source_world_revision
            or "sha256:" + claim["authority_payload_hash"] != trigger.event_payload_hash
        ):
            raise ValueError("visible selected proof trigger differs from its selected source")
        return trigger.actor
    return None
def compile_visible_selected_source_context(
    *, request: ModelInput, capsule: ContextCapsule,
) -> dict[str, object]:
    original, selected = compile_selected_fact_dialogue_context(capsule)
    if not isinstance(request, ModelInput):
        raise ValueError("visible selected proof requires a typed original ModelInput")
    request = ModelInput.model_validate_json(request.model_dump_json())
    if (
        request.capsule_id != original.capsule_id
        or request.trigger_ref != original.trigger_ref
        or request.evaluated_world_revision != original.world_revision
        or request.evaluated_deliberation_revision != original.deliberation_revision
        or request.evaluated_ledger_sequence != original.ledger_sequence
        or request.model_content_json != original.model_content_json
    ):
        raise ValueError("visible selected proof ModelInput does not bind the original Capsule")
    entries = selected["entries"]
    subjects = {"companion_actor_ref": original.actor_ref}
    counterpart = _counterpart_actor(request, entries)
    binding = request.visible_review_participants
    if binding is not None:
        if (binding.world_id, binding.actor_ref) != (original.world_id, original.actor_ref):
            raise ValueError("visible review participants belong to another pinned world or actor")
        if counterpart is not None and counterpart != binding.counterpart_actor_ref:
            raise ValueError("visible review counterpart differs from the exact trigger actor")
        counterpart = binding.counterpart_actor_ref
    if counterpart is not None:
        subjects["counterpart_actor_ref"] = counterpart
    return {
        "contract": "source-closure-evidence.3",
        "subjects": subjects,
        "required_source_refs": [],
        "entries": entries,
        "logical_time": selected["logical_time"],
        "visible_review_projection": {
            **selected["selected_source_projection"],
            "contract": VISIBLE_SELECTED_SOURCE_PROOF_CONTRACT,
            "model_input_hash": _hash(request.model_dump(mode="json")),
        },
    }
