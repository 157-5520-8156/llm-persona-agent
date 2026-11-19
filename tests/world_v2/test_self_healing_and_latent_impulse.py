from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.character_interior.contracts import _InteriorCapabilityManifest
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    LATENT_IMPULSE_SPOTLIGHT,
    draw_weighted_latent_impulse,
)
from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.snapshot_compiler import (
    _curate_labile_interpretations,
    _relationship_entry,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.homeostatic_tension import project_homeostatic_tension
from companion_daemon.world_v2.memory_consolidation_runtime import UNDERSTANDING_INSTRUCTION


def test_sol3_snapshot_compiler_filters_corrupted_signals_dedups_and_decays() -> None:
    rel_item = {
        "source_ref": "relationship:primary:test",
        "value": {
            "subject_ref": "user:geoff",
            "stage": "friend",
            "recent_authored_signals": [
                {
                    "signal_code": "这不能算我被摸的鼻子被白费了",
                    "rationale_code": "乱码信号",
                    "confidence_bp": 5000,
                },
                {
                    "signal_code": "不回我也不硬下没两没了的等让我不亲自那单簿子和账闷在筐里烂下去",
                    "rationale_code": "乱码2",
                    "confidence_bp": 5500,
                },
                {
                    "signal_code": "今天聊得挺轻松，互相吐槽了一下选课",
                    "rationale_code": "正常相处记录",
                    "confidence_bp": 6000,
                },
            ],
        },
    }
    compiled = _relationship_entry(
        rel_item,
        fields=("subject_ref", "stage", "recent_authored_signals"),
    )
    assert compiled is not None
    sigs = compiled["recent_authored_signals"]
    assert len(sigs) == 1
    assert sigs[0]["signal_code"] == "今天聊得挺轻松，互相吐槽了一下选课"

    # Cloned memory_understandings under same facet collapse to newest; fresh corroborated entry outranks stale one
    now_iso = "2026-11-19T20:00:00+08:00"
    understandings = [
        {
            "facet": "private_self",
            "selected_at": "2026-11-17T06:00:00+08:00",
            "confidence_bp": 8500,
            "summary": "家里生活费减半、勤工助学排班还没确认，我得先把自己的日子过稳。",
        },
        {
            "facet": "private_self",
            "selected_at": "2026-11-18T17:00:00+08:00",
            "confidence_bp": 8500,
            "summary": "家里生活费减半、勤工助学排班还没确认，我得先把自己的日子过稳（更新版）。",
        },
        {
            "facet": "subjective_relationship",
            "selected_at": "2026-11-01T10:00:00+08:00",
            "confidence_bp": 9000,
            "summary": "两周多以前的陈旧猜想，后面一直没有新事实支撑。",
        },
        {
            "facet": "relational_habit",
            "selected_at": "2026-11-19T19:20:00+08:00",
            "confidence_bp": 6800,
            "summary": "今天互相调侃打卡挺轻松，聊起来没什么负担。",
        },
    ]
    curated = _curate_labile_interpretations(
        understandings,
        logical_time_raw=now_iso,
        text_keys=("summary",),
        time_keys=("selected_at",),
        facet_key="facet",
        half_life_days=10.0,
    )
    assert len(curated) == 3  # two identical private_self clones collapsed to newest
    ps = [u for u in curated if u["facet"] == "private_self"]
    assert len(ps) == 1 and "更新版" in ps[0]["summary"]
    # 18-day stale item (9000 * 0.5^1.8 = 2585) sinks behind fresh 1-hour item (6800)
    facets_in_order = [u["facet"] for u in curated]
    assert facets_in_order.index("relational_habit") < facets_in_order.index("subjective_relationship")

    # Consolidation instruction no longer locks in corrupted baselines
    assert "严禁直接抹掉前情基线" not in UNDERSTANDING_INSTRUCTION
    assert "release" in UNDERSTANDING_INSTRUCTION


def test_sol4_homeostatic_tension_throttles_idle_friend_but_preserves_cold_war_and_crush() -> None:
    now = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)

    # 1. Idle ordinary friend (5 days quiet, no conflict) -> long cooldown (~67h)
    proj_idle_friend = SimpleNamespace(
        logical_time=now,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="friend",
                variables=SimpleNamespace(closeness_bp=1835),
            ),
        ),
        affect_episodes=(),
        threads=(),
    )
    t_idle = project_homeostatic_tension(
        proj_idle_friend,
        logical_time=now,
        last_user_observation_at=now - timedelta(days=5),
    )
    assert t_idle.effective_min_interval_seconds(14_400) >= 180_000  # >= 50h
    assert t_idle.warm_recall_weight == 1.0

    # 2. Close friend Day 1 cold war (high anger + open conflict thread) -> short cooldown (~4.5h) & low warm recall
    proj_cold_war_d1 = SimpleNamespace(
        logical_time=now,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="close_friend",
                variables=SimpleNamespace(closeness_bp=5200),
            ),
        ),
        affect_episodes=(
            SimpleNamespace(
                status="active",
                components=(
                    SimpleNamespace(
                        dimension="anger",
                        decay_anchor_intensity_bp=5500,
                        decay_anchor_at=now - timedelta(hours=12),
                        decay_not_before=now - timedelta(hours=12),
                        decay_profile=SimpleNamespace(half_life_seconds=48 * 3600),
                    ),
                ),
            ),
        ),
        threads=(SimpleNamespace(status="open", kind="conflict"),),
    )
    t_cw1 = project_homeostatic_tension(
        proj_cold_war_d1,
        logical_time=now,
        last_user_observation_at=now - timedelta(hours=20),
    )
    assert t_cw1.effective_min_interval_seconds(14_400) <= 25_000
    assert t_cw1.warm_recall_weight < 0.65

    # 3. Same cold war at Day 7 (anger naturally decayed) -> still ruminating, AND warm_recall_weight recovered!
    t_cw7 = project_homeostatic_tension(
        proj_cold_war_d1,
        logical_time=now + timedelta(days=7),
        last_user_observation_at=now - timedelta(hours=20),
    )
    assert t_cw7.effective_min_interval_seconds(14_400) <= 72_000
    assert t_cw7.warm_recall_weight > t_cw1.warm_recall_weight + 0.2


@pytest.mark.asyncio
async def test_sol1_latent_impulse_weighted_draw_is_deterministic_and_non_collapsing() -> None:
    cands = [
        {"id": "c1", "weight": 0.40, "impulse": "顺手问他今天吃晚饭了没"},
        {"id": "c2", "weight": 0.28, "impulse": "想起刚才有点欠人情，心里别扭先不回"},
        {"id": "c3", "weight": 0.20, "impulse": "忽然想起他上周保研委屈还逗我笑，心里一软想关心他"},
        {"id": "c4", "weight": 0.12, "impulse": "太困了什么都不想发"},
    ]
    # Determinism: identical seed -> identical draw
    d1 = draw_weighted_latent_impulse(
        cands, world_id="w:1", snapshot_id="s:1", trigger_ref="t:1", purpose="proactive_contact"
    )
    d2 = draw_weighted_latent_impulse(
        cands, world_id="w:1", snapshot_id="s:1", trigger_ref="t:1", purpose="proactive_contact"
    )
    assert d1 is not None and d1 == d2
    assert d1["contract"] == "latent-impulse-spotlight.1"

    # Diversity across 20 triggers: must not collapse 100% to c1
    drawn_ids = {
        draw_weighted_latent_impulse(
            cands, world_id="w:1", snapshot_id="s:1", trigger_ref=f"t:{i}", purpose="proactive_contact"
        )["selected_id"]
        for i in range(20)
    }
    assert len(drawn_ids) >= 3

    # Integration with StructuredCharacterRoleFaculty._base_messages via LATENT_IMPULSE_SPOTLIGHT
    class _DummyModel:
        model = "fixture-role-model"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            return "{}"

        async def complete_json(self, *args: object, **kwargs: object) -> str:
            return json.dumps({"candidates": cands}, ensure_ascii=False)

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        base_prompt="你是沈知栀。",
        speech_frame="说话轻巧平实。",
    )
    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="fixture-role-model",
        character_disposition=configured_living_frame(frame),
        reference_wire=True,
        latent_impulse_sampling_enabled=True,
    )
    cap_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "spontaneous_contact"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    cap = _InteriorCapabilityManifest(
        capability_ref="capability:proactive:test",
        capability_kind="proactive_contact",
        payload_json=cap_json,
        payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    snap = SimpleNamespace(
        snapshot_id="inner-life-snapshot:sha256:" + ("2" * 64),
        world_id="world:test",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc),
        snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
        life_source_origin=None,
        source_refs=("source:private_self",),
        materials={"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
        model_view=lambda *, include_lifecycle_states=False: {
            "contract": "inner-life-snapshot.1",
            "availability": "available",
            "snapshot_id": "inner-life-snapshot:sha256:" + ("2" * 64),
            "world_id": "world:test",
            "actor_ref": "agent:companion",
            "materials": {"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
            "source_refs": ["source:private_self"],
            "source_inventory": [{"source_ref": "source:private_self", "scope": "stable_self"}],
        },
    )
    req = _InteriorRoleRequest.model_construct(
        inner_turn_id="turn:vs:1",
        phase="consider",
        subject_ref="subj:vs:1",
        trigger_ref="trig:vs:1",
        purpose="proactive_contact",
        context_note="vs test",
        subject_source_refs=("source:private_self",),
        capability_manifest=cap,
        snapshot=snap,
        source_reference_contract=None,
        recall_completed=False,
        recall_parent_author_lineage=None,
        recall_parent_usage_json=None,
        correction_ordinal=0,
        correction_failure_code=None,
        correction_failure_detail=None,
        correction_rejected_expression=None,
        correction_rejected_role_result=None,
    )
    tok = LATENT_IMPULSE_SPOTLIGHT.set(d1)
    try:
        msgs = faculty._base_messages(req, contract=faculty._resolve_contract(req))
        user_payload = json.loads(msgs[1]["content"])
        assert user_payload["attention_spotlight"]["contract"] == "latent-impulse-spotlight.1"
        assert user_payload["attention_spotlight"]["selected_id"] == d1["selected_id"]
    finally:
        LATENT_IMPULSE_SPOTLIGHT.reset(tok)
