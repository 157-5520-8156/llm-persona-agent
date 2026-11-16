"""Direct text is explicitly unreviewed, source-bound, replayable, and not a Fact."""
import json
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest

from companion_daemon.llm import DeepSeekChatModel
from companion_daemon.world_v2.character_interior.production import compose_production_character_interior
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.production_turn_application import build_sqlite_world_v2_turn_application
from companion_daemon.world_v2.proposal_audit_schemas import RecordedModelResultAudit
from companion_daemon.world_v2.proposal_envelope import validate_proposal_envelope
from companion_daemon.world_v2.visible_independent_review_configuration import GroundedVisibleReviewer
from companion_daemon.world_v2.visible_review_evidence_storage import read_review_evidence
from companion_daemon.world_v2.visible_source_runtime import verify_recorded_candidate, verify_evidence, result_recall_audits
from companion_daemon.world_v2.ordinary_text_observation import EVIDENCE, eligible_text
from companion_daemon.world_v2.text_shadow_observer import TextShadowObserver
from test_production_turn_application import NOW, _config, _DeliveredTransport, _Identities, _Router
from test_whole_candidate_author import _decision, _inbound
from test_world_stimulus_life_intent import _http_result


class ObserverModel:
    def __init__(self, fail=False):
        self.calls = 0
        self.requests = []
        self.fail = fail

    async def complete_json_with_usage(self, **kwargs):
        self.calls += 1
        self.requests.append(kwargs)
        if self.fail:
            raise RuntimeError('observer unavailable')
        return json.dumps({'severity':'major','findings':[{'quote':'冰岛','reason':'没有此经历来源'}]}, ensure_ascii=False), {}


@pytest.mark.asyncio
@pytest.mark.parametrize('observer_failure', [False, True])
async def test_unreviewed_text_delivers_once_observer_is_non_authoritative_and_replays(tmp_path, monkeypatch, observer_failure):
    monkeypatch.setenv('COMPANION_DISABLE_DEBUG_USAGE_LEDGER', '1')
    path = tmp_path/'world.sqlite'
    calls = []
    async def reply(request):
        body = json.loads(request.content)
        calls.append(body)
        assert json.loads(body['messages'][1]['content'])['context_reading']['history_coverage'] == 'partial'
        assert body['tool_choice']['function']['name'].startswith('character_inbound_')
        value = _decision()
        # Deliberately unsupported speech proves this new receipt does NOT
        # assert a semantic pass, nor mint an Experience/Fact from a reply.
        value['expression_draft']['beats'] = [{'modality':'text','text':'我昨天在冰岛见到了一头北极熊。'}]
        return _http_result(body, {'result':value})
    model = DeepSeekChatModel('offline', 'https://fixture.invalid', 'deepseek-flash',
                             thinking_enabled=False, transport=httpx.MockTransport(reply))
    observation_model = ObserverModel(observer_failure)
    observer = TextShadowObserver(database=path, world_id=_config().world_id, model=observation_model, sample_every=1)
    capabilities = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(update={'private_turn_state_mode':'required'})
    interior = compose_production_character_interior(
        flash_model=model, thinking_model=None, source_closure_model=None, report_relative_source_closure_model=None,
        source_closure_reselection_lane=None, expression_episode_observer_model=None,
        flash_model_id=model.model, thinking_model_id=None, expression_capabilities=capabilities,
        identity_frame=CompanionIdentityFrame(companion_name='小满',counterpart_name='用户'),
        whole_candidate_mode=True, visible_source_review_model=GroundedVisibleReviewer(source_model=observation_model),
        atomic_tool_envelope_version='3', visible_source_review_version='25',
        ordinary_text_review_mode='sampled', text_shadow_observer=observer,
    )
    transport = _DeliveredTransport()
    app = build_sqlite_world_v2_turn_application(path=path,
        config=replace(_config(), expression_capabilities=capabilities, visible_source_review_required=True,
                       expression_episode_mode='off', character_memory_enabled=False),
        identities=_Identities(), router=_Router(), character_interior=interior, transport=transport, now=NOW)
    try:
        before = app.export_replay_evidence().projection
        assert (await app.respond(_inbound())).status == 'action_authorized'
        assert len(calls) == 1 and observation_model.calls == 0
        assert not await observer.observe_once()  # Undelivered candidates never reviewed.
        assert (await app.drain_actions_once()).status == 'settled'
        sent = app.export_replay_evidence().projection
        assert sent.facts == before.facts and sent.experiences == before.experiences
        assert await observer.observe_once()
        assert observation_model.calls == 1
        from companion_daemon.world_v2.shared_string_view import unpack_shared_strings
        observed_packet = json.loads(observation_model.requests[0]['messages'][1]['content'])
        assert observed_packet['sent_beats'] == ['我昨天在冰岛见到了一头北极熊。']
        assert isinstance(unpack_shared_strings(observed_packet['pinned_sources']), list)
        assert not await observer.observe_once()
        after = app.export_replay_evidence().projection
        assert after.semantic_hash == sent.semantic_hash
        assert len(transport.bodies) == 1
        assert observer.health_snapshot()['counts'] == ({'failed':1} if observer_failure else {'observed':1})
        parent = next(RecordedModelResultAudit.model_validate_json(r.audit_json) for r in after.model_result_audits
                      if RecordedModelResultAudit.model_validate_json(r.audit_json).visible_source_review_json is not None)
        evidence = read_review_evidence(parent.visible_source_review_json)
        assert evidence['contract'] == EVIDENCE and evidence['semantic_review'] == 'not_performed'
        candidate = next(a for a in after.proposal_audits if a.model_call_id == parent.model_call_id)
        assert verify_recorded_candidate(audit=candidate,model_result_audits=after.model_result_audits)
        proposal = validate_proposal_envelope(json.loads(candidate.proposal_json))
        assert eligible_text(proposal)
        for field in ['candidate_hash','author_request_hash','source_table_hash','recall_audits']:
            bad = deepcopy(evidence)
            bad[field] = [{'fabricated_trace': True}] if field == 'recall_audits' else 'f'*64
            with pytest.raises(ValueError):
                verify_evidence(raw=json.dumps(bad,ensure_ascii=False,sort_keys=True,separators=(',',':')),
                    proposal=proposal, requirement=evidence['requirement_json'],author_call=parent.model_call_id,
                    author_request_hash=parent.request_hash,subcalls=(),recall_audits=result_recall_audits(parent))
        assert app._ledger.rebuild().semantic_hash == after.semantic_hash
        changed = proposal.model_copy(update={'action_intents':tuple(a.model_copy(update={'kind':'image'})for a in proposal.action_intents)})
        assert not eligible_text(changed)
        for kind in ('fact_transition', 'experience_transition', 'memory_candidate_transition', 'activity_transition'):
            injected = proposal.proposed_changes[0].model_copy(update={'kind':kind})
            assert not eligible_text(proposal.model_copy(update={
                'proposed_changes': (*proposal.proposed_changes, injected),
            }))

    finally:
        await observer.aclose()
        await app.aclose()
        await model.aclose()


@pytest.mark.asyncio
async def test_observation_daily_admission_is_shared_and_effect_once(tmp_path):
    import time
    first = TextShadowObserver(database=tmp_path/'world.sqlite', world_id='test', model=ObserverModel(), daily_limit=1)
    second = TextShadowObserver(database=tmp_path/'world.sqlite', world_id='test', model=ObserverModel(), daily_limit=1)
    try:
        first._connection.executemany('INSERT INTO text_observations VALUES (?,?,?,?,?,NULL,NULL,NULL,NULL,NULL)',
                                      [('a','test','plan:a','pending',time.time()),('b','test','plan:b','pending',time.time())])
        first._connection.commit()
        today = time.time()-60
        assert first._claim('a', today)
        assert not second._claim('a', today)
        assert not second._claim('b', today)
        assert first.health_snapshot()['counts'] == {'pending':1,'running':1}
    finally:
        await first.aclose()
        await second.aclose()


@pytest.mark.asyncio
async def test_verify_evidence_accepts_pre_phase11_dialogue_omission_and_rejects_injected_omission(
    tmp_path, monkeypatch,
) -> None:
    from copy import deepcopy
    from dataclasses import replace
    import json

    import httpx
    from world_v2_application import (
        build_sqlite_world_v2_test_application,
        compose_fixture_character_interior,
    )

    from companion_daemon.llm import DeepSeekChatModel, provider_invocation_request_hash
    from companion_daemon.world_v2.character_interior.inbound_author import _InboundCharacterAuthor
    from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
    from companion_daemon.world_v2.model_facing_context import compact_model_facing_context
    from companion_daemon.world_v2.ordinary_text_observation import (
        digest,
        prepare_evidence,
        verify_evidence,
    )
    from companion_daemon.world_v2.proposal_audit_schemas import RecordedModelResultAudit
    from companion_daemon.world_v2.proposal_envelope import DecisionProposal
    from companion_daemon.world_v2.recall_audit import CharacterRecallRequest
    from companion_daemon.world_v2.recall_index import (
        FeatureHashRecallEmbedding,
        InMemoryRecallIndex,
        RecallCursor,
        RecallDocument,
        RecallSourceBinding,
    )
    from companion_daemon.world_v2.recall_model_reading import interior_recall_item
    from companion_daemon.world_v2.recall_runtime import RecallCoordinator, verify_trusted_recall_trace
    from companion_daemon.world_v2.schema_core import canonicalize_json_value
    from companion_daemon.world_v2.visible_recall_sources import supplement_recalled_sources
    from companion_daemon.world_v2.visible_source_author_request import (
        prepare_visible_source_author_request,
    )
    from companion_daemon.world_v2.visible_source_runtime import requirement_table
    from test_production_turn_application import (
        NOW,
        _config,
        _DeliveredTransport,
        _Identities,
        _Router,
    )
    from test_whole_candidate_author import _AtomicHTTP, _inbound

    monkeypatch.setenv("COMPANION_DISABLE_DEBUG_USAGE_LEDGER", "1")
    author_model = DeepSeekChatModel(
        "offline-fixture",
        "https://fixture.invalid",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(_AtomicHTTP()),
    )
    capabilities = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(
        update={"private_turn_state_mode": "required"},
    )
    author = _InboundCharacterAuthor(
        flash_model=author_model,
        expression_capabilities=capabilities,
        require_explicit_authored_decision_fields=True,
        whole_candidate_mode=True,
        visible_source_review_version="25",
        ordinary_text_review_mode="sampled",
        visible_source_review_model=GroundedVisibleReviewer(source_model=author_model),
    )
    app = build_sqlite_world_v2_test_application(
        path=tmp_path / "world.sqlite",
        config=replace(
            _config(),
            expression_capabilities=capabilities,
            expression_episode_mode="off",
            visible_source_review_required=True,
        ),
        identities=_Identities(),
        router=_Router(),
        character_interior=compose_fixture_character_interior(inbound_author=author),
        transport=_DeliveredTransport(),
        now=NOW,
    )
    try:
        outcome = await app.respond(_inbound())
        assert outcome.status == "action_authorized"
        projection = app.export_replay_evidence().projection
        parent = next(
            audit
            for row in projection.model_result_audits
            if (audit := RecordedModelResultAudit.model_validate_json(row.audit_json))
            .visible_source_review_json
            is not None
        )
        proposal_audit = next(
            row
            for row in projection.proposal_audits
            if row.model_call_id == parent.model_call_id
        )
        proposal = DecisionProposal.model_validate_json(proposal_audit.proposal_json)
        base_evidence = json.loads(parent.visible_source_review_json)
        requirement = base_evidence["requirement_json"]
        table_req = requirement_table(requirement)
        req_dict = table_req.as_dict()
        pin = req_dict["pin"]
        subjects = req_dict["subjects"]

        cursor = RecallCursor(
            world_revision=pin["world_revision"],
            deliberation_revision=pin["deliberation_revision"],
            ledger_sequence=pin["ledger_sequence"],
        )
        dialogue_doc = RecallDocument(
            document_id="doc:dialogue:obs:1",
            memory_kind="episodic",
            source_item_ref="dialogue-episode:dialogue:obs:1",
            source_slice="recent_dialogue",
            source_refs=("event:observation:1",),
            source_bindings=(
                RecallSourceBinding(
                    source_kind="committed_event",
                    authority_type="ObservationRecorded",
                    ref="event:observation:1",
                    source_world_revision=1,
                    immutable_hash="1" * 64,
                ),
            ),
            source_world_revision=1,
            text="一段聊天：\n他：昨晚去看了夜景",
            actor_ref=subjects["companion_actor_ref"],
            subject_refs=tuple(sorted({subjects["companion_actor_ref"], subjects["counterpart_actor_ref"]})),
            occurred_from=NOW,
            occurred_to=NOW,
            privacy_class="private",
            authority="dialogue_record",
            epistemic_scope="counterpart_report_only",
        )
        index = InMemoryRecallIndex(
            embedding=FeatureHashRecallEmbedding(),
            policy_version="world-v2-recall-index.hybrid.20",
        )
        index.rebuild(cursor=cursor, documents=(dialogue_doc,))
        coordinator = RecallCoordinator.from_built_index(
            index=index,
            cursor=cursor,
            actor_ref=subjects["companion_actor_ref"],
            subject_refs=(subjects["companion_actor_ref"], subjects["counterpart_actor_ref"]),
            logical_time=NOW,
            trigger_ref=pin["trigger_ref"],
        )
        try:
            trace = coordinator.prefetch(
                expected_cursor=cursor,
                query_text="夜景",
                trigger_ref=pin["trigger_ref"],
                accessibility_seed="legacy-dialogue-test",
                limit=4,
            )
            audit = verify_trusted_recall_trace(trace)
        finally:
            coordinator.close()

        reading = interior_recall_item(dialogue_doc, index_version=audit.index_version)
        card = json.loads(
            compact_model_facing_context(
                json.dumps(
                    canonicalize_json_value(
                        {
                            "slices": {},
                            "inner_life_snapshot": {"materials": {"reading": reading}},
                        }
                    ),
                    ensure_ascii=False,
                )
            )
        )["inner_life_snapshot"]["materials"]["reading"]

        orig_req = json.loads(base_evidence["author_request_json"])
        orig_user = json.loads(orig_req["messages"][1]["content"])

        def _pin_author(user_payload: dict[str, object]) -> tuple[str, str]:
            messages = [
                {"role": "system", "content": "fixture system prompt"},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ]
            req_hash = provider_invocation_request_hash(
                messages=messages,
                temperature=1.0,
                tools=None,
                tool_choice=None,
                identity_extras=None,
            )
            req_json = prepare_visible_source_author_request(
                messages=messages,
                temperature=1.0,
                tools=None,
                tool_choice=None,
                identity_extras=None,
                expected_request_hash=req_hash,
            )
            return req_json, req_hash

        # 1. Pre-Phase-11 historical payload: dialogue-episode hit appears only in
        # automatic_prefetch without Phase 11 recall_injected in slices.recent_dialogue.
        legacy_user = {
            "expression_hard_boundaries": orig_user["expression_hard_boundaries"],
            "slices": {"recent_dialogue": {"availability": "available", "items": []}},
            "inner_life_snapshot": {"materials": {"automatic_prefetch": {"items": [card]}}},
        }
        legacy_author_json, legacy_author_hash = _pin_author(legacy_user)
        legacy_table, legacy_used = supplement_recalled_sources(
            table=table_req,
            audits=(audit,),
            author_request_json=legacy_author_json,
            include_dialogue=False,
        )
        current_table, current_used = supplement_recalled_sources(
            table=table_req,
            audits=(audit,),
            author_request_json=legacy_author_json,
        )
        assert digest(legacy_table.as_dict()) != digest(current_table.as_dict())

        legacy_ev = prepare_evidence(
            requirement=requirement,
            author_request_json=legacy_author_json,
            author_call=parent.model_call_id,
            author_request_hash=legacy_author_hash,
            proposal=proposal,
            table=legacy_table,
            audits=legacy_used,
        )
        receipt = verify_evidence(
            value=legacy_ev,
            requirement=requirement,
            proposal=proposal,
            author_call=parent.model_call_id,
            author_request_hash=legacy_author_hash,
            recall_audits=(audit,),
        )
        assert receipt.receipt_hash

        # 2. Fail closed when the author request DOES have Phase 11 injected
        # dialogue in slices.recent_dialogue but evidence tries to omit dialogue.
        injected_user = deepcopy(legacy_user)
        injected_user["slices"]["recent_dialogue"]["items"].append(
            {
                "source_ref": "dialogue-episode:dialogue:obs:1",
                "privacy_class": "private",
                "recall_injected": True,
                "value": {"speaker": "counterpart", "text": "昨晚去看了夜景"},
            }
        )
        injected_author_json, injected_author_hash = _pin_author(injected_user)
        bad_injected_legacy = prepare_evidence(
            requirement=requirement,
            author_request_json=injected_author_json,
            author_call=parent.model_call_id,
            author_request_hash=injected_author_hash,
            proposal=proposal,
            table=legacy_table,
            audits=legacy_used,
        )
        with pytest.raises(ValueError, match="ordinary text provenance differs"):
            verify_evidence(
                value=bad_injected_legacy,
                requirement=requirement,
                proposal=proposal,
                author_call=parent.model_call_id,
                author_request_hash=injected_author_hash,
                recall_audits=(audit,),
            )

        # 3. Current Phase 11 evidence with injected dialogue and full table verifies cleanly.
        current_ev = prepare_evidence(
            requirement=requirement,
            author_request_json=injected_author_json,
            author_call=parent.model_call_id,
            author_request_hash=injected_author_hash,
            proposal=proposal,
            table=current_table,
            audits=current_used,
        )
        assert verify_evidence(
            value=current_ev,
            requirement=requirement,
            proposal=proposal,
            author_call=parent.model_call_id,
            author_request_hash=injected_author_hash,
            recall_audits=(audit,),
        ).receipt_hash
    finally:
        app.close()
        await author_model.aclose()
