"""The generated schema must describe existing cross-choice consistency rules."""

from copy import deepcopy
import json

from jsonschema import Draft202012Validator
import pytest

from companion_daemon.world_v2.memory_consolidation_contract import (
    HOST_SOURCE_BINDING, UNDERSTANDING_CONTRACT, tool_contract, validate_payload,
)
from test_character_interior_structured_role import _result


@pytest.mark.parametrize("disposition,has_understanding,valid", [
    ("retain", True, True), ("forget", False, True), ("forget", True, False),
])
def test_advertised_memory_schema_preserves_both_legal_choices_and_rejects_contradiction(disposition, has_understanding, valid):
    cap = {"source_binding": HOST_SOURCE_BINDING, "understanding_contract": UNDERSTANDING_CONTRACT,
           "offered_tokens": ["m0", "m1"], "understanding_source_tokens": ["m0", "m1"], "understanding_tokens": []}
    payload = {"choices": [{"candidate_token": "m0", "disposition": disposition, "next_review_hours": 24},
                           {"candidate_token": "m1", "disposition": "retain", "next_review_hours": 24}],
               "understandings": [{"operation": "retain", "predecessor_tokens": [], "facet": "偏好",
                                   "summary": "她觉得这个时刻值得留住。", "confidence_bp": 6000,
                                   "evidence_quotes": [{"source_token": "m0", "quote": "旧书店"}]}] if has_understanding else []}
    contract = tool_contract(capability_payload=cap, source_refs=("event:source",), recall_allowed=False)
    raw = json.loads(_result(status="decision", decision={"payload": deepcopy(payload)}))
    validator = Draft202012Validator(contract.provider_tools[0]["function"]["parameters"])
    assert validator.is_valid(raw) is valid
    if valid:
        validate_payload(payload, {"m0", "m1"}, source_tokens={"m0", "m1"}, predecessor_tokens=set())
    else:
        with pytest.raises(ValueError, match="forgotten in this batch"):
            validate_payload(payload, {"m0", "m1"}, source_tokens={"m0", "m1"}, predecessor_tokens=set())


def test_compact_consolidation_payload_keeps_all_seven_understanding_facets() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        _memory_consolidation_provider_payload,
    )
    from companion_daemon.world_v2.memory_consolidation_runtime import (
        UNDERSTANDING_INSTRUCTION,
    )

    cap = {
        "source_binding": HOST_SOURCE_BINDING,
        "understanding_contract": UNDERSTANDING_CONTRACT,
        "understanding_instruction": UNDERSTANDING_INSTRUCTION,
        "memories": [
            {
                "token": "m0",
                "candidate": {"candidate_id": "cand:0"},
                "reading": {"source_excerpts": [{"text": "他最近每天熬夜写毕业设计。"}]},
            }
        ],
        "related_memories": [],
        "standing_understandings": [],
        "offered_tokens": ["m0"],
        "understanding_tokens": [],
        "understanding_source_tokens": ["m0"],
    }
    compact = _memory_consolidation_provider_payload(cap, compact=True)
    instruction = str(compact["understanding_instruction"])
    for facet in (
        "private_self",
        "counterpart_portrait",
        "prospective_concern",
        "open_curiosity",
        "relational_habit",
        "shared_callback",
        "personal_taste",
    ):
        assert facet in instruction
    assert "disposition=retain" in instruction
    assert "quote_ref" in instruction
