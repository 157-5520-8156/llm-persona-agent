"""Environmental sampling never creates presence, permission or an act."""

from copy import deepcopy
import json

import pytest

from companion_daemon.world_v2.world_environment_attention import environment_attention
from companion_daemon.world_v2.world_consequence_prompt import compile_world_consequence_messages
from test_world_consequence_prompt import _inputs


def context():
    authority, value = _inputs()
    value["capability_manifest"]["location_capabilities"] = [
        {"location_ref": name, "capability_ref": "cap:" + name}
        for name in ("park", "canteen", "closed")
    ]
    value["timing_coordinates"] = {
        "pinned_logical_time": {"utc": "2026-09-27T01:00:00Z"},
        "location_capability_coordinates": [
            {"location_ref": name, "capability_ref": "cap:" + name,
             "maximum_now_duration_minutes": minutes}
            for name, minutes in (("park", 30), ("canteen", 90), ("closed", None), ("unoffered", 100))
        ],
    }
    return authority, value


def test_attention_is_stable_with_permuted_inputs_and_preserves_full_authority():
    authority, value = context()
    before = deepcopy(value)
    messages = compile_world_consequence_messages(user_context=value, authority=authority, execution_materials=())
    packet = json.loads(messages[1]["content"])
    focus = packet["environment_attention"]
    assert value == before
    assert packet["pinned_world_context"] == value["pinned_world_context"]
    assert packet["capability_manifest"] == value["capability_manifest"]
    assert packet["execution_authority"]["execution_bindings"] == []
    assert focus["coordinate"]["location_ref"] in {"park", "canteen"}
    assert focus["scope"] == "candidate_environment_only_not_presence_or_execution"
    assert focus["ambient_coordinates"]["authority"] == "advisory_physical_atmosphere_only_not_presence_or_action"
    assert 0 <= focus["ambient_coordinates"]["atmosphere_shift_bp"] < 10000
    value["timing_coordinates"]["location_capability_coordinates"].reverse()
    value["capability_manifest"]["location_capabilities"].reverse()
    assert environment_attention(value) == focus


@pytest.mark.parametrize("key", ["completed_activity_consequence", "active_attempt_consequence"])
def test_attention_cannot_redirect_an_exact_attempt_result(key):
    _, value = context()
    value["capability_manifest"][key] = {"exact_source": "attempt"}
    assert environment_attention(value) is None


def test_no_attention_with_only_closed_or_unoffered_places_or_disturbance():
    _, value = context()
    value["occasion_mode"] = "disturbance"
    assert environment_attention(value) is None
    value["occasion_mode"] = "ordinary"
    value["timing_coordinates"]["location_capability_coordinates"] = value["timing_coordinates"]["location_capability_coordinates"][2:]
    assert environment_attention(value) is None


def test_ordinary_opportunity_does_not_forbid_story_progression():
    from companion_daemon.world_v2.world_environment_attention import INDEPENDENT_SCENE_GUIDANCE, ORDINARY_SCENE_LANGUAGE
    assert '不是推进剧情' not in ORDINARY_SCENE_LANGUAGE
    assert 'not a request to continue a plot' not in INDEPENDENT_SCENE_GUIDANCE
    assert 'Choose' in INDEPENDENT_SCENE_GUIDANCE


def test_independent_scene_context_surfaces_embodiment_and_continuity_without_adding_slices():
    from companion_daemon.world_v2.world_environment_attention import independent_scene_context

    bundle = {
        'environment_attention': {'available': True},
        'slices': {
            'world_life': {'availability': 'available', 'active_window': {'opens_at': '2026-10-19T18:00:00+08:00'}},
            'current_situation': {'available': True},
            'relevant_facts': {'available': True},
            'recent_experiences': {'items': [{'experience_id': 'exp:1', 'summary_text': '刚淋雨走回宿舍'}]},
            'open_threads': {'items': [{'thread_id': 'thread:1', 'topic': '秋招投递'}]},
        },
        'character_embodiment_context': {
            'appearance_state': {'source_event_ref': 'event:app:1', 'dress_mode': 'ordinary_casual', 'visible_attributes': [{'aspect': 'hair', 'description': '发梢还湿着'}]},
            'visible_physical_state': {'source_event_ref': 'event:phys:1', 'positive_cues': [{'cue_id': 'wet_skin', 'intensity': 'light', 'visible_regions': ['face']}]},
        },
    }
    visible = independent_scene_context(bundle)
    assert set(visible['slices']) == {'world_life'}
    assert 'current_situation' not in visible['slices']
    assert visible['recent_experience_continuity'] == bundle['slices']['recent_experiences']
    assert visible['open_thread_continuity'] == bundle['slices']['open_threads']
    assert visible['character_embodiment_context'] == bundle['character_embodiment_context']
