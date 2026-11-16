"""Add verified, actually presented recall to the original visible source table.

Callers must supply independently verified live or persisted Recall audits.
This module has no ledger, archive reader, model, or behavioral policy.
"""
from __future__ import annotations

import hashlib
import json

from .context_capsule import ResolvedSourceBinding, source_bindings_hash
from .recall_audit import RecallAuditTrace
from .recall_model_reading import interior_recall_item, supports_fact_reading, supports_life_reading
from .model_facing_context import compact_model_facing_context
from .schema_core import canonicalize_json_value
from .selected_source_composer import _indexed_materials
from .visible_source_composer import VisibleSourceTable

RECALLED_SOURCE_TABLE_CONTRACT = "visible-source-row-table.5"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _presented_user(author_request_json, audits):
    author = json.loads(author_request_json)
    user = json.loads(author["messages"][1]["content"])
    # New traces compare the authenticated expanded identifiers, just as the
    # visible-author verifier does. Retain historical receipt compilation.
    if any(supports_life_reading(audit.index_version) for audit in audits):
        from .reference_wire import expand_reference_view
        user = expand_reference_view(
            user, (author.get("identity_extras") or {}).get("reference_bindings"),
        )
        from .present_prompt import expand_present_world_context
        user = expand_present_world_context(user)
    snapshot = user.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        materials = snapshot.get("materials")
        if isinstance(materials, dict) and materials.get("contract") == "shared-string-view.1":
            from .shared_string_view import unpack_shared_strings

            snapshot["materials"] = unpack_shared_strings(materials)
    return user


def supplement_recalled_prehistory(
    *, table: VisibleSourceTable, audits: tuple[RecallAuditTrace, ...], author_request_json: str,
) -> tuple[VisibleSourceTable, tuple[RecallAuditTrace, ...]]:
    """Preserve original row indexes; add only the winning author's exact readings."""
    if len(audits) > 2 or len({audit.mode for audit in audits}) != len(audits):
        raise ValueError("visible recall support accepts at most one prefetch and one pull")
    base = table.as_dict()
    pin = base["pin"]
    actor = base["subjects"]["companion_actor_ref"]
    user = _presented_user(author_request_json, audits)
    materials = user.get("inner_life_snapshot", {}).get("materials", {})
    entries, used = [], []
    seen = set()
    for raw in audits:
        audit = RecallAuditTrace.model_validate_json(raw.model_dump_json())
        documents = [hit.document for hit in audit.hits if hit.document.prehistory is not None]
        if not documents:
            continue
        cursor = audit.evaluated_cursor or audit.index_cursor
        if (audit.trigger_ref != pin["trigger_ref"]
            or audit.query.actor_ref != actor
            or audit.reuse_contract != "same_context"
            or (cursor.world_revision, cursor.deliberation_revision, cursor.ledger_sequence)
            != (pin["world_revision"], pin["deliberation_revision"], pin["ledger_sequence"])):
            raise ValueError("recalled history does not bind the original review cursor and actor")
        key = "selected_recall" if audit.mode == "character_pull" else "automatic_prefetch"
        material = materials.get(key, {})
        # Core installs automatic prefetch content directly; selected recall
        # retains its result wrapper. Neither path may infer unshown sources.
        shown = (material.get("content", {}) if audit.mode == "character_pull" else material).get("items", [])
        included = False
        for document in documents:
            if (document.actor_ref != actor or document.privacy_class == "withhold"
                or document.status != "active"):
                raise ValueError("recalled history actor, accessibility or privacy is invalid")
            reading = interior_recall_item(document, index_version=audit.index_version)
            # Apply the same UTC canonicalization and proof-only compaction
            # used between Core materials and the actual provider message.
            view = json.loads(compact_model_facing_context(_json(canonicalize_json_value({
                "slices": {}, "inner_life_snapshot": {"materials": {"reading": reading}},
            }))))["inner_life_snapshot"]["materials"]["reading"]
            if view not in shown:
                # A late/unpresented result must not expand author authority.
                continue
            included = True
            identity = _hash(document.model_dump(mode="json"))
            if identity in seen:
                continue
            seen.add(identity)
            bindings = tuple(ResolvedSourceBinding.model_validate(binding.model_dump())
                             for binding in document.source_bindings)
            entries.append({
                "kind": "pinned_context_item", "lane": "recalled_prehistory",
                "authority": "retained_character_prehistory_exact_excerpt_only",
                "actor_ref": actor, "privacy_class": document.privacy_class,
                "availability": "available",
                "source_refs": sorted({document.source_item_ref, *document.source_refs}),
                "does_not_authorize": [
                    "runtime_occurrence_or_current_activity", "unretrieved_or_forgotten_archive_detail",
                    "historical_person_as_current_counterpart_or_live_npc",
                    "new_shared_history_with_the_current_user",
                ],
                "item": {
                    "item_ref": document.source_item_ref, "privacy_class": document.privacy_class,
                    "source_hash": source_bindings_hash(bindings), "value_hash": identity,
                    "source_bindings": [binding.model_dump(mode="json") for binding in bindings],
                    "value": document.model_dump(mode="json", exclude={"retrieval_text"}),
                },
            })
            # Search-only semantic expansion is not review evidence. Its
            # omission must have its own exact value hash.
            entries[-1]["item"]["value_hash"] = _hash(entries[-1]["item"]["value"])
        if included and audit not in used:
            used.append(audit)
    if not entries:
        return table, ()
    rows, added = _indexed_materials(entries, base["subjects"])
    offset, material_offset = len(base["source_references"]), len(base["source_materials"])
    for row in rows:
        row["source_ref_index"] += offset
        row["material_index"] += material_offset
    base["source_references"].extend(rows)
    base["source_materials"].extend(added)
    base["contract"] = RECALLED_SOURCE_TABLE_CONTRACT
    base["coverage_scope"] += "_with_presented_recalled_prehistory"
    base["recall_trace_hashes"] = [_hash(audit.model_dump(mode="json")) for audit in used]
    base["table_hash"] = _hash(base["source_references"])
    base["materials_hash"] = _hash(base["source_materials"])
    return VisibleSourceTable(payload_json=_json(base)), tuple(used)


def _presented_recalled_facts(*, table, audits, materials, include_extended_subjects: bool = True):
    """Select exact, source-bound Fact values; old excerpts remain advisory."""
    if len(audits) > 2 or len({audit.mode for audit in audits}) != len(audits):
        raise ValueError("visible recall support accepts at most one prefetch and one pull")
    base = table.as_dict()
    pin, subjects = base["pin"], base["subjects"]
    selected, used, seen = [], [], set()
    for raw in audits:
        audit = RecallAuditTrace.model_validate_json(raw.model_dump_json())
        if not supports_fact_reading(audit.index_version):
            continue
        cursor = audit.evaluated_cursor or audit.index_cursor
        if (audit.trigger_ref != pin["trigger_ref"]
            or audit.query.actor_ref != subjects["companion_actor_ref"]
            or audit.reuse_contract != "same_context"
            or (cursor.world_revision, cursor.deliberation_revision, cursor.ledger_sequence)
            != (pin["world_revision"], pin["deliberation_revision"], pin["ledger_sequence"])):
            raise ValueError("recalled Fact does not bind the original review cursor and actor")
        material = materials.get(
            "selected_recall" if audit.mode == "character_pull" else "automatic_prefetch", {}
        )
        shown = (material.get("content", {}) if audit.mode == "character_pull" else material).get("items", [])
        included = False
        for hit in audit.hits:
            document, fact = hit.document, hit.document.accepted_fact
            if fact is None:
                continue
            if (document.actor_ref != subjects["companion_actor_ref"]
                or document.privacy_class == "withhold"
                or document.status not in {"active", "superseded"}):
                raise ValueError("recalled Fact owner, privacy or status is invalid")
            if include_extended_subjects:
                # Supply counterpart, companion, and live NPC Facts under their exact
                # subject_ref while keeping facts about other users isolated.
                allowed_subjects = {
                    ref
                    for ref in (subjects.get("counterpart_actor_ref"), subjects.get("companion_actor_ref"))
                    if isinstance(ref, str) and ref
                }
                if (
                    fact.subject_ref not in allowed_subjects
                    and not fact.subject_ref.startswith("npc:")
                ):
                    continue
            elif fact.subject_ref != subjects.get("counterpart_actor_ref"):
                continue
            reading = interior_recall_item(document, index_version=audit.index_version)
            view = json.loads(compact_model_facing_context(_json(canonicalize_json_value({
                "slices": {}, "inner_life_snapshot": {"materials": {"reading": reading}},
            }))))["inner_life_snapshot"]["materials"]["reading"]
            if view not in shown:
                continue
            included = True
            identity = _hash(document.model_dump(mode="json"))
            if identity in seen:
                continue
            seen.add(identity)
            bindings = tuple(ResolvedSourceBinding.model_validate(binding.model_dump())
                             for binding in document.source_bindings)
            value = fact.model_dump(mode="json")
            entry = {
                "kind": "pinned_context_item", "lane": "relevant_facts",
                "authority": "accepted_fact_with_observation_source",
                "actor_ref": fact.subject_ref, "privacy_class": fact.privacy_class,
                "availability": "available",
                # Observation is proof of the accepted value, not a second
                # selectable source authorizing all clauses in its text.
                "source_refs": sorted({fact.fact_id, fact.accepted_fact_event_ref}),
                "item": {
                    "item_ref": fact.fact_id, "privacy_class": fact.privacy_class,
                    "source_hash": source_bindings_hash(bindings), "value_hash": _hash(value),
                    "source_bindings": [binding.model_dump(mode="json") for binding in bindings],
                    "value": value,
                },
            }
            from .visible_fact_value_display import CONTRACT, MARKER
            if MARKER in base:
                if base[MARKER] != CONTRACT:
                    raise ValueError("unknown accepted Fact display contract")
                entry[MARKER] = CONTRACT
            selected.append((document, entry))
        if included:
            used.append(audit)
    # Existing and appended views may share an event, never different bytes.
    known = {}
    entries = [wrapped["material"] for wrapped in base["source_materials"]]
    for entry in [*entries, *(entry for _, entry in selected)]:
        for binding in entry.get("item", {}).get("source_bindings", ()):
            key = (binding["source_kind"], binding["ref"])
            identity = (binding["source_world_revision"], binding["immutable_hash"])
            if known.setdefault(key, identity) != identity:
                raise ValueError("recalled Fact conflicts with an original source binding")
    return selected, tuple(used)


def _presented_recalled_dialogue(*, table, audits, materials):
    """Bridge ObservationRecorded counterpart lines from recalled dialogue episodes."""
    if len(audits) > 2 or len({audit.mode for audit in audits}) != len(audits):
        raise ValueError("visible recall support accepts at most one prefetch and one pull")
    base = table.as_dict()
    pin, subjects = base["pin"], base["subjects"]
    counterpart_ref = subjects.get("counterpart_actor_ref")
    if not isinstance(counterpart_ref, str) or not counterpart_ref:
        return [], ()
    selected, used, seen = [], [], set()
    for raw in audits:
        audit = RecallAuditTrace.model_validate_json(raw.model_dump_json())
        if not supports_fact_reading(audit.index_version):
            continue
        cursor = audit.evaluated_cursor or audit.index_cursor
        if (
            audit.trigger_ref != pin["trigger_ref"]
            or audit.query.actor_ref != subjects["companion_actor_ref"]
            or audit.reuse_contract != "same_context"
            or (cursor.world_revision, cursor.deliberation_revision, cursor.ledger_sequence)
            != (pin["world_revision"], pin["deliberation_revision"], pin["ledger_sequence"])
        ):
            raise ValueError("recalled dialogue does not bind the original review cursor and actor")
        material = materials.get(
            "selected_recall" if audit.mode == "character_pull" else "automatic_prefetch", {}
        )
        shown = (material.get("content", {}) if audit.mode == "character_pull" else material).get("items", [])
        included = False
        for hit in audit.hits:
            document = hit.document
            if (
                not document.source_item_ref.startswith("dialogue-episode:")
                or document.authority != "dialogue_record"
                or counterpart_ref not in document.subject_refs
            ):
                continue
            if (
                document.actor_ref != subjects["companion_actor_ref"]
                or document.privacy_class == "withhold"
                or document.status != "active"
            ):
                raise ValueError("recalled dialogue owner, privacy or status is invalid")
            obs_bindings = tuple(
                ResolvedSourceBinding.model_validate(b.model_dump())
                for b in document.source_bindings
                if b.source_kind == "committed_event" and b.authority_type == "ObservationRecorded"
            )
            counterpart_lines = [
                ln.strip().removeprefix("他：").strip()
                for ln in document.text.splitlines()
                if ln.strip().startswith("他：") and ln.strip().removeprefix("他：").strip()
            ]
            if not obs_bindings or not counterpart_lines:
                continue
            reading = interior_recall_item(document, index_version=audit.index_version)
            view = json.loads(
                compact_model_facing_context(
                    _json(
                        canonicalize_json_value(
                            {
                                "slices": {},
                                "inner_life_snapshot": {"materials": {"reading": reading}},
                            }
                        )
                    )
                )
            )["inner_life_snapshot"]["materials"]["reading"]
            if view not in shown:
                continue
            included = True
            identity = _hash(document.model_dump(mode="json"))
            if identity in seen:
                continue
            seen.add(identity)
            value = {
                "dialogue_id": document.source_item_ref,
                "epistemic_scope": "counterpart_report_only",
                "occurred_at": document.occurred_from.isoformat(),
                "privacy_class": document.privacy_class,
                "speaker": "counterpart",
                "speaker_ref": counterpart_ref,
                "text": "\n".join(counterpart_lines)[:1024],
            }
            entry = {
                "kind": "pinned_context_item",
                "lane": "recent_dialogue",
                "authority": "counterpart_report_only",
                "actor_ref": counterpart_ref,
                "privacy_class": document.privacy_class,
                "availability": "available",
                "source_refs": sorted({document.source_item_ref, *(b.ref for b in obs_bindings)}),
                "item": {
                    "item_ref": document.source_item_ref,
                    "privacy_class": document.privacy_class,
                    "source_hash": source_bindings_hash(obs_bindings),
                    "value_hash": _hash(value),
                    "source_bindings": [b.model_dump(mode="json") for b in obs_bindings],
                    "value": value,
                },
            }
            selected.append((document, entry))
        if included:
            used.append(audit)
    known = {}
    entries = [wrapped["material"] for wrapped in base["source_materials"]]
    for entry in [*entries, *(entry for _, entry in selected)]:
        for binding in entry.get("item", {}).get("source_bindings", ()):
            key = (binding["source_kind"], binding["ref"])
            identity = (binding["source_world_revision"], binding["immutable_hash"])
            if known.setdefault(key, identity) != identity:
                raise ValueError("recalled dialogue conflicts with an original source binding")
    return selected, tuple(used)


def bind_presented_recalled_facts(request):
    """Give the author the same typed sources its eventual reviewer can read."""
    if not request.visible_source_recall_traces or request.visible_source_requirement_json is None:
        return request
    from .recall_runtime import verify_trusted_recall_trace
    from .visible_source_runtime import requirement_table

    audits = tuple(verify_trusted_recall_trace(trace) for trace in request.visible_source_recall_traces)
    if not any(supports_fact_reading(audit.index_version)
               and any(hit.document.accepted_fact is not None or (
                   supports_life_reading(audit.index_version) and hit.document.settled_life_json is not None
               ) or (
                   hit.document.source_item_ref.startswith("dialogue-episode:")
                   and hit.document.authority == "dialogue_record"
               ) for hit in audit.hits)
               for audit in audits):
        return request
    table = requirement_table(request.visible_source_requirement_json)
    base = table.as_dict()
    for field, expected in (
        ("capsule_id", request.capsule_id), ("trigger_ref", request.trigger_ref),
        ("world_revision", request.evaluated_world_revision),
        ("deliberation_revision", request.evaluated_deliberation_revision),
        ("ledger_sequence", request.evaluated_ledger_sequence),
    ):
        if base["pin"][field] != expected:
            raise ValueError("recalled Fact differs from original input pin")
    content = json.loads(request.model_content_json)
    if content.get("actor_ref") != base["subjects"]["companion_actor_ref"]:
        raise ValueError("recalled Fact differs from presented actor")
    view = json.loads(compact_model_facing_context(_json(canonicalize_json_value(content))))
    materials_view = view.get("inner_life_snapshot", {}).get("materials", {})
    selected, _ = _presented_recalled_facts(
        table=table,
        audits=audits,
        materials=materials_view,
    )
    dialogue_selected, _ = _presented_recalled_dialogue(
        table=table,
        audits=audits,
        materials=materials_view,
    )
    from .recalled_life_source import presented_recalled_life
    life, _ = presented_recalled_life(
        table=table, audits=audits,
        materials=materials_view,
    )
    if not selected and not life and not dialogue_selected:
        return request
    if selected:
        lane = content.setdefault("slices", {}).setdefault("relevant_facts", {})
        items = list(lane.get("items", []))
        for document, entry in selected:
            # A historical image cites its unique accepted event, not the search
            # index's composite id. Both this event and the current Fact id are
            # actual reviewer rows; distinct versions cannot overwrite each other.
            fact = document.accepted_fact
            source_ref = fact.accepted_fact_event_ref if fact.status == "historical" else fact.fact_id
            item = {**entry["item"], "item_ref": source_ref,
                    "recall_injected": True}
            existing = [shown for shown in items if shown.get("item_ref") == item["item_ref"]]
            if existing:
                # The original capsule may carry a slim display beside the full
                # proof. Its immutable bindings were checked above; do not replace
                # an already selected source merely to change that representation.
                continue
            items.append(item)
        lane.update(availability="available", items=items)
    if dialogue_selected:
        dlg_lane = content.setdefault("slices", {}).setdefault("recent_dialogue", {})
        dlg_items = list(dlg_lane.get("items", []))
        for document, entry in dialogue_selected:
            if any(shown.get("item_ref") == document.source_item_ref for shown in dlg_items if isinstance(shown, dict)):
                continue
            dlg_items.append({**entry["item"], "item_ref": document.source_item_ref, "recall_injected": True})
        dlg_lane.update(availability="available", items=dlg_items)
    if life:
        life_lane = content.setdefault("slices", {}).setdefault("world_life", {})
        life_items = list(life_lane.get("items", []))
        for entry in life:
            if any(item.get("item_ref") == entry["item"]["item_ref"] for item in life_items):
                continue
            life_items.append({**entry["item"], "recall_injected": True})
        life_lane.update(availability="available", items=life_items)
    return request.model_copy(update={"model_content_json": _json(canonicalize_json_value(content))})


def supplement_recalled_sources(
    *,
    table: VisibleSourceTable,
    audits: tuple[RecallAuditTrace, ...],
    author_request_json: str,
    include_dialogue: bool = True,
    include_extended_fact_subjects: bool = True,
) -> tuple[VisibleSourceTable, tuple[RecallAuditTrace, ...]]:
    """Extend new Fact-capable traces; historical receipts keep their old table."""
    original = table
    table, historical = supplement_recalled_prehistory(
        table=table, audits=audits, author_request_json=author_request_json,
    )
    user = _presented_user(author_request_json, audits)
    # Compare the canonical reading through the saved presentation contract.
    # The native prefetch view elides constants such as occurred_to=None;
    # their exact inverse is not a missing/unshown source.
    from .present_prompt import expand_present_world_context
    user = expand_present_world_context(user)
    materials_view = user.get("inner_life_snapshot", {}).get("materials", {})
    selected, facts = _presented_recalled_facts(
        table=original,
        audits=audits,
        materials=materials_view,
        include_extended_subjects=include_extended_fact_subjects,
    )
    if include_dialogue:
        dialogue_selected, dialogue_audits = _presented_recalled_dialogue(
            table=original, audits=audits,
            materials=materials_view,
        )
    else:
        dialogue_selected, dialogue_audits = [], ()
    from .recalled_life_source import presented_recalled_life
    life, life_audits = presented_recalled_life(
        table=original, audits=audits,
        materials=materials_view,
    )
    if not selected and not life and not dialogue_selected:
        return table, historical
    base = table.as_dict()
    rows, materials = _indexed_materials(
        [entry for _, entry in selected] + life + [entry for _, entry in dialogue_selected],
        base["subjects"],
    )
    row_offset, material_offset = len(base["source_references"]), len(base["source_materials"])
    for row in rows:
        row["source_ref_index"] += row_offset
        row["material_index"] += material_offset
    base["source_references"].extend(rows)
    base["source_materials"].extend(materials)
    used = tuple(
        audit
        for audit in audits
        if audit in historical or audit in facts or audit in life_audits or audit in dialogue_audits
    )
    base["contract"] = RECALLED_SOURCE_TABLE_CONTRACT
    if selected or life:
        base["coverage_scope"] += "_with_presented_recalled_facts"
        if life:
            base["coverage_scope"] += "_and_settled_life"
        if dialogue_selected:
            base["coverage_scope"] += "_and_recalled_dialogue"
    elif dialogue_selected:
        base["coverage_scope"] += "_with_presented_recalled_dialogue"
    base["recall_trace_hashes"] = [_hash(audit.model_dump(mode="json")) for audit in used]
    base["table_hash"], base["materials_hash"] = _hash(base["source_references"]), _hash(base["source_materials"])
    return VisibleSourceTable(payload_json=_json(base)), used


def _author_injected_phase11_recall(
    *,
    user: dict[str, object],
    counterpart_actor_ref: object,
) -> tuple[bool, bool]:
    """Check whether the pinned author request carries Phase 11 injected recall slices."""
    slices = user.get("slices")
    if not isinstance(slices, dict):
        return False, False
    recent_dialogue = slices.get("recent_dialogue")
    dlg_items = recent_dialogue.get("items", []) if isinstance(recent_dialogue, dict) else []
    has_injected_dialogue = any(
        isinstance(item, dict)
        and item.get("recall_injected") is True
        and str(item.get("source_ref") or item.get("item_ref") or "").startswith("dialogue-episode:")
        for item in dlg_items
    )
    relevant_facts = slices.get("relevant_facts")
    fact_items = relevant_facts.get("items", []) if isinstance(relevant_facts, dict) else []
    has_injected_extended_facts = any(
        isinstance(item, dict)
        and item.get("recall_injected") is True
        and isinstance(item.get("value"), dict)
        and isinstance(item["value"].get("subject_ref"), str)
        and item["value"].get("subject_ref") != counterpart_actor_ref
        for item in fact_items
    )
    return has_injected_dialogue, has_injected_extended_facts


def supplement_recalled_sources_for_verified_table(
    *,
    table: VisibleSourceTable,
    audits: tuple[RecallAuditTrace, ...],
    author_request_json: str,
    expected_table_hash: str,
    expected_used: tuple[RecallAuditTrace, ...] | None = None,
) -> tuple[VisibleSourceTable, tuple[RecallAuditTrace, ...]]:
    """Verify recalled sources against current rules, allowing pre-Phase-11 replay fallback.

    Current turns always compute with Phase 11 dialogue and extended-subject
    fact bridges enabled. Legacy combinations are consulted only during replay
    when the verified ``author_request_json`` contains no Phase 11 injected
    slice markers for the omitted bridge and the recomputed table matches
    ``expected_table_hash`` (and ``expected_used`` when provided) exactly.
    """
    current_table, current_used = supplement_recalled_sources(
        table=table, audits=audits, author_request_json=author_request_json,
    )
    if _hash(current_table.as_dict()) == expected_table_hash and (
        expected_used is None or current_used == expected_used
    ):
        return current_table, current_used

    from .present_prompt import expand_present_world_context

    expanded_user = expand_present_world_context(_presented_user(author_request_json, audits))
    counterpart_actor_ref = table.as_dict()["subjects"].get("counterpart_actor_ref")
    has_injected_dialogue, has_injected_extended_facts = _author_injected_phase11_recall(
        user=expanded_user, counterpart_actor_ref=counterpart_actor_ref,
    )
    legacy_options: list[tuple[bool, bool]] = []
    if not has_injected_dialogue:
        legacy_options.append((False, True))
    if not has_injected_extended_facts:
        legacy_options.append((True, False))
    if not has_injected_dialogue and not has_injected_extended_facts:
        legacy_options.append((False, False))
    for include_dialogue, include_extended in legacy_options:
        candidate_table, candidate_used = supplement_recalled_sources(
            table=table,
            audits=audits,
            author_request_json=author_request_json,
            include_dialogue=include_dialogue,
            include_extended_fact_subjects=include_extended,
        )
        if _hash(candidate_table.as_dict()) == expected_table_hash and (
            expected_used is None or candidate_used == expected_used
        ):
            return candidate_table, candidate_used
    return current_table, current_used
