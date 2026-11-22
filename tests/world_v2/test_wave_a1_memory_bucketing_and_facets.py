from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.memory_consolidation_contract import (
    CONTRACT,
    HOST_SOURCE_BINDING,
    UNDERSTANDING_CONTRACT,
    MemoryReviewBatch,
    tool_contract,
    validate_payload,
)
from companion_daemon.world_v2.memory_consolidation_runtime import (
    UNDERSTANDING_INSTRUCTION,
    MemoryConsolidationRuntime,
    _is_counterpart_dyadic_candidate,
    _memory_review_due_sort_key,
    balanced_memory_batch,
)
from companion_daemon.world_v2.plugins.memory_atlas import (
    WAVE_A1_EPISTEMIC_TAGS,
    _annotate_unshared_materials_and_trigger,
    _build_core_life_atlas,
    _walking_in_shared_dialogue_callback,
    _walking_in_spontaneous_memory_flash,
    extract_wave_a1_spotlight_understandings,
)


def _make_candidate(
    candidate_id: str,
    source_kinds: tuple[str, ...],
    *,
    subject_ref: str | None = None,
    subject_refs: tuple[str, ...] | None = None,
    status: str = "active",
    reviewed_at: datetime | None = None,
    review_due_at: datetime | None = None,
    updated_at: datetime | None = None,
):
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    bindings = tuple(
        SimpleNamespace(
            source_kind=kind,
            source_id=f"{kind}:{candidate_id}:{idx}",
            model_dump=lambda mode="json", _k=kind, _id=candidate_id, _i=idx: {
                "source_kind": _k,
                "source_id": f"{_k}:{_id}:{_i}",
            },
        )
        for idx, kind in enumerate(source_kinds)
    )
    values = SimpleNamespace(
        summary_ref=f"summary:{candidate_id}",
        summary_payload_hash="a" * 64,
        source_bindings=bindings,
        status=status,
        privacy_ceiling="private",
        reviewed_at=reviewed_at or (now - timedelta(days=2)),
        review_due_at=review_due_at,
        subject_ref=subject_ref,
        subject_refs=subject_refs,
    )
    return SimpleNamespace(
        candidate_id=candidate_id,
        values=values,
        updated_at=updated_at or (now - timedelta(hours=6)),
    )


def test_is_counterpart_dyadic_candidate_classifier() -> None:
    for kind in ("fact", "observation", "dialogue", "relationship", "expression"):
        assert _is_counterpart_dyadic_candidate(_make_candidate(f"c:{kind}", (kind,))) is True

    assert _is_counterpart_dyadic_candidate(_make_candidate("c:exp", ("experience",))) is False
    assert _is_counterpart_dyadic_candidate(_make_candidate("c:pre", ("prehistory",))) is False
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:npc", ("experience",), subject_ref="npc:linwan")
    ) is False
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:self", ("experience",), subject_ref="agent:companion")
    ) is False

    # Non-companion counterpart subject_ref promotes even experience/terminal_thread into dyadic bucket
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:user_exp", ("experience",), subject_ref="user:geoff")
    ) is True
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:cp_thread", ("terminal_thread",), subject_ref="counterpart:primary")
    ) is True
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:cp_refs", ("experience",), subject_refs=("agent:companion", "user:geoff"))
    ) is True
    # Mixed source bindings containing at least one dyadic kind
    assert _is_counterpart_dyadic_candidate(
        _make_candidate("c:mixed", ("experience", "fact"))
    ) is True


def test_b01_bucketing_breaks_19_to_1_starvation_ratio() -> None:
    experiences = [_make_candidate(f"exp:{i:03d}", ("experience",)) for i in range(484)]
    prehistories = [_make_candidate(f"pre:{i:03d}", ("prehistory",)) for i in range(237)]
    facts = [_make_candidate(f"fact:{i:02d}", ("fact",)) for i in range(38)]
    # Worst-case ordering: all 721 self_world candidates placed BEFORE the 38 counterpart facts
    pool = [*experiences, *prehistories, *facts]

    drained_fact_ids: list[str] = []
    drained_self_ids: list[str] = []
    remaining = list(pool)
    batches_to_drain_facts = 0
    while any(_is_counterpart_dyadic_candidate(c) for c in remaining):
        batch = balanced_memory_batch(remaining, limit=8)
        assert len(batch) == 8
        cp_in_batch = [c for c in batch if _is_counterpart_dyadic_candidate(c)]
        sw_in_batch = [c for c in batch if not _is_counterpart_dyadic_candidate(c)]
        # Balanced floor guarantees neither counterpart nor own-life is starved!
        assert len(sw_in_batch) >= 4
        if len(cp_in_batch) >= 4:
            assert len(cp_in_batch) == 4 and len(sw_in_batch) == 4
        drained_fact_ids.extend(c.candidate_id for c in cp_in_batch)
        drained_self_ids.extend(c.candidate_id for c in sw_in_batch)
        chosen_ids = {c.candidate_id for c in batch}
        remaining = [c for c in remaining if c.candidate_id not in chosen_ids]
        batches_to_drain_facts += 1

    # 38 facts drain steadily across 10 balanced batches (9x4 + 2), while 42 own-life items progress in parallel
    assert batches_to_drain_facts == 10
    assert len(drained_fact_ids) == 38
    assert len(set(drained_fact_ids)) == 38
    assert len(drained_self_ids) == 42

    # Once counterpart facts are empty, self_world preserves exact experience/prehistory round-robin
    self_only_batch = balanced_memory_batch(remaining, limit=8)
    assert len(self_only_batch) == 8
    kinds = [c.values.source_bindings[0].source_kind for c in self_only_batch]
    assert kinds == ["experience", "prehistory"] * 4


def test_b01_small_counterpart_batches_never_drowned_by_self_essays() -> None:
    self_pool = [
        *[_make_candidate(f"exp:{i}", ("experience",)) for i in range(20)],
        *[_make_candidate(f"pre:{i}", ("prehistory",)) for i in range(20)],
    ]

    # 1 counterpart candidate -> placed first + remaining 7 slots filled by self_world round-robin
    one_fact = [_make_candidate("fact:0", ("fact",))]
    batch_1 = balanced_memory_batch([*self_pool, *one_fact], limit=8)
    assert len(batch_1) == 8
    assert batch_1[0].candidate_id == "fact:0"
    assert sum(1 for c in batch_1 if _is_counterpart_dyadic_candidate(c)) == 1
    assert sum(1 for c in batch_1 if not _is_counterpart_dyadic_candidate(c)) == 7
    assert [c.values.source_bindings[0].source_kind for c in batch_1[1:]] == [
        "experience",
        "prehistory",
        "experience",
        "prehistory",
        "experience",
        "prehistory",
        "experience",
    ]

    # 2 counterpart candidates -> both included + 6 self_world = full 8-item balanced batch
    two_facts = [_make_candidate("fact:0", ("fact",)), _make_candidate("diag:0", ("dialogue",))]
    batch_2 = balanced_memory_batch([*self_pool, *two_facts], limit=8)
    assert len(batch_2) == 8
    assert sum(1 for c in batch_2 if _is_counterpart_dyadic_candidate(c)) == 2
    assert sum(1 for c in batch_2 if not _is_counterpart_dyadic_candidate(c)) == 6

    # 3 counterpart candidates -> all 3 included + 5 self_world = full 8-item balanced batch
    three_cp = [
        _make_candidate("fact:0", ("fact",)),
        _make_candidate("diag:0", ("dialogue",)),
        _make_candidate("obs:0", ("observation",)),
    ]
    batch_3 = balanced_memory_batch([*self_pool, *three_cp], limit=8)
    assert len(batch_3) == 8
    assert sum(1 for c in batch_3 if _is_counterpart_dyadic_candidate(c)) == 3
    assert sum(1 for c in batch_3 if not _is_counterpart_dyadic_candidate(c)) == 5

    # Pure self_world with limit=8 remains unchanged
    pure_self = balanced_memory_batch(self_pool, limit=8)
    assert len(pure_self) == 8
    assert [c.values.source_bindings[0].source_kind for c in pure_self] == [
        "experience",
        "prehistory",
    ] * 4


def test_b01_due_sort_priority_and_coalesce_safety() -> None:
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    due_past = now - timedelta(hours=2)
    due_older = now - timedelta(hours=10)
    due_coalesce = now + timedelta(hours=1)

    c_ack_self_old = _make_candidate("self:ack", ("experience",), review_due_at=due_older)
    c_unack_self = _make_candidate("self:unack", ("prehistory",), review_due_at=due_older)
    c_ack_cp = _make_candidate("cp:ack", ("fact",), review_due_at=due_past)
    c_unack_cp = _make_candidate("cp:unack", ("fact",), review_due_at=due_past)
    c_future_cp = _make_candidate("cp:future", ("fact",), review_due_at=due_coalesce)

    items = [
        (c_ack_self_old, due_older, True),
        (c_unack_self, due_older, False),
        (c_ack_cp, due_past, True),
        (c_unack_cp, due_past, False),
        (c_future_cp, due_coalesce, False),
    ]
    ordered = sorted(
        items,
        key=lambda row: _memory_review_due_sort_key(
            row[0], now=now, due_at_value=row[1], acknowledged=row[2]
        ),
    )
    assert [row[0].candidate_id for row in ordered] == [
        "cp:unack",
        "cp:ack",
        "self:unack",
        "self:ack",
        "cp:future",
    ]


def test_open_does_not_stall_when_only_future_coalesce_counterpart_items_fill_limit(
    monkeypatch,
) -> None:
    """If 8+ counterpart items are only in (now, now+4h] while self_world items are due <= now,
    _open() must still batch the due-now self_world items instead of returning None."""
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    future_facts = [
        _make_candidate(
            f"cp:future:{i}",
            ("fact",),
            review_due_at=now + timedelta(hours=2),
            updated_at=now - timedelta(hours=2),
        )
        for i in range(10)
    ]
    due_self = [
        _make_candidate(
            f"self:now:{i}",
            ("experience",),
            review_due_at=now - timedelta(minutes=30),
            updated_at=now - timedelta(days=2),
        )
        for i in range(3)
    ]
    captured_jobs: list[dict] = []

    class _FakeContentStore:
        def put_if_absent(self, item):
            captured_jobs.append({"ref": item.content_ref, "text": item.text})

    class _FakeCompiler:
        def __init__(self, **_kwargs):
            pass

        def compile(self, *, candidates, **_kwargs):
            return SimpleNamespace(
                items=[
                    SimpleNamespace(
                        candidate_id=c.candidate_id,
                        model_dump=lambda mode="json", _cid=c.candidate_id: {
                            "candidate_id": _cid,
                            "source_excerpts": [{"text": f"text:{_cid}"}],
                        },
                    )
                    for c in candidates
                ]
            )

    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime.MemoryRetrievalCompiler",
        _FakeCompiler,
    )
    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime.support_fingerprint",
        lambda c: f"fp:{c.candidate_id}",
    )

    runtime = object.__new__(MemoryConsolidationRuntime)
    runtime._ledger = SimpleNamespace()
    runtime._content = _FakeContentStore()
    runtime._actor_ref = "agent:companion"
    runtime._understanding_embedding = None
    runtime._understandings = SimpleNamespace(
        schedule=lambda _proj: SimpleNamespace(acknowledged={f"fp:{c.candidate_id}" for c in (*future_facts, *due_self)}),
        read=lambda _proj: SimpleNamespace(active=(), pending_count=0),
        context_candidates=lambda _proj, _due, _snap, exclude_ids=None: (),
    )
    runtime._cursor = lambda _proj: SimpleNamespace(world_revision=10)
    clock_ev = SimpleNamespace(
        event_id="event:clock:1",
        created_at=now,
        trace_id="trace:1",
        correlation_id="corr:1",
    )

    async def _fake_lookup(_eid):
        return clock_ev, None

    committed: list[tuple] = []

    async def _fake_commit(events, **_kwargs):
        committed.extend(events)

    runtime._lookup = _fake_lookup
    runtime._event = lambda **kw: kw
    runtime._commit_at_cursor = _fake_commit

    for c in (*future_facts, *due_self):
        c.model_dump = lambda mode="json", _cid=c.candidate_id: {"candidate_id": _cid}

    projection = SimpleNamespace(
        world_id="world:test",
        world_revision=10,
        logical_time=now,
        memory_candidates=(*future_facts, *due_self),
        committed_world_event_refs=(
            SimpleNamespace(event_id="event:clock:1", event_type="ClockAdvanced", logical_time=now),
        ),
        trigger_processes=(),
    )

    proc = asyncio.run(runtime._open(projection))
    assert proc is not None
    assert len(committed) == 1
    assert len(captured_jobs) == 1
    job = json.loads(captured_jobs[0]["text"])
    batch_ids = [c["candidate_id"] for c in job["candidates"]]
    for expected_self_id in ("self:now:0", "self:now:1", "self:now:2"):
        assert expected_self_id in batch_ids


def test_n04_n16_consolidation_prompts_and_batch_backward_compatibility() -> None:
    for facet in ("shared_wishlist", "personal_longing", "cherished_object", "relational_norms"):
        assert facet in UNDERSTANDING_INSTRUCTION

    assert "严禁当成已定日程或硬承诺" in UNDERSTANDING_INSTRUCTION
    assert "非已定计划" in UNDERSTANDING_INSTRUCTION
    assert "严禁直接抹掉前情基线" not in UNDERSTANDING_INSTRUCTION
    assert "release" in UNDERSTANDING_INSTRUCTION

    contract = tool_contract(
        capability_payload={
            "world_id": "world:test",
            "offered_tokens": ["m0", "m1", "m2", "m3"],
            "understanding_tokens": [],
            "understanding_source_tokens": ["m0", "m1", "m2", "m3"],
            "understanding_contract": UNDERSTANDING_CONTRACT,
            "source_binding": HOST_SOURCE_BINDING,
        },
        source_refs=("mem:0", "mem:1", "mem:2", "mem:3"),
        recall_allowed=False,
        compact_synthesis_transport=True,
        named_choices=True,
        quote_handles=True,
    )
    desc = contract.provider_tools[0]["function"]["description"]
    for facet in (
        "private_self",
        "counterpart_portrait",
        "prospective_concern",
        "open_curiosity",
        "relational_habit",
        "relational_norms",
        "shared_callback",
        "shared_wishlist",
        "personal_longing",
        "cherished_object",
        "personal_taste",
    ):
        assert facet in desc

    # Backward-compatible MemoryReviewBatch + validate_payload with 4-item batch & new facets
    readings = {
        "m0": {"source_excerpts": [{"text": "他说以后有机会一起去苏州听评弹吃松鼠桂鱼"}]},
        "m1": {"source_excerpts": [{"text": "晚上路过旧书摊顺手翻了本胶片画册心里有点想学冲卷"}]},
        "m2": {"source_excerpts": [{"text": "他去年寄来的绿色帆布书签我一直夹在笔记里"}]},
        "m3": {"source_excerpts": [{"text": "我们俩平时互损都带句狗头不会真往心里去"}]},
    }
    payload = {
        "contract": CONTRACT,
        "choices": [
            {"candidate_token": f"m{i}", "disposition": "retain", "next_review_hours": 72}
            for i in range(4)
        ],
        "understandings": [
            {
                "operation": "retain",
                "predecessor_tokens": [],
                "facet": "shared_wishlist",
                "summary": "两人随口聊过以后有机会一起去苏州听评弹，目前只是轻松畅想并非已定行程。",
                "confidence_bp": 7400,
                "evidence_quotes": [{"source_token": "m0", "quote": "以后有机会一起去苏州听评弹"}],
            },
            {
                "operation": "retain",
                "predecessor_tokens": [],
                "facet": "personal_longing",
                "summary": "最近翻到胶片画册心里悄悄萌芽了学冲卷的小念头，还没落成计划。",
                "confidence_bp": 6800,
                "evidence_quotes": [{"source_token": "m1", "quote": "心里有点想学冲卷"}],
            },
            {
                "operation": "retain",
                "predecessor_tokens": [],
                "facet": "cherished_object",
                "summary": "他去年寄来的绿色帆布书签一直夹在我的笔记里陪着我。",
                "confidence_bp": 8200,
                "evidence_quotes": [{"source_token": "m2", "quote": "绿色帆布书签我一直夹在笔记里"}],
            },
        ],
    }
    validate_payload(
        payload,
        frozenset({"m0", "m1", "m2", "m3"}),
        source_tokens={"m0", "m1", "m2", "m3"},
        predecessor_tokens=set(),
        readings=readings,
    )
    batch = MemoryReviewBatch.model_validate_json(json.dumps(payload))
    assert len(batch.choices) == 4
    assert [u.facet for u in batch.understandings or ()] == [
        "shared_wishlist",
        "personal_longing",
        "cherished_object",
    ]

    # Historical minimal payload without understandings remains valid
    legacy_payload = {
        "contract": CONTRACT,
        "choices": [{"candidate_token": "m0", "disposition": "retain", "next_review_hours": 48}],
    }
    validate_payload(legacy_payload, frozenset({"m0"}))
    legacy_batch = MemoryReviewBatch.model_validate_json(json.dumps(legacy_payload))
    assert legacy_batch.understandings is None


def test_memory_atlas_epistemic_isolation_labels_and_routing() -> None:
    now_iso = "2026-11-21T12:00:00+08:00"
    materials = {
        "logical_time": now_iso,
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_wishlist",
                "summary": "随口聊过以后秋天一起去苏州平江路晃悠听评弹。",
            },
            {
                "status": "active",
                "facet": "relational_norms",
                "summary": "平时互损两句没事，但真聊到家里烦心事会自然收住玩笑。",
            },
            {
                "status": "active",
                "facet": "personal_longing",
                "summary": "最近有点想报个夜校手冲咖啡课，不过还没决定要不要去。",
            },
            {
                "status": "active",
                "facet": "cherished_object",
                "summary": "教学楼拐角那只断尾三花猫每次傍晚都会蹲在车棚边蹭裤脚。",
            },
        ],
    }
    atlas = _build_core_life_atlas(materials, [], logical_time=now_iso)
    milestones = atlas.get("shared_history_and_relationship_milestones", [])
    arcs = atlas.get("active_life_arcs_and_recent_clusters", [])
    cp_claims = atlas.get("counterpart_recent_claims_and_facts", [])

    # Relationship facets surface in shared_history_and_relationship_milestones with exact tags
    assert any(
        WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in line and "苏州平江路" in line
        for line in milestones
    )
    assert any(
        WAVE_A1_EPISTEMIC_TAGS["relational_norms"] in line and "互损两句没事" in line
        for line in milestones
    )
    # Self facets surface in active_life_arcs_and_recent_clusters with exact tags
    assert any(
        WAVE_A1_EPISTEMIC_TAGS["personal_longing"] in line and "手冲咖啡课" in line
        for line in arcs
    )
    assert any(
        WAVE_A1_EPISTEMIC_TAGS["cherished_object"] in line and "断尾三花猫" in line
        for line in arcs
    )
    # Wishlists / longings / objects NEVER collide with counterpart hard claims/commitments
    assert all("苏州平江路" not in c and "手冲咖啡课" not in c for c in cp_claims)
    assert all("手冲咖啡课" not in m and "断尾三花猫" not in m for m in milestones)
    assert all("苏州平江路" not in a and "互损两句没事" not in a for a in arcs)

    # Prefix matching (wishlist_* / relational_norm_*) also routes and tags cleanly
    prefix_atlas = _build_core_life_atlas(
        {
            "logical_time": now_iso,
            "memory_understandings": [
                {"status": "active", "facet": "wishlist_travel", "summary": "有空一起去海边看日出。"},
                {"status": "active", "facet": "relational_norm_nickname", "summary": "他习惯叫我小沈我也习惯随口回嘴。"},
            ],
        },
        [],
        logical_time=now_iso,
    )
    p_ms = prefix_atlas.get("shared_history_and_relationship_milestones", [])
    assert any(WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in line for line in p_ms)
    assert any(WAVE_A1_EPISTEMIC_TAGS["relational_norms"] in line for line in p_ms)

    # Even when combined with shared_interaction_records into a causal chain, top wishlist retains epistemic tag
    chain_atlas = _build_core_life_atlas(
        {
            "logical_time": now_iso,
            "memory_understandings": [
                {
                    "status": "active",
                    "facet": "shared_wishlist",
                    "summary": "之前聊过有空去苏州听评弹，纯属随口畅想。",
                }
            ],
        },
        [
            {
                "alias": "S01",
                "slice": "relevant_facts",
                "scopes": ["shared_history"],
                "preview": "聊起苏州评弹和老街",
            }
        ],
        logical_time=now_iso,
    )
    chain_ms = chain_atlas.get("shared_history_and_relationship_milestones", [])
    assert any(
        "[共同经历与关系因果链]" in line and WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in line
        for line in chain_ms
    )

    # Single-Place Projection hygiene compatibility: 0 violations when atlas + materials both carry Wave A1 facets
    packet = {
        "inner_life_snapshot": {"materials": materials},
        "context_window": {"core_life_atlas": atlas},
        "current_trigger_message": {
            "text": "晚上好呀",
            "current_inner_moment": "此刻时间：19:30（晚上）；眼前环境余光：在宿舍书桌前。",
        },
    }
    cleaned = enforce_single_place_slim4_hygiene(packet)
    health = audit_slim4_context_health(cleaned)
    assert health.violations == ()


def test_shared_wishlist_and_norms_do_not_false_trigger_epistemic_mismatch() -> None:
    materials = {
        "recent_dialogue": [
            {"speaker": "companion", "text": "今天刚下课有点饿了"},
        ],
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_wishlist",
                "summary": "聊过以后想一起去莫干山民宿发呆看星星。",
            },
            {
                "status": "active",
                "facet": "relational_norms",
                "summary": "平时叫外号互损都不会真生气。",
            },
        ],
    }
    result = {
        "current_trigger_message": {
            "text": "你之前不是还说想去莫干山民宿发呆看星星嘛",
        }
    }
    _annotate_unshared_materials_and_trigger(result, materials)
    assert "epistemic_prior_knowledge_mismatch" not in result["current_trigger_message"]


def test_spontaneous_recall_surfaces_all_four_wave_a1_facets_with_epistemic_isolation() -> None:
    # 1. shared_wishlist surfaces in _walking_in_shared_dialogue_callback with exact isolation tag
    wl_mats = {
        "logical_time": "2026-11-21T08:00:00Z",
        "recent_dialogue": [{"speaker": "companion", "text": "中午去食堂吃了拌面"}],
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_wishlist",
                "summary": "随口聊过以后秋天一起去杭州西湖边骑车吃桂花糕",
            }
        ],
    }
    cb_wl = _walking_in_shared_dialogue_callback(materials=wl_mats)
    assert cb_wl is not None
    assert cb_wl.startswith("被勾起的你们旧话头/小梗：")
    assert WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in cb_wl
    assert "不是已定日程或硬承诺" in cb_wl
    assert "西湖边骑车" in cb_wl

    # 2. relational_norms surfaces with exact isolation tag (and NPC-only norms are ignored)
    norm_mats = {
        "logical_time": "2026-11-21T09:00:00Z",
        "recent_dialogue": [{"speaker": "companion", "text": "刚把讲义打印完"}],
        "memory_understandings": [
            {
                "status": "active",
                "subject_ref": "npc:linwan",
                "facet": "relational_norms",
                "summary": "林晚平时开会都习惯抢先记笔记。",
            },
            {
                "status": "active",
                "subject_ref": "user:primary",
                "facet": "relational_norms",
                "summary": "我们俩平时晚安前总会随手甩个沙雕图收尾。",
            },
        ],
    }
    cb_norm = _walking_in_shared_dialogue_callback(materials=norm_mats)
    assert cb_norm is not None
    assert cb_norm.startswith("被勾起的你们旧话头/小梗：")
    assert WAVE_A1_EPISTEMIC_TAGS["relational_norms"] in cb_norm
    assert "沙雕图收尾" in cb_norm
    assert "林晚" not in cb_norm

    # 3. chosen_dialogue linked_reflection preserves epistemic tag for shared_wishlist
    cb_linked = _walking_in_shared_dialogue_callback(
        automatic_prefetch={
            "items": [
                {
                    "source_slice": "recent_dialogue",
                    "source_ref": "dialogue-episode:1",
                    "text": "一段聊天：\n他：等秋天去西湖边骑车吹风一定爽\n我：还要买桂花糕边骑边吃",
                }
            ]
        },
        materials=wl_mats,
    )
    assert cb_linked is not None
    assert WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in cb_linked

    # 4. personal_longing surfaces in _walking_in_spontaneous_memory_flash with exact isolation tag
    longing_mats = {
        "logical_time": "2026-11-21T10:00:00Z",
        "memory_understandings": [
            {
                "status": "active",
                "facet": "personal_longing",
                "summary": "最近看到别人在草坪弹尤克里里，心里悄悄有点想学几首简单曲子",
            }
        ],
    }
    flash_longing = _walking_in_spontaneous_memory_flash(
        materials=longing_mats,
        logical_time=datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc),
    )
    assert flash_longing is not None
    assert flash_longing.startswith("脑海顺带闪过的旧事：")
    assert WAVE_A1_EPISTEMIC_TAGS["personal_longing"] in flash_longing
    assert "不是已定计划或承诺" in flash_longing
    assert "尤克里里" in flash_longing

    # 5. cherished_object surfaces in _walking_in_spontaneous_memory_flash with exact tag
    obj_mats = {
        "logical_time": "2026-11-21T11:00:00Z",
        "memory_understandings": [
            {
                "status": "active",
                "facet": "cherished_object",
                "summary": "他送的那支旧铜笔帽钢笔我写读书笔记一直随身带着",
            }
        ],
    }
    flash_obj = _walking_in_spontaneous_memory_flash(
        materials=obj_mats,
        logical_time=datetime(2026, 11, 21, 11, 0, tzinfo=timezone.utc),
    )
    assert flash_obj is not None
    assert flash_obj.startswith("脑海顺带闪过的旧事：")
    assert WAVE_A1_EPISTEMIC_TAGS["cherished_object"] in flash_obj
    assert "旧铜笔帽钢笔" in flash_obj

    # 6. Anti-repetition skips recently mentioned personal_longing
    flash_repeated = _walking_in_spontaneous_memory_flash(
        materials=longing_mats,
        companion_texts=["最近看到别人在草坪弹尤克里里心里悄悄有点想学几首简单曲子"],
        logical_time=datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc),
    )
    assert flash_repeated is None

    # 7. Time-bucket rotation surfaces multiple facets across distinct hours
    mixed_dyadic = {
        "memory_understandings": [
            {"status": "active", "facet": "shared_callback", "summary": "上次把把子肉听成肘子肉的梗"},
            {"status": "active", "facet": "shared_wishlist", "summary": "以后一起去苏州听评弹的畅想"},
            {"status": "active", "facet": "relational_norms", "summary": "平时互损不较真的默契尺度"},
        ],
    }
    seen_tags = set()
    for hour in range(24):
        res = _walking_in_shared_dialogue_callback(
            materials={**mixed_dyadic, "logical_time": f"2026-11-21T{hour:02d}:00:00Z"}
        )
        if res:
            if WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in res:
                seen_tags.add("shared_wishlist")
            elif WAVE_A1_EPISTEMIC_TAGS["relational_norms"] in res:
                seen_tags.add("relational_norms")
            elif "把子肉" in res:
                seen_tags.add("shared_callback")
    assert seen_tags == {"shared_callback", "shared_wishlist", "relational_norms"}

    # 8. Spontaneous flash rotation mixes prehistory, personal_longing, and cherished_object across hours
    mixed_self_mats = {
        "memory_understandings": [
            {
                "status": "active",
                "facet": "personal_longing",
                "summary": "悄悄想报个夜校手冲咖啡课",
            },
            {
                "status": "active",
                "facet": "cherished_object",
                "summary": "他送的那支旧铜笔帽钢笔一直带在身边",
            },
        ],
    }
    prefetch_pre = {
        "items": [
            {
                "source_ref": "prehistory-record:1",
                "text": "大二那年在旧书摊淘到一本绝版诗集",
            }
        ]
    }
    seen_flash_kinds = set()
    for hour in range(24):
        fl = _walking_in_spontaneous_memory_flash(
            automatic_prefetch=prefetch_pre,
            materials=mixed_self_mats,
            logical_time=datetime(2026, 11, 21, hour, 0, tzinfo=timezone.utc),
        )
        if fl:
            if WAVE_A1_EPISTEMIC_TAGS["personal_longing"] in fl:
                seen_flash_kinds.add("personal_longing")
            elif WAVE_A1_EPISTEMIC_TAGS["cherished_object"] in fl:
                seen_flash_kinds.add("cherished_object")
            elif "绝版诗集" in fl:
                seen_flash_kinds.add("prehistory")
    assert seen_flash_kinds == {"prehistory", "personal_longing", "cherished_object"}


def test_extract_wave_a1_spotlight_understandings_helper() -> None:
    materials = {
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_wishlist",
                "source_ref": "u:wl",
                "summary": "聊过以后冬天一起去哈尔滨看冰雕。",
            },
            {
                "status": "active",
                "facet": "personal_longing",
                "source_ref": "u:pl",
                "summary": "悄悄想攒钱买台二手胶片机。",
            },
            {
                "status": "active",
                "facet": "cherished_object",
                "source_ref": "u:co",
                "summary": "宿舍阳台常来讨小鱼干的橘白小猫。",
            },
            {
                "status": "active",
                "facet": "relational_norms",
                "source_ref": "u:rn",
                "summary": "他发长语音前都会先打一句预告，我也习惯回他简短感想。",
            },
            {
                "status": "active",
                "facet": "personal_longing",
                "privacy_class": "withhold",
                "source_ref": "u:secret",
                "summary": "不应被提取的私密项。",
            },
            {
                "status": "retired",
                "facet": "shared_wishlist",
                "source_ref": "u:old",
                "summary": "已失效的旧畅想。",
            },
        ]
    }
    ref_to_id = {"u:wl": "S01", "u:pl": "S02", "u:co": "S03", "u:rn": "S04"}
    inner, pretext = extract_wave_a1_spotlight_understandings(materials, ref_to_id)
    assert [item["focus_kind"] for item in inner] == ["personal_longing", "relational_norms"]
    assert [item["focus_kind"] for item in pretext] == ["shared_wishlist", "cherished_object"]

    by_kind = {item["focus_kind"]: item for item in (*inner, *pretext)}
    assert by_kind["shared_wishlist"]["citeable_id"] == "S01"
    assert WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"] in by_kind["shared_wishlist"]["text"]
    assert by_kind["personal_longing"]["citeable_id"] == "S02"
    assert WAVE_A1_EPISTEMIC_TAGS["personal_longing"] in by_kind["personal_longing"]["text"]
    assert by_kind["cherished_object"]["citeable_id"] == "S03"
    assert WAVE_A1_EPISTEMIC_TAGS["cherished_object"] in by_kind["cherished_object"]["text"]
    assert by_kind["relational_norms"]["citeable_id"] == "S04"
    assert WAVE_A1_EPISTEMIC_TAGS["relational_norms"] in by_kind["relational_norms"]["text"]
    assert all("不应被提取" not in item["text"] for item in (*inner, *pretext))

    # Attribute access on NamedTuple also works cleanly without ref_to_id
    spot = extract_wave_a1_spotlight_understandings(materials)
    assert len(spot.inner) == 2
    assert len(spot.pretext) == 2
    assert all("citeable_id" not in item for item in (*spot.inner, *spot.pretext))
