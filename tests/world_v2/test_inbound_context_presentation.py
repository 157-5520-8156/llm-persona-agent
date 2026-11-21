from copy import deepcopy
import json
import os
import pytest
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
)
from companion_daemon.world_v2.reference_wire import expand_reference_view, prepare_reference_view
def _dialogue_tail(packet):
    from companion_daemon.world_v2.character_interior import inbound_context_presentation
    presenter = getattr(inbound_context_presentation, "dialogue_tail_inbound_material", None)
    return presenter(packet) if presenter is not None else packet
def test_dialogue_tail_keeps_every_value_and_places_protocol_before_conversation():
    packet = _packet("后面还有一件事", 12)
    packet["request"]["plan_response_input"] = {"proof": "source-bound plan details"}
    snapshot = packet["inner_life_snapshot"]
    snapshot["materials"]["conversation"] = {"entries": [{"source_ref": "dialogue:1"}]}
    snapshot["materials"]["recent_dialogue"] = {
        "stable_turns": [
            {"dialogue_id": "dialogue:1", "speaker": "counterpart", "text": "第一句"},
            {"dialogue_id": "dialogue:2", "speaker": "companion", "text": "角色的短反馈"},
        ],
        "volatile_last_turn": {"speaker": "counterpart", "text": "后面还有一件事"},
        "record_scope": "recorded_utterance_only",
    }
    packet["role_result_correction"] = {"failure": "unchanged precise feedback"}
    original = deepcopy(packet)
    encoded, bindings = prepare_reference_view(packet)
    result = _dialogue_tail(encoded)
    assert expand_reference_view(result, bindings) == original
    assert packet == original
    assert list(result)[-5:] == [
        "inner_life_snapshot",
        "expression_hard_boundaries",
        "request",
        "current_trigger_message",
        "role_result_correction",
    ]
    assert list(result["inner_life_snapshot"])[-3:] == [
        "materials",
        "cursor",
        "source_refs",
    ]
    materials = result["inner_life_snapshot"]["materials"]
    assert list(materials)[-2:] == ["conversation", "recent_dialogue"]
    assert list(materials["recent_dialogue"])[-2:] == ["stable_turns", "volatile_last_turn"]
    assert len(json.dumps(result, ensure_ascii=False)) == len(json.dumps(encoded, ensure_ascii=False))
def test_dialogue_tail_does_not_decode_an_opaque_material_packet_or_invent_dialogue():
    packet = {
        "current_trigger_message": {"text": "保留原话"},
        "inner_life_snapshot": {"materials": {"contract": "shared-string-view.1", "opaque": []}},
        "request": {"call_id": "existing-call"},
    }
    before = deepcopy(packet)
    result = _dialogue_tail(packet)
    assert result == packet == before
    assert result["inner_life_snapshot"]["materials"] == before["inner_life_snapshot"]["materials"]
    assert list(result)[-1] == "current_trigger_message"
def _packet(text, cursor):
    ref = 'event:character:' + 'a' * 64
    return {
        'request': {'call_id': 'call:' + 'b' * 64 + str(cursor)},
        'inner_life_snapshot': {
            'cursor': {'ledger_sequence': cursor},
            'materials': {
                'recent_dialogue': [{'text': text, 'source_ref': 'event:dialogue:' + 'c' * 64 + str(cursor)}],
                'stable_self': [{'text': '她的性格与身世', 'source_ref': ref}],
                'routine_background': {'text': '不强制执行的生活习惯', 'null': None},
                'moments_i_can_share': {'items': [
                    {'candidate_id': 'photo:' + 'd' * 64, 'photo_in_hand': False,
                     'hold_reason': 'expired', 'source_ref': ref},
                ]},
            },
            'source_refs': [ref],
        },
        'expression_hard_boundaries': {'source_refs': [ref]},
        'current_trigger_message': {'text': text},
        'recall_available': True,
    }
def test_ordering_keeps_values_permissions_and_source_decoding_exact():
    packet = _packet('回忆可以有感受，但来源不可改', 12)
    original = deepcopy(packet)
    ordered = cache_ordered_inbound_material(packet)
    assert ordered == packet == original
    view, bindings = prepare_reference_view(ordered)
    assert expand_reference_view(view, bindings) == original
    candidate = view['inner_life_snapshot']['materials']['moments_i_can_share']['items'][0]
    assert candidate['photo_in_hand'] is False and candidate['hold_reason'] == 'expired'
def test_changing_dialogue_does_not_renumber_stable_source_or_break_its_prefix():
    views = [_dialogue_tail(prepare_reference_view(cache_ordered_inbound_material(_packet(text, cursor)))[0])
             for text, cursor in [('昨天怎么样', 12), ('以前的生日呢', 13)]]
    stable = [v['inner_life_snapshot']['materials']['stable_self'] for v in views]
    assert stable[0] == stable[1]
    wire = [json.dumps(v, ensure_ascii=False, separators=(',', ':')) for v in views]
    prefix = os.path.commonprefix(wire)
    assert '她的性格与身世' in prefix
    assert 'expired' in prefix
    assert '昨天怎么样' not in prefix
    assert '以前的生日呢' not in prefix
def test_media_rows_roundtrip_preserves_missing_null_and_literal_selectors():
    import pytest
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        pack_literal_rows, unpack_literal_rows,
    )
    items = [{
        'candidate_id': 'candidate:' + str(index), 'source_ref': 'source:' + str(index),
        'family': 'character_media', 'taxonomy': 'character_media:selfie',
        'privacy_class': 'private', 'photo_in_hand': False, 'hold_reason': 'expired',
        **({'location_ref': None} if index % 2 else {}),
    } for index in range(20)]
    items[0]['hold_reason'] = '__absent_cell__'
    packed = pack_literal_rows(items)
    assert isinstance(packed, dict)
    assert unpack_literal_rows(packed) == items
    assert len(json.dumps(packed)) < len(json.dumps(items))
    corrupted = deepcopy(packed)
    corrupted['stable_rows'][0].pop()
    with pytest.raises(ValueError):
        unpack_literal_rows(corrupted)
def test_reference_codec_understands_media_row_source_columns():
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_inbound_media_rows, unpack_literal_rows,
    )
    original = _packet('试试照片', 12)
    items = original['inner_life_snapshot']['materials']['moments_i_can_share']['items']
    items *= 20
    packed = compact_inbound_media_rows(original)
    view, bindings = prepare_reference_view(cache_ordered_inbound_material(packed))
    expanded = expand_reference_view(view, bindings)
    album = expanded['inner_life_snapshot']['materials']['moments_i_can_share']
    album['items'] = unpack_literal_rows(album['items'])
    assert expanded == original
def test_flat_memory_rows_preserve_nested_keys_absent_null_arrays_and_references():
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        pack_flat_literal_rows, unpack_flat_literal_rows,
    )
    source = "source:" + "e" * 64
    items = [{"token": f"m{i}", "candidate": {"source_ref": source, "values": {
        "salience": {"emotional_residue_bp": 5000}, "nullable": None, "empty": {},
        "a/b~c": {"": "__absent_cell__"}, **({"optional": False} if i % 2 else {}),
    }}, "reading": {"source_excerpts": [{"source_ref": source, "text": "原文不能省略"}]}}
        for i in range(12)]
    packed = pack_flat_literal_rows(items)
    assert isinstance(packed, dict)
    assert unpack_flat_literal_rows(packed) == items
    view, bindings = prepare_reference_view({"memories": packed})
    restored = expand_reference_view(view, bindings)
    assert unpack_flat_literal_rows(restored["memories"]) == items
def test_flat_memory_rows_reject_colliding_or_noncanonical_paths():
    import pytest
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import unpack_flat_literal_rows
    for columns, row in [(["/a", "/a/b"], [1, 2]), (["/bad~2"], [1])]:
        packet = {"contract": "literal-flat-row-table.1", "columns": columns,
                  "stable_rows": [row], "absent_cell": "__absent_cell__"}
        with pytest.raises(ValueError):
            unpack_flat_literal_rows(packet)
def test_reference_codec_interns_world_claim_source_refs_by_scope_losslessly():
    refs = [f"event:settled:{index:02d}:" + "f" * 64 for index in range(25)]
    packet = {
        "capability_manifest": {
            "payload": {
                "world_claim_source_lanes": {
                    "contract": "proactive-world-claim-source-lanes.1",
                    "source_refs_by_scope": {
                        "current_world": refs[:10],
                        "past_world": refs[5:20],
                        "shared_history": refs[10:],
                        "counterpart_history": [],
                        "stable_identity": [refs[0]],
                    },
                }
            }
        }
    }
    view, bindings = prepare_reference_view(packet)
    assert bindings is not None
    encoded_scopes = view["capability_manifest"]["payload"]["world_claim_source_lanes"]["source_refs_by_scope"]
    assert all(item.startswith("@r:") for item in encoded_scopes["current_world"])
    assert len(json.dumps(view)) < len(json.dumps(packet)) * 0.35
    assert expand_reference_view(view, bindings) == packet
@pytest.mark.asyncio
async def test_short_authored_feedback_keeps_wait_and_next_input_complete(tmp_path, monkeypatch):
    from dataclasses import replace
    from test_slim_atomic_author import _CurrentSlimHTTP, _application, _slim
    from test_production_turn_application import _DeliveredTransport
    from test_whole_candidate_author import _inbound
    parts = ("事情还没讲完", "第一件事是会议改期", "第二件事我还在想怎么说")
    feedback = "嗯 你接着说"
    handler = _CurrentSlimHTTP(first_payload={
        **_slim(), "messages": [feedback], "waiting_for": "后续内容",
        "wait": {"after_seconds": 60, "pressure_bp": 2000, "importance_bp": 4000},
    })
    delivered = _DeliveredTransport()
    async with _application(tmp_path, monkeypatch, handler, tool_version="slim4",
                            review_version="25", transport=delivered) as app:
        first = replace(_inbound(), text="\n".join(parts),
                        coalescing_metadata={"content_shapes": ["text", "text", "text"]})
        outcome = await app.respond(first)
        assert outcome.status == "action_authorized"
        assert (await app.drain_actions_once()).status == "settled"
        evidence = app.export_replay_evidence()
        assert delivered.bodies == [feedback]
        assert any(m.response_expectation is not None
                   and m.response_expectation.hoped_response == "后续内容"
                   for m in evidence.projection.expression_plan_manifests)
        assert not evidence.projection.response_expectation_assessments
        next_text = "第二件事：我明天可能不参加了，还没决定"
        second = replace(first, platform_message_id="message:continued-story",
                         trace_id="trace:continued-story", text=next_text,
                         coalescing_metadata={"content_shapes": ["text"]})
        assert (await app.respond(second)).status == "action_authorized"
        author_requests = [r for r in handler.requests
                           if r.get("tool_choice", {}).get("function", {}).get("name", "").startswith("character_")]
        assert len(author_requests) == 2
        first_view, second_view = (json.loads(r["messages"][1]["content"]) for r in author_requests)
        assert first_view["current_trigger_message"]["text"] == "\n".join(parts)
        assert second_view["current_trigger_message"]["text"] == next_text
        dialogue = second_view["inner_life_snapshot"]["materials"]["recent_dialogue"]
        rows = dialogue if isinstance(dialogue, list) else [
            *dialogue.get("stable_turns", []), dialogue.get("volatile_last_turn", {}),
        ]
        retained = [row.get("text") for row in rows if isinstance(row, dict)]
        assert "\n".join(parts) in retained and feedback in retained and next_text in retained
        assert list(first_view)[-1] == "current_trigger_message"
        assert list(second_view)[-1] == "current_trigger_message"
        assert list(first_view).index("inner_life_snapshot") < list(first_view).index("request")
        assert list(second_view).index("inner_life_snapshot") < list(second_view).index("request")
        replay = app.export_replay_evidence()
        assert replay.projection.semantic_hash == replay.replay.semantic_hash
@pytest.mark.asyncio
async def test_saved_previous_layout_recovers_original_request_and_sends_once(tmp_path, monkeypatch):
    from companion_daemon.world_v2.character_interior import inbound_context_presentation
    from companion_daemon.world_v2.visible_review_evidence_storage import read_review_evidence
    from test_launch_visible_source_gate import _audits
    from test_slim_atomic_author import _CurrentSlimHTTP, _application, _slim
    from test_production_turn_application import _DeliveredTransport
    from test_whole_candidate_author import _inbound
    original_text = "角色原来决定发出的内容"
    first_http = _CurrentSlimHTTP(first_payload={**_slim(), "messages": [original_text]})
    with monkeypatch.context() as previous_layout:
        previous_layout.setattr(inbound_context_presentation, "dialogue_tail_inbound_material", lambda packet: packet)
        async with _application(tmp_path, previous_layout, first_http,
                                tool_version="slim4", review_version="25") as app:
            accepted = await app.respond(_inbound())
            assert accepted.status == "action_authorized"
            stored = next(row for row in _audits(app) if row.visible_source_review_json)
            original_request = read_review_evidence(stored.visible_source_review_json)["author_request_json"]
            original_packet = json.loads(json.loads(original_request)["messages"][1]["content"])
            assert list(original_packet)[-2:] != ["inner_life_snapshot", "current_trigger_message"]
    cold_http = _CurrentSlimHTTP()
    delivery = _DeliveredTransport()
    async with _application(tmp_path, monkeypatch, cold_http, tool_version="slim4",
                            review_version="25", transport=delivery) as app:
        recovered = await app.respond(_inbound())
        assert recovered.authorized_action_ids == accepted.authorized_action_ids
        assert not cold_http.requests
        assert (await app.drain_actions_once()).status == "settled"
        assert delivery.bodies == [original_text]
        await app.respond(_inbound())
        await app.drain_actions_once()
        assert delivery.bodies == [original_text] and not cold_http.requests
        stored = next(row for row in _audits(app) if row.visible_source_review_json)
        assert read_review_evidence(stored.visible_source_review_json)["author_request_json"] == original_request
        evidence = app.export_replay_evidence()
        assert evidence.projection.semantic_hash == evidence.replay.semantic_hash


def test_autobiographical_timeline_preserves_hash_and_exposes_review_material():
    from companion_daemon.world_v2.autobiographical_traces import (
        flat_autobiographical_trace_facts,
        format_autobiographical_trace_block,
    )
    from companion_daemon.world_v2.character_interior.inbound_source_closure import (
        _identity_source_material,
    )
    from companion_daemon.world_v2.companion_identity import (
        CompanionIdentityFrame,
        companion_identity_source_ref,
    )
    from companion_daemon.world_v2.present_prompt import identity_prose

    timeline = format_autobiographical_trace_block()
    assert timeline is not None
    facts = flat_autobiographical_trace_facts()
    assert len(facts) == 243
    assert len(timeline) <= 10_500
    assert "程屿" not in timeline and "错题steps" not in timeline
    assert "贯穿二十年的九条长线因果脉络" in timeline and "二十年分期鲜活记忆全集" in timeline
    assert "合成大西瓜" in timeline and "月偏食" in timeline and "草莓牛奶" in timeline
    assert "灭火器" in timeline and "虹猫蓝兔" in timeline and "电子词典" in timeline and "老花" in timeline

    base = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="geoff",
        stable_identity_facts=("2005年生，浙江嘉兴人",),
        background="父母在嘉兴老街开书店",
        daily_life=("周末常去旧书店淘书",),
        speech_frame="像平常熟人发消息一样自然接话",
    )
    enriched = base.model_copy(update={"autobiographical_timeline": timeline})

    assert companion_identity_source_ref(base, scope="stable_identity") == (
        companion_identity_source_ref(enriched, scope="stable_identity")
    )

    prose = identity_prose(enriched)
    idx_bg = prose.index("成长背景：")
    idx_timeline = prose.index("二十年自传体记忆长河")
    idx_daily = prose.index("周末常去旧书店淘书")
    idx_speech = prose.index("像平常熟人发消息一样自然接话")
    assert idx_bg < idx_timeline < idx_daily < idx_speech

    material = _identity_source_material(enriched, scope="stable_identity")
    assert material.get("autobiographical_timeline") == timeline


def test_expand_lived_story_hits_follows_multihop_bfs():
    from datetime import UTC, datetime
    from companion_daemon.world_v2.lived_story import expand_lived_story_hits
    from companion_daemon.world_v2.recall_index import (
        RecallCursor,
        RecallDocument,
        RecallHit,
        RecallQuery,
        RecallSourceBinding,
    )

    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    link1 = "lived-story-link:" + "1" * 64
    link2 = "lived-story-link:" + "2" * 64

    def make_doc(doc_id: str, rev: int, links: tuple[str, ...], text: str) -> RecallDocument:
        ref = f"event:test:{doc_id}"
        binding = RecallSourceBinding(
            source_kind="committed_event",
            authority_type="TestEvent",
            ref=ref,
            source_world_revision=rev,
            immutable_hash="a" * 64,
        )
        return RecallDocument(
            document_id=doc_id,
            memory_kind="episodic",
            source_item_ref=doc_id,
            source_slice="world_life",
            source_refs=(ref,),
            source_bindings=(binding,),
            source_world_revision=rev,
            text=text,
            actor_ref="agent:companion",
            subject_refs=("agent:companion",),
            link_refs=tuple(sorted(links)),
            occurred_from=now,
            privacy_class="personal",
        )

    doc_a = make_doc("doc_a_origin", 10, (link2,), "最初的源头往事")
    doc_b = make_doc("doc_b_middle", 20, (link1, link2), "中间的转折事件")
    doc_c = make_doc("doc_c_latest", 30, (link1,), "今天最新发生的事")

    hit_c = RecallHit(
        document=doc_c,
        match_channels=("lexical",),
        score_bp=10_000,
        lexical_score_bp=10_000,
        dense_score_bp=0,
        temporal_score_bp=0,
        structured_score_bp=0,
        accessibility_offset_bp=0,
    )
    query = RecallQuery(
        query_text="今天",
        cursor=RecallCursor(world_revision=30, deliberation_revision=30, ledger_sequence=30),
        actor_ref="agent:companion",
        subject_refs=("agent:companion",),
        viewer_privacy_ceiling="personal",
        at=now,
        limit=6,
        accessibility_seed="seed-1",
    )
    expanded = expand_lived_story_hits(
        hits=(hit_c,),
        eligible_rows=((doc_a, ()), (doc_b, ()), (doc_c, ())),
        query=query,
        index_version="world-v2-recall-index.hybrid.20",
    )
    ids = [item.document.document_id for item in expanded]
    assert ids == ["doc_c_latest", "doc_b_middle", "doc_a_origin"]


def test_align_identity_past_swap_and_auto_recall_bridge():
    import json
    from companion_daemon.world_v2.character_interior.inbound_author import (
        _infer_recall_request_from_unpinned_past_claims,
    )
    from companion_daemon.world_v2.deliberation import ModelInput, ModelRoute
    from companion_daemon.world_v2.expression_draft import (
        SourceRefAliasTable,
        _align_inbound_world_claim_scopes,
    )

    stable_ref = "identity-frame:sha256:" + "a" * 64
    req = ModelInput(
        call_id="call:swap-test",
        attempt_id="attempt:swap-test",
        route=ModelRoute(tier="flash", reason_code="test", router_version="1"),
        capsule_id="b" * 64,
        trigger_ref="event:obs:1",
        evaluated_world_revision=5,
        evaluated_deliberation_revision=2,
        evaluated_ledger_sequence=10,
        model_content_json=json.dumps({"slices": {}}, ensure_ascii=False),
    )

    swapped = _align_inbound_world_claim_scopes(
        {
            "world_claims": [
                {
                    "claim_text": "高二校刊社把莘莘学子印成辛辛学子",
                    "scope": "past_world",
                    "source_refs": [stable_ref],
                }
            ]
        },
        request=req,
        stable_identity_source_refs=frozenset({stable_ref}),
    )
    assert swapped["world_claims"][0]["scope"] == "stable_identity"

    unpinned_raw = json.dumps(
        {
            "meaning_of_this": "",
            "my_state": "想起高二校刊社那回自己扛错字",
            "world_claims": [
                {
                    "claim_text": "高二校刊社把莘莘学子印成辛辛学子",
                    "scope": "past_world",
                    "source_refs": ["prehistory-record:unretrieved-id"],
                }
            ],
            "messages": ["高中校刊社那次印错了字我也是自己闷头改完的。"],
        },
        ensure_ascii=False,
    )
    inferred = _infer_recall_request_from_unpinned_past_claims(
        unpinned_raw,
        request=req,
        stable_identity_source_refs=frozenset({stable_ref}),
        source_ref_aliases=SourceRefAliasTable(entries=(), canonical_refs=frozenset()),
    )
    assert inferred is not None
    recall_req, expr_draft = inferred
    assert "莘莘学子" in recall_req.query_text
    assert expr_draft["private_turn_state"]["inner_state_summary"] == "想起高二校刊社那回自己扛错字"


def test_strip_wire_scaffolding_and_identity_recency_and_recall_matching():
    from companion_daemon.world_v2.autobiographical_traces import format_autobiographical_trace_block
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
        strip_wire_scaffolding_from_materials,
    )
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
    from companion_daemon.world_v2.present_prompt import identity_prose
    from companion_daemon.world_v2.visible_recall_sources import _recall_view_in_shown

    timeline = format_autobiographical_trace_block()
    assert timeline is not None
    assert "——" not in timeline
    assert len(timeline) <= 10_500

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="geoff",
        stable_identity_facts=("2005年生，浙江嘉兴人",),
        background="父母在嘉兴老街开书店",
        daily_life=("周末常去旧书店淘书",),
        values=("真诚自在",),
        boundaries=("不编造未经历的事",),
        speech_frame="像平常熟人发消息一样自然接话",
        autobiographical_timeline=timeline,
    )
    prose = identity_prose(frame)
    assert (
        prose.index("成长背景：")
        < prose.index("二十年自传体记忆长河")
        < prose.index("\n价值：")
        < prose.index("\n边界：")
        < prose.index("\n说话：")
    )

    raw_prehistory_view = {
        "source_ref": "prehistory-record:celia-expanded-university-u01",
        "authority": "world_fact",
        "memory_kind": "episodic",
        "source_slice": "active_memory_candidates",
        "epistemic_scope": "character_prehistory",
        "subject_refs": ["agent:companion"],
        "privacy_class": "personal",
        "occurred_from": "2025-05-01T00:00:00+08:00",
        "prehistory": {"actor_ref": "agent:companion", "entities": [{"label": "沈知栀"}]},
        "text": (
            "[记录时段 2025-05-01T00:00:00+08:00 至 2025-05-31T23:59:59+08:00：该角色的经历或获知过程；其中转述往事的发生时间以正文为准。]\n"
            "[事件发生时间 2025-05-01T00:00:00+08:00 至 2025-05-31T23:59:59+08:00] "
            "第二次交换活动前，知栀答应确认几个人会不会来。"
        ),
    }
    pkt = {
        "inner_life_snapshot": {
            "materials": {
                "automatic_prefetch": {
                    "items": [
                        {
                            **raw_prehistory_view,
                            "shared_in_chat": False,
                            "counterpart_prior_knowledge": "never_mentioned_in_any_prior_chat",
                        }
                    ]
                },
                "memory_understandings": [
                    {
                        "source_ref": "s24",
                        "facet": "private_self",
                        "selected_at": "2026-11-17T06:10:00+08:00",
                        "scope": "role_authored_revisable_understanding_not_world_fact_or_current_emotion",
                        "freshness": "new_memories_pending_review",
                        "authority": "defeasible_interpretation",
                        "summary": "最近勤工助学排班总调，挺磨人的。",
                    },
                    {
                        "source_ref": "s29",
                        "facet": "private_self",
                        "selected_at": "2026-11-16T22:10:00+08:00",
                        "scope": "role_authored_revisable_understanding_not_world_fact_or_current_emotion",
                        "freshness": "new_memories_pending_review",
                        "authority": "defeasible_interpretation",
                        "summary": "最近勤工助学排班总调， 挺磨人的。",
                    },
                ],
                "recent_dialogue": {
                    "stable_turns": [
                        {"speaker": "counterpart", "text": "知栀你晚上吃饭没"}
                    ]
                },
            }
        }
    }
    compacted = compact_slim4_inbound_wire(pkt)
    mats = compacted["inner_life_snapshot"]["materials"]
    auto_item = mats["automatic_prefetch"]["items"][0]
    assert "prehistory" not in auto_item
    assert "authority" not in auto_item
    assert auto_item["text"] == "[2025-05] 第二次交换活动前，我答应确认几个人会不会来。"
    assert mats["recent_dialogue"]["stable_turns"][0]["text"] == "知栀你晚上吃饭没"

    mus = mats["memory_understandings"]
    assert len(mus) == 1
    assert mus[0]["source_ref"] == "s24"
    assert "scope" not in mus[0]
    assert "freshness" not in mus[0]

    assert _recall_view_in_shown(raw_prehistory_view, mats["automatic_prefetch"]["items"]) is True

    sr_mats = deepcopy(pkt["inner_life_snapshot"]["materials"])
    strip_wire_scaffolding_from_materials(
        sr_mats, ("automatic_prefetch", "memory_understandings")
    )
    assert len(sr_mats["memory_understandings"]) == 1
    assert "prehistory" not in sr_mats["automatic_prefetch"]["items"][0]


def test_planned_activities_and_biographical_context_do_not_renumber_stable_materials():
    def _build_pkt(logical_at: str, include_plan: bool) -> dict:
        mats: dict = {
            "stable_self": [{"text": "稳定身份", "source_ref": "event:character:" + "1" * 64}],
            "planned_activities": (
                [{"text": "临时打算", "source_ref": "event:plan:" + "2" * 64}]
                if include_plan
                else []
            ),
            "biographical_context": [
                {"age": 21, "logical_at": logical_at, "source_ref": "event:bio:" + "3" * 64}
            ],
            "relationship": {"stage": "friend", "source_ref": "event:rel:" + "4" * 64},
            "affect": [{"dimension": "warmth", "intensity_bp": 4597 if not include_plan else 4583}],
            "photos_i_shared": [{"about": "三花猫", "source_ref": "event:photo:" + "5" * 64}],
            "recent_self_experiences": {
                "items": [{"text": "昨晚在图书馆看书", "source_ref": "event:exp:" + "6" * 64}]
            },
            "moments_i_can_share": {
                "items": [{"candidate_id": "photo:" + "7" * 64, "source_ref": "event:alb:" + "7" * 64}]
            },
            "recent_dialogue": [{"text": "在干嘛", "source_ref": "event:dlg:" + "8" * 64}],
        }
        return {
            "inner_life_snapshot": {"cursor": {"ledger_sequence": 1}, "materials": mats},
            "current_trigger_message": {"text": "在干嘛"},
        }

    v1, _ = prepare_reference_view(cache_ordered_inbound_material(_build_pkt("2026-11-19T11:00:00Z", False)))
    v2, _ = prepare_reference_view(cache_ordered_inbound_material(_build_pkt("2026-11-19T11:05:00Z", True)))
    m1 = v1["inner_life_snapshot"]["materials"]
    m2 = v2["inner_life_snapshot"]["materials"]
    for key in ("relationship", "photos_i_shared", "recent_self_experiences", "moments_i_can_share"):
        assert m1[key] == m2[key], f"{key} was renumbered by volatile prefix key"
    w1 = json.dumps(_dialogue_tail(v1), ensure_ascii=False, separators=(",", ":"))
    w2 = json.dumps(_dialogue_tail(v2), ensure_ascii=False, separators=(",", ":"))
    prefix = os.path.commonprefix([w1, w2])
    assert "昨晚在图书馆看书" in prefix
    assert "三花猫" in prefix
    assert "临时打算" not in prefix


def test_step1_chinese_wire_projection_and_compact_identity_strip_json_bloat():
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )
    from companion_daemon.world_v2.character_interior.inbound_wire import _ExpressionDraftWire
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        companion_aliases=("知栀", "吱吱"),
        counterpart_name="geoff",
        stable_identity_facts=("沈知栀，浙江嘉兴人，华东师大中文系。",),
        shared_history_facts=("在 QQ 读书群相识。",),
        background="父母在嘉兴开小书店。",
        speech_frame="平时QQ聊天大白话。\n",
        autobiographical_timeline="二十年记忆底稿完整保留内容",
    )
    wire = _ExpressionDraftWire(model=object(), identity_frame=frame)
    full_id = wire._identity_instruction()
    compact_id = wire._identity_instruction(compact=True)
    assert "Private identity frame" in full_id
    assert "Private identity frame" not in compact_id
    assert "二十年记忆底稿完整保留内容" in compact_id
    assert "identity-frame:sha256:" in compact_id
    assert len(compact_id) < len(full_id)

    exp_ref = "occurrence:world-outlook:" + "a" * 64
    fact_ref = "fact:user:" + "b" * 64
    pkt = {
        "lived_evidence_scope": {"contract": "x", "instruction": "dup"},
        "context_reading": {"contract": "x", "rule": "dup"},
        "personal_action_evidence": {"results": [], "plans": [], "instruction": "dup"},
        "expression_capabilities": {
            "modalities": ["text", "sticker"],
            "sticker_options": [{"option_id": "qq-face:1", "label": "pout"}],
        },
        "expression_hard_boundaries": {
            "contract": "expression-hard-boundaries.present.2",
            "authority": "checked_after_expression",
            "source_ref_aliases": {"S10": exp_ref, "S11": fact_ref},
            "world_claim_source_refs": {"past_world": ["S10"], "counterpart_history": ["S11"]},
            "biographical_coordinate_authority": [
                {
                    "source_ref": "S15",
                    "scope": "current_world",
                    "field_path": "/academic_year",
                    "logical_at": "2026-11-20T10:00:00Z",
                    "value": 3,
                }
            ],
        },
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "materials": {
                "stable_self": [
                    {
                        "source_ref": "core:1",
                        "slow_evolving": {"trait_axes": [{"axis_code": "curiosity", "value_bp": 5000}]},
                    }
                ],
                "routine_background": {
                    "contract": "routine-background.1",
                    "daily_habits": [
                        {"starts_hour": 0, "ends_hour": 8, "title": "夜间休息", "location": "宿舍"}
                    ],
                },
                "recent_self_experiences": {
                    "availability": "available",
                    "items": [
                        {
                            "source_ref": exp_ref,
                            "settled_at": "2026-11-20T09:00:00Z",
                            "shared_in_chat": False,
                            "privacy_class": "personal",
                            "content": {
                                "world_consequence": {
                                    "contract": "world-consequence.2",
                                    "environment": {"text": "刚在图书馆三楼看完两章书。"},
                                }
                            },
                        }
                    ],
                },
                "relevant_facts": [
                    {
                        "source_ref": fact_ref,
                        "subject_ref": "user:geoff",
                        "occurred_age": "3个月前",
                        "confidence_bp": 9500,
                        "source_excerpt": "成都理工读软件工程",
                    }
                ],
                "moments_i_can_share": {
                    "available_count": 0,
                    "items": [
                        {
                            "candidate_id": "c1",
                            "hold_reason": "skipped",
                            "photo_in_hand": False,
                            "what_happened": "一长段不该塞进来的跳过候选",
                        }
                    ],
                },
                "recent_dialogue": {
                    "record_scope": "dup",
                    "per_turn_attention": {"dialogue:observation:" + "c" * 64: ["ack"]},
                    "stable_turns": [{"speaker": "counterpart", "text": "在干嘛"}],
                },
            },
        },
        "current_trigger_message": {
            "current_inner_moment": "刚下课回宿舍",
            "text": "在干嘛",
        },
    }
    compacted = compact_slim4_inbound_wire(pkt)
    assert "lived_evidence_scope" not in compacted
    assert "context_reading" not in compacted
    assert "personal_action_evidence" not in compacted
    assert compacted["expression_capabilities"]["sticker_options"] == {"qq-face:1": "pout"}
    assert compacted["expression_hard_boundaries"]["source_ref_aliases"] == {"S10": exp_ref, "S11": fact_ref}
    assert compacted["expression_hard_boundaries"]["biographical_coordinate_authority"]["S15"] == "/academic_year=3"
    mats = compacted["inner_life_snapshot"]["materials"]
    assert "stable_self" not in mats
    assert "夜间休息" in mats["routine_background"]
    assert any("[11-20 09:00]" in s and "未在聊天提过" in s for s in mats["recent_self_experiences"])
    assert any("[对方·3个月前]" in s and "成都理工" in s for s in mats["relevant_facts"])
    assert mats["moments_i_can_share"] == {"available_count": 0}
    assert "per_turn_attention" not in mats["recent_dialogue"]
    ref_view, bindings = prepare_reference_view(compacted)
    assert expand_reference_view(ref_view, bindings) == compacted


def test_conversation_prompt_drops_japanese_brackets_keeps_6d_weighing_and_decouples_temp():
    from companion_daemon.world_v2.character_interior.inbound_prompt import (
        conversation_atomic_slim_system_prompt,
    )
    from companion_daemon.world_v2.character_interior.production import (
        PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES,
        compose_production_character_interior,
    )
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame

    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀角色身份。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=False,
    )
    assert "「" not in prompt
    assert "」" not in prompt
    assert "详略随境" in prompt
    assert "prehistory_story_clusters" in prompt

    class _StubDeepSeek:
        provider = "deepseek"
        model = "deepseek-chat"
        model_version = "deepseek-chat"
        supports_required_tool_choice = False

        async def complete(self, *args, **kwargs):
            return "{}"

    interior = compose_production_character_interior(
        flash_model=_StubDeepSeek(),
        thinking_model=None,
        source_closure_model=None,
        report_relative_source_closure_model=None,
        source_closure_reselection_lane=None,
        expression_episode_observer_model=None,
        flash_model_id="deepseek-chat",
        thinking_model_id=None,
        expression_capabilities=PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES,
        identity_frame=CompanionIdentityFrame(
            companion_name="沈知栀",
            counterpart_name="geoff",
            personality_frame="普通大学女生。",
        ),
        character_temperature=1.2,
    )
    inbound_faculty = next(
        f for f in interior._registry._faculties.values() if hasattr(f, "_author")
    )
    role_faculty = interior._registry._faculties[interior._registry._primary_name]
    assert inbound_faculty._author._temperature == 1.2
    assert role_faculty._temperature == 1.05
    assert role_faculty._temperature_for_purpose("proactive_contact") == 1.05
    assert role_faculty._temperature_for_purpose("memory_consolidation") == 0.75
    assert role_faculty._temperature_for_purpose("private_impression_reflection") == 0.75




