from copy import deepcopy
import json
from companion_daemon.world_v2.character_interior.inbound_context_window import bounded_inbound_context
from companion_daemon.world_v2.character_interior.inbound_tool_contract import expand_atomic_slim_payload
from companion_daemon.world_v2.recall_audit import CharacterRecallRequest
from companion_daemon.world_v2.shared_string_view import pack_shared_strings
def test_window_retains_current_state_facts_counterpart_and_selected_recall():
    dialogue = [{'speaker': speaker, 'text': f'{speaker}:{i}', 'dialogue_id': str(i)}
                for i in range(8) for speaker in ('counterpart','companion')]
    materials = {
        'recent_dialogue': {'stable_turns': dialogue, 'volatile_last_turn': {'speaker':'counterpart','text':'now'}},
        'appraisals': {'columns':['ref','since','readings'], 'stable_rows': [
            [str(i),f'2026-09-{i+1:02d}T10:00:00Z',['own interpretation']] for i in range(8)]},
        'affect': {'stable_entries': [{'episode_id':'old-active','status':'active','components':[
            {'component_id':'anger:1','dimension':'anger','intensity_bp':5000,'appraisal_refs':['proof']}]}]},
        'relationship': [{'stage':'friend'}], 'unresolved':[{'text':'an old unfinished promise'}],
        'relevant_facts':[{'text':'Friday at three','subject_ref':'counterpart'}],
        'selected_recall':{'items':[{'text':'an older memory'}]},
        'private_impressions':[{'reflection_summary':'an uncertain belief'}],
        'moments_i_can_share':{'candidates':['photo:1']},
    }
    original={'inner_life_snapshot': {'materials':materials}, 'expression_hard_boundaries':{'sources':['a','b']}}
    before=deepcopy(original)
    after=bounded_inbound_context(original)
    assert original==before
    current=after['inner_life_snapshot']['materials']
    for key in ('relationship','unresolved','relevant_facts','selected_recall','private_impressions','moments_i_can_share'):
        assert current[key]==materials[key]
    assert after['expression_hard_boundaries']==original['expression_hard_boundaries']
    assert [r for r in current['recent_dialogue']['stable_turns']if r['speaker']=='counterpart']==[r for r in dialogue if r['speaker']=='counterpart']
    assert len([r for r in current['recent_dialogue']['stable_turns']if r['speaker']=='companion'])==2
    assert current['appraisals']['stable_rows']==materials['appraisals']['stable_rows'][-4:]
    assert current['affect']['stable_entries'][0]['components'][0]=={
        'component_id':'anger:1','dimension':'anger','intensity_bp':5000}
    assert after['context_window']['omitted']=={'older_companion_utterances':6,'older_appraisal_narratives':4}
    packed=deepcopy(original)
    packed['inner_life_snapshot']['materials']=pack_shared_strings(materials)
    assert bounded_inbound_context(packed)==after
def test_slim_recall_canonicalizes_set_order_without_changing_members_or_other_fields():
    value={'private_turn_state':{'inner_state_summary':'想找找','attended_source_refs':[]},
        'recall_request':{'query_text':'往事','memory_kinds':['semantic','episodic','semantic'],
                          'link_refs':['z','a','z'],'include_historical':True,'limit':3}}
    raw=json.dumps(value)
    before=deepcopy(value)
    expanded=expand_atomic_slim_payload({'result_kind':'recall','payload_json':raw},recall_allowed=True)
    parsed=CharacterRecallRequest.model_validate_json(json.dumps(expanded['recall_request']))
    assert parsed.memory_kinds==('episodic','semantic') and parsed.link_refs==('a','z')
    assert parsed.query_text=='往事' and parsed.include_historical and parsed.limit==3
    assert value==before and expanded['private_turn_state']==before['private_turn_state']
def test_slim_normalization_never_drops_an_unknown_filter_member():
    import pytest
    value={'private_turn_state':{'inner_state_summary':'想找找'},
           'recall_request':{'query_text':'q','memory_kinds':['semantic','unknown_kind']}}
    expanded=expand_atomic_slim_payload({'result_kind':'recall','payload_json':json.dumps(value)},recall_allowed=True)
    with pytest.raises(ValueError):
        CharacterRecallRequest.model_validate_json(json.dumps(expanded['recall_request']))
def test_bounded_correction_keeps_the_initial_prefix_and_original_feedback():
    packet={'inner_life_snapshot':{'materials':{}},'current_trigger_message':{'text':'now'}}
    first=bounded_inbound_context(packet)
    feedback={'failure_detail':'exact previous bytes', 'reference':'@r:0'}
    second=bounded_inbound_context({**packet,'role_result_correction':feedback})
    assert list(second)[-1]=='role_result_correction'
    assert second.pop('role_result_correction')==feedback
    assert first==second
def test_compact_appraisals_orders_by_accepted_at_not_sha256_source_ref():
    from companion_daemon.world_v2.character_interior.appraisal_model_view import (
        compact_appraisals_for_model_view,
    )
    from companion_daemon.world_v2.present_prompt import cache_stable_appraisals
    raw_appraisals = [
        {
            "source_ref": "appraisal:compiled:028d606e5",
            "confidence_bp": 8000,
            "accepted_at": "2026-10-28T17:34:42+00:00",
            "expires_at": "2026-10-30T17:34:42+00:00",
            "hypotheses": [{"meaning": "快一点半了，说好要睡的人还赖着"}],
        },
        {
            "source_ref": "appraisal:compiled:3e0a129d1",
            "confidence_bp": 8500,
            "accepted_at": "2026-10-29T12:12:25+00:00",
            "expires_at": "2026-10-31T12:12:25+00:00",
            "hypotheses": [{"meaning": "他承认今天早十的课翘了去睡大觉"}],
        },
        {
            "source_ref": "appraisal:compiled:ff0c15f26",
            "confidence_bp": 8000,
            "accepted_at": "2026-10-29T12:03:37+00:00",
            "expires_at": "2026-10-31T12:03:37+00:00",
            "hypotheses": [{"meaning": "他甩个表情包接梗，不是真交代昨晚几点睡"}],
        },
    ]
    compacted = compact_appraisals_for_model_view(raw_appraisals, logical_time=None)
    split = cache_stable_appraisals(compacted)
    assert [row[0] for row in split["stable_rows"]] == [
        "appraisal:compiled:028d606e5",
        "appraisal:compiled:ff0c15f26",
    ]
    assert split["volatile_last_row"][0] == "appraisal:compiled:3e0a129d1"
def test_bounded_inbound_context_omits_recent_authored_signals_dogma_from_relationship():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "relationship": [
                    {
                        "stage": "close_friend",
                        "recent_authored_signals": [
                            {"signal_code": "最新一条心意读法", "rationale_code": "r1", "confidence_bp": 8000},
                            {"signal_code": "上一轮重复的拿乔读法", "rationale_code": "r2", "confidence_bp": 8000},
                        ],
                    }
                ]
            }
        }
    }
    after = bounded_inbound_context(packet)
    assert "recent_authored_signals" not in after["inner_life_snapshot"]["materials"]["relationship"][0]
def test_bounded_inbound_context_builds_citable_memory_shortcuts():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "prehistory-story:jiaxing-dumplings",
                            "text": "小时候在嘉兴过年跟妈妈一起包饺子，把硬币包进了破皮的那只里",
                        }
                    ]
                },
                "relevant_facts": [
                    {
                        "source_ref": "fact:geoff-major",
                        "source_excerpt": "我在成都理工读软件工程，开学大四",
                    }
                ],
            }
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S12": "prehistory-story:jiaxing-dumplings",
                "S04": "fact:geoff-major",
            },
            "world_claim_source_refs": {
                "past_world": ["S12"],
                "shared_history": ["S04"],
            },
        },
    }
    after = bounded_inbound_context(packet)
    assert after["context_window"]["citable_memory_shortcuts"] == [
        {
            "alias": "S12",
            "scopes": ["past_world"],
            "slice": "automatic_prefetch",
            "preview": "小时候在嘉兴过年跟妈妈一起包饺子，把硬币包进了破皮的那只里",
        },
        {
            "alias": "S04",
            "scopes": ["shared_history"],
            "slice": "relevant_facts",
            "preview": "我在成都理工读软件工程，开学大四",
        },
    ]
def test_citable_memory_shortcuts_indexes_perception_and_biographical_coordinates():
    from companion_daemon.world_v2.present_prompt import compile_slim_consider_payload
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "perception": [
                    {
                        "influence_id": "life-influence:external-perception:dance-clip",
                        "title": "【阿初】祈月舞",
                        "summary": "收束动作很稳，手腕转得干净",
                    }
                ],
            }
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S05": "life-influence:external-perception:dance-clip",
                "S09": "biography-coordinate:sha256:essay-closed",
            },
            "world_claim_source_refs": {
                "current_world": ["S05", "S09"],
                "past_world": ["S05"],
            },
            "biographical_coordinate_authority": [
                {
                    "source_ref": "S09",
                    "scope": "current_world",
                    "field_path": "/settled_biographical_coordinates/biography:essay_team_invite_open",
                    "value": {
                        "summary": "合写组队邀请已关闭：范予安在今晚七点半等待无果后以个人名义单独提交了征文报名",
                    },
                }
            ],
        },
    }
    after = bounded_inbound_context(packet)
    assert after["context_window"]["citable_memory_shortcuts"] == [
        {
            "alias": "S05",
            "scopes": ["current_world", "past_world"],
            "slice": "perception",
            "preview": "【阿初】祈月舞 — 收束动作很稳，手腕转得干净",
        },
        {
            "alias": "S09",
            "scopes": ["current_world"],
            "slice": "biographical_context",
            "preview": "合写组队邀请已关闭：范予安在今晚七点半等待无果后以个人名义单独提交了征文报名",
        },
    ]
    compiled = compile_slim_consider_payload(
        {
            "meaning_of_this": "他问我征文合写那事最后定了没",
            "my_state": "被问到有点别扭，如实告诉他黄了",
            "messages": ["征文那事啊 黄了"],
            "world_claims": [
                {
                    "claim_text": "合写组队邀请已关闭，范予安以个人名义单独提交了报名",
                    "scope": "current_world",
                    "source_ref": "S09",
                }
            ],
        }
    )
    assert compiled is not None
    assert compiled["expression_draft"]["world_claims"] == [
        {
            "claim_text": "合写组队邀请已关闭，范予安以个人名义单独提交了报名",
            "scope": "current_world",
            "source_refs": ["S09"],
        }
    ]
def test_citable_memory_shortcuts_marks_explicitly_unshared_private_topics():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "biographical_context": [
                    {
                        "settled_biographical_coordinates": [
                            {
                                "coordinate_ref": "biography:essay_team_invite_open",
                                "summary": "合写组队邀请已关闭：范予安在今晚七点半等待无果后以个人名义单独提交了征文报名",
                                "shared_in_chat": False,
                            },
                            {
                                "coordinate_ref": "biography:eval_queue_remedy_channel_open",
                                "summary": "柜台核验部分受理：综测材料有一页复印件页码标注与目录不符",
                            },
                        ]
                    }
                ],
            }
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S09": "biography-coordinate:sha256:essay-closed",
                "S10": "biography-coordinate:sha256:eval-remedy",
            },
            "world_claim_source_refs": {
                "current_world": ["S09", "S10"],
            },
            "biographical_coordinate_authority": [
                {
                    "source_ref": "S09",
                    "scope": "current_world",
                    "field_path": "/settled_biographical_coordinates/biography:essay_team_invite_open",
                    "value": {
                        "summary": "合写组队邀请已关闭：范予安在今晚七点半等待无果后以个人名义单独提交了征文报名",
                        "shared_in_chat": False,
                    },
                },
                {
                    "source_ref": "S10",
                    "scope": "current_world",
                    "field_path": "/settled_biographical_coordinates/biography:eval_queue_remedy_channel_open",
                    "value": {
                        "summary": "柜台核验部分受理：综测材料有一页复印件页码标注与目录不符",
                    },
                },
            ],
        },
    }
    after = bounded_inbound_context(packet)
    shortcuts = after["context_window"]["citable_memory_shortcuts"]
    assert shortcuts[0]["alias"] == "S09" and shortcuts[0].get("shared_in_chat") is False
    assert shortcuts[1]["alias"] == "S10" and "shared_in_chat" not in shortcuts[1]
def test_bounded_inbound_context_restores_dropped_companion_utterance_text_in_conversation_entries():
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    packet = {
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "cursor": {"logical_time": "2026-10-31T01:05:00Z"},
            "materials": {
                "conversation": [
                    "我（10 分钟前）：今天周六 旧书市场开市 我有点想去逛逛",
                    "他（4 分钟前）：去看看咯，难得有这种东西看",
                    "我（1 分钟前）：文学摊那车特价书还摆着",
                    "我（2 分钟前）：你要去就自己找过来",
                ],
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "今天周六 旧书市场开市 我有点想去逛逛",
                            "dialogue_id": "utterance-1",
                            "occurred_at": "2026-10-31T00:55:00Z",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "去看看咯，难得有这种东西看",
                            "dialogue_id": "utterance-2",
                            "occurred_at": "2026-10-31T01:01:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "文学摊那车特价书还摆着",
                            "dialogue_id": "utterance-3",
                            "occurred_at": "2026-10-31T01:04:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "你要去就自己找过来",
                            "dialogue_id": "utterance-4",
                            "occurred_at": "2026-10-31T01:03:00Z",
                        },
                    ],
                },
            },
        }
    }
    first_pass = present_context_evidence(packet)
    assert first_pass["inner_life_snapshot"]["materials"]["conversation"]["entries"][0] == {
        "source_ref": "utterance-1",
        "display_prefix": "我（10 分钟前）：",
    }
    bounded = bounded_inbound_context(first_pass)
    entries = bounded["inner_life_snapshot"]["materials"]["conversation"]["entries"]
    assert entries[0] == {"line": "我（10 分钟前）：今天周六 旧书市场开市 我有点想去逛逛"}
    assert entries[1] == {
        "source_ref": "utterance-2",
        "line": "他（4 分钟前）：去看看咯，难得有这种东西看",
    }
    assert entries[2] == {
        "source_ref": "utterance-3",
        "line": "我（1 分钟前）：文学摊那车特价书还摆着",
    }
    assert entries[3] == {
        "source_ref": "utterance-4",
        "line": "我（2 分钟前）：你要去就自己找过来",
    }
def test_bounded_inbound_context_omits_superseded_chat_appraisals_while_keeping_life_appraisals():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "太御了我吱吱",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-10-31T05:14:13Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "counterpart",
                            "text": "你拍张照给我不就是在等我夸嘛",
                            "dialogue_id": "d2",
                            "occurred_at": "2026-10-31T05:14:43Z",
                            "continuity_reasons": ["recent"],
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "书和你摆在一起当然是你更吸引我啦",
                        "dialogue_id": "d3",
                        "occurred_at": "2026-10-31T05:18:44Z",
                        "continuity_reasons": ["current_turn"],
                    },
                },
                "appraisals": {
                    "columns": ["ref", "conf", "since", "until", "readings", "excerpts"],
                    "stable_rows": [
                        [
                            "appraisal:npc-zhou",
                            6800,
                            "2026-10-31T02:15:04Z",
                            "2026-11-02T04:00:00Z",
                            [["周雨微这是把我划进待确认名单来施压", "npc", "partly_controllable", "moderate"]],
                            [],
                        ],
                        [
                            "appraisal:stale-wait",
                            7200,
                            "2026-10-31T05:04:02Z",
                            "2026-10-31T15:00:00Z",
                            [["他大概在吃饭或午休，没刷到我的结算报告", "user", "partly_controllable", "low"]],
                            [],
                        ],
                        [
                            "appraisal:stale-d1",
                            5000,
                            "2026-10-31T05:14:13Z",
                            "2026-11-02T05:14:13Z",
                            [["他看见我那张自拍，冒出来一句太御了我吱吱", "unknown", "partly_controllable", "moderate"]],
                            ["太御了我吱吱"],
                        ],
                    ],
                    "volatile_last_row": [
                        "appraisal:latest-d2",
                        5000,
                        "2026-10-31T05:14:43Z",
                        "2026-11-02T05:14:43Z",
                        [["他这句是接着我那句御什么御来的", "unknown", "partly_controllable", "moderate"]],
                        ["你拍张照给我不就是在等我夸嘛"],
                    ],
                },
            }
        }
    }
    after = bounded_inbound_context(packet)
    appraisals = after["inner_life_snapshot"]["materials"]["appraisals"]
    assert appraisals["stable_rows"] == []
    assert appraisals["volatile_last_row"][0] == "appraisal:npc-zhou"
def test_bounded_inbound_context_omits_superseded_chat_private_impressions():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "昨晚暖气管嗡嗡响",
                            "dialogue_id": "d0",
                            "occurred_at": "2026-10-30T20:44:50Z",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "四点还不睡？没感冒吧",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-10-31T00:46:29Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "counterpart",
                            "text": "我现在刚醒",
                            "dialogue_id": "d2",
                            "occurred_at": "2026-10-31T01:55:00Z",
                            "continuity_reasons": ["current_turn"],
                        },
                    ]
                },
                "private_impressions": [
                    {
                        "source_ref": "impression:stale-morning",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_appraisal_contradicted",
                        "first_seen": "2026-10-30T23:07:04Z",
                        "last_supported": "2026-10-30T23:07:04Z",
                        "reflection_summary": "他还没回，等他上线看第一句怎么接",
                    },
                    {
                        "source_ref": "impression:linwan-arc",
                        "subject_ref": "agent:companion",
                        "expiry_condition": "until_appraisal_contradicted",
                        "first_seen": "2026-10-28T04:35:00+08:00",
                        "last_supported": "2026-10-30T16:00:02Z",
                        "reflection_summary": "林晚的事周五说清楚就好",
                    },
                ],
            }
        }
    }
    after = bounded_inbound_context(packet)
    impressions = after["inner_life_snapshot"]["materials"]["private_impressions"]
    assert [item["source_ref"] for item in impressions] == ["impression:linwan-arc"]
    assert after["context_window"]["omitted"]["superseded_private_impressions"] == 1
def test_pinned_turn_resolves_quoted_reply_texts_from_projection():
    from types import SimpleNamespace
    from companion_daemon.world_v2.pinned_turn import PinnedTurnCompiler
    projection = SimpleNamespace(
        stored_message_payloads=(
            SimpleNamespace(payload_ref="payload:beat-1", text="今天周六 旧书市场开市 我有点想去逛逛"),
            SimpleNamespace(payload_ref="payload:obs-2", text="去看看咯，难得有这种东西看"),
        ),
        expression_plan_manifests=(
            SimpleNamespace(
                beats=(
                    SimpleNamespace(
                        action=SimpleNamespace(action_id="action:send-1"),
                        text=None,
                        payload_ref="payload:beat-1",
                    ),
                )
            ),
        ),
        minimal_reply_manifests=(),
        execution_receipts=(
            SimpleNamespace(
                action_id="action:send-1",
                provider_ref="platform:message_id:1481255238",
            ),
        ),
        message_observations=(
            SimpleNamespace(
                source_event_id="qq:1001:99887766",
                payload_ref="payload:obs-2",
            ),
        ),
    )
    resolved = PinnedTurnCompiler._resolve_quoted_reply_texts(
        ("qq-message:1481255238", "qq-message:99887766"),
        projection,
    )
    assert resolved == (
        "qq-message:1481255238 -> 我：今天周六 旧书市场开市 我有点想去逛逛",
        "qq-message:99887766 -> 对方：去看看咯，难得有这种东西看",
    )
def test_private_impression_opportunity_picks_newest_appraisal_by_commit_revision():
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from companion_daemon.world_v2.private_impression_producer import private_impression_opportunity
    older_appraisal = SimpleNamespace(
        appraisal_id="appraisal:compiled:ffffffff",
        status="active",
        subject_ref="agent:companion",
        hypotheses=(),
        origin=SimpleNamespace(
            accepted_event_ref="event:appraisal:old",
            change_id="change:old",
        ),
    )
    newer_appraisal = SimpleNamespace(
        appraisal_id="appraisal:compiled:00000001",
        status="active",
        subject_ref="agent:companion",
        hypotheses=(),
        origin=SimpleNamespace(
            accepted_event_ref="event:appraisal:new",
            change_id="change:new",
        ),
    )
    projection = SimpleNamespace(
        world_id="world:test",
        logical_time=datetime(2026, 10, 31, 2, 0, tzinfo=UTC),
        trigger_processes=(),
        private_impressions=(),
        private_impression_proposals=(),
        proposal_audits=(),
        committed_world_event_refs=(
            SimpleNamespace(
                event_id="event:appraisal:old",
                event_type="AppraisalAccepted",
                world_revision=10,
                continuation_refs=(),
            ),
            SimpleNamespace(
                event_id="event:appraisal:new",
                event_type="AppraisalAccepted",
                world_revision=20,
                continuation_refs=(),
            ),
            SimpleNamespace(
                event_id="event:obs:latest",
                event_type="ObservationRecorded",
                world_revision=21,
                continuation_refs=(),
            ),
        ),
        appraisals=(newer_appraisal, older_appraisal),
    )
    opp = private_impression_opportunity(projection)
    assert opp is not None
    assert opp[1] == "event:appraisal:new"
def test_bounded_inbound_context_retains_durable_counter_evidence_impressions_embodied_moment_and_landmarks():
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        present_dialogue_observation_timing,
    )
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "明早早十我肯定起得来",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-10-31T01:00:00Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "companion",
                            "text": "行 我记着了",
                            "dialogue_id": "d2",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-10-31T01:05:00Z",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "刚才睡过头了哈哈",
                            "dialogue_id": "d3",
                            "occurred_at": "2026-10-31T01:15:00Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "companion",
                            "text": "我就知道",
                            "dialogue_id": "d4",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-10-31T01:16:00Z",
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "别笑我了，你答应寄的书寄了没",
                        "dialogue_id": "d5",
                        "occurred_at": "2026-10-31T01:20:00Z",
                        "continuity_reasons": ["current_turn"],
                    },
                },
                "private_impressions": [
                    {
                        "source_ref": "impression:transient-wait",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_appraisal_contradicted",
                        "first_seen": "2026-10-31T01:02:00Z",
                        "last_supported": "2026-10-31T01:02:00Z",
                        "reflection_summary": "他还没回，等他上线",
                    },
                    {
                        "source_ref": "impression:durable-idiom-and-promise",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_counter_evidence",
                        "first_seen": "2026-10-31T01:05:00Z",
                        "last_supported": "2026-10-31T01:05:00Z",
                        "reflection_summary": "他信誓旦旦立了早十flag；另外答应给他挑一本旧书寄过去",
                    },
                ],
                "lived_moment": {
                    "contract": "lived-material-links.1",
                    "current_moment": "此刻正在：去食堂吃饭；当下环境：女生宿舍402 · 窗外下着雨；当前状态负荷：体力偏低；已连续清醒 16 小时",
                },
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "memory:milestone-book",
                            "text": "第一次认真给他挑了一本批注过的旧书准备寄去成都",
                            "importance_bp": 8200,
                        }
                    ]
                },
            }
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "memory:milestone-book"},
            "world_claim_source_refs": {"shared_history": ["S01"]},
        },
    }
    after = bounded_inbound_context(packet)
    after = present_dialogue_observation_timing(after)
    materials = after["inner_life_snapshot"]["materials"]
    assert [i["source_ref"] for i in materials["private_impressions"]] == [
        "impression:durable-idiom-and-promise"
    ]
    assert (
        materials["lived_moment"]["current_moment"]
        == "当下环境：女生宿舍402 · 窗外下着雨；当前状态负荷：体力偏低；已连续清醒 16 小时"
    )
    assert after["context_window"]["citable_memory_shortcuts"][0]["landmark"] is True
    assert after["dialogue_observation_timing"]["recent_30m_turn_count"] == 5
def test_bounded_inbound_context_sanitizes_ai_cliches_and_preserves_relationship_and_silence_appraisal():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "昨晚那本书挺有意思",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-10-30T14:00:00Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "companion",
                            "text": "那当然 我挑了好久",
                            "dialogue_id": "d2",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-10-30T14:05:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "今天降温好冷",
                            "dialogue_id": "d3",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-10-31T04:00:00Z",
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "来了来了",
                        "dialogue_id": "d4",
                        "occurred_at": "2026-11-01T02:27:00Z",
                        "continuity_reasons": ["current_turn"],
                    },
                },
                "relationship": [
                    {
                        "stage": "close_friend",
                        "variables": {"trust_bp": 6200, "closeness_bp": 6500},
                        "temperature": {"warmth_bp": 5800, "friction_bp": 1200},
                        "hysteresis": {"internal": True},
                        "recent_authored_signals": [{"signal_code": "old"}],
                    }
                ],
                "since_he_last_spoke": {
                    "seconds": 5,
                    "prior_silence_seconds": 131220,
                    "unanswered_companion_wait_seconds": 130920,
                },
                "private_impressions": [
                    {
                        "source_ref": "imp:book",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_counter_evidence",
                        "first_seen": "2026-10-30T14:06:00Z",
                        "last_supported": "2026-10-30T14:06:00Z",
                        "reflection_summary": "把寄书悬念那条等着的状态收拢一下：贫嘴来回我嘴上怼、心里受用。先这么记着。",
                    }
                ],
                "memory_understandings": [
                    {
                        "source_ref": "mu:book",
                        "facet": "subjective_relationship",
                        "summary": "旧书市场线收口后的余温还在：贫归贫，听着受用。下午这段安静里的等待感，是这条线淡出前最后一点余韵。",
                    }
                ],
                "appraisals": {
                    "columns": ["ref", "conf", "since", "until", "readings", "excerpts"],
                    "stable_rows": [
                        [
                            "appraisal:npc-1",
                            6800,
                            "2026-10-31T06:00:00Z",
                            "2026-11-02T06:00:00Z",
                            [["林晚那边的名单压力还在", "npc", "partly_controllable", "moderate"]],
                            [],
                        ],
                        [
                            "appraisal:npc-2",
                            6800,
                            "2026-10-31T08:00:00Z",
                            "2026-11-02T08:00:00Z",
                            [["周叙的人还在路口堵人", "npc", "partly_controllable", "moderate"]],
                            [],
                        ],
                        [
                            "appraisal:npc-3",
                            6800,
                            "2026-10-31T10:00:00Z",
                            "2026-11-02T10:00:00Z",
                            [["社团传单还在吵", "world", "partly_controllable", "low"]],
                            [],
                        ],
                    ],
                    "volatile_last_row": [
                        "appraisal:silence-wait",
                        7500,
                        "2026-10-31T20:00:00Z",
                        "2026-11-02T20:00:00Z",
                        [["隔了一整天都没回我两轮消息，心里有点失落和闷气", "user", "partly_controllable", "moderate"]],
                        [],
                    ],
                },
            }
        }
    }
    after = bounded_inbound_context(packet, include_delivery_overlap=True)
    materials = after["inner_life_snapshot"]["materials"]
    rel = materials["relationship"][0]
    assert rel["variables"] == {"trust_bp": 6200, "closeness_bp": 6500}
    assert rel["temperature"] == {"warmth_bp": 5800, "friction_bp": 1200}
    assert "hysteresis" not in rel
    assert "recent_authored_signals" not in rel
    assert materials["appraisals"]["volatile_last_row"][0] == "appraisal:silence-wait"
    assert len(materials["appraisals"]["stable_rows"]) == 2
    assert materials["since_he_last_spoke"]["prior_silence_human"] == "1天12小时"
    assert "unanswered_wait_human" not in materials["since_he_last_spoke"]
    assert "unanswered_companion_turn_count" not in after["dialogue_observation_timing"]
def test_bounded_inbound_context_preserves_same_day_hour_old_companion_replies_in_conversation():
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    packet = {
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "cursor": {"logical_time": "2026-11-02T13:47:00Z"},
            "materials": {
                "conversation": [
                    "他（3 小时前）：吃把子肉盖饭🤤",
                    "我（3 小时前）：把子肉啊 好久没吃了",
                    "我（3 小时前）：好过你在那边惦记着把子肉，我这边可能就青菜豆腐",
                    "我（12 分钟前）：刚回寝室",
                    "我（12 分钟前）：今天去外滩逛了旧书夜市",
                ],
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "吃把子肉盖饭🤤",
                            "dialogue_id": "u-bazirou",
                            "occurred_at": "2026-11-02T10:36:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "把子肉啊 好久没吃了",
                            "dialogue_id": "c-bazirou-1",
                            "occurred_at": "2026-11-02T10:37:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "好过你在那边惦记着把子肉，我这边可能就青菜豆腐",
                            "dialogue_id": "c-bazirou-2",
                            "occurred_at": "2026-11-02T10:48:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "刚回寝室",
                            "dialogue_id": "c-night-1",
                            "occurred_at": "2026-11-02T13:35:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "今天去外滩逛了旧书夜市",
                            "dialogue_id": "c-night-2",
                            "occurred_at": "2026-11-02T13:35:30Z",
                        },
                    ],
                },
            },
        }
    }
    first_pass = present_context_evidence(packet)
    bounded = bounded_inbound_context(first_pass)
    entries = bounded["inner_life_snapshot"]["materials"]["conversation"]["entries"]
    lines = [e["line"] for e in entries]
    assert "他（3 小时前）：吃把子肉盖饭🤤" in lines
    assert "我（3 小时前）：把子肉啊 好久没吃了" in lines
    assert "我（3 小时前）：好过你在那边惦记着把子肉，我这边可能就青菜豆腐" in lines
def test_bounded_inbound_context_retains_high_salience_or_burst_impressions_and_session_perceptions():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "第一句",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-10-31T01:00:00Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "counterpart",
                            "text": "紧接着第二句",
                            "dialogue_id": "d2",
                            "occurred_at": "2026-10-31T01:01:30Z",
                            "continuity_reasons": ["recent"],
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "第三句",
                        "dialogue_id": "d3",
                        "occurred_at": "2026-10-31T01:02:00Z",
                        "continuity_reasons": ["current_turn"],
                    },
                },
                "private_impressions": [
                    {
                        "source_ref": "impression:in-burst",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_appraisal_contradicted",
                        "first_seen": "2026-10-31T01:00:10Z",
                        "last_supported": "2026-10-31T01:00:10Z",
                        "reflection_summary": "他话还没说完，先听他往下讲",
                    },
                    {
                        "source_ref": "impression:high-salience-feeling",
                        "subject_ref": "user:geoff",
                        "expiry_condition": "until_appraisal_contradicted",
                        "confidence_bp": 8000,
                        "matters_bp": 7200,
                        "first_seen": "2026-10-30T22:00:00Z",
                        "last_supported": "2026-10-30T22:00:00Z",
                        "reflection_summary": "有点拿不准他到底是不是只把我当普通朋友，心里犯嘀咕",
                    },
                ],
                "perception": [
                    {
                        "influence_id": "perception:recent-video",
                        "accepted_at": "2026-10-31T00:15:00Z",
                        "title": "45分钟前看的舞蹈视频",
                    },
                    {
                        "influence_id": "perception:stale-yesterday",
                        "accepted_at": "2026-10-30T15:00:00Z",
                        "title": "10小时前看的旧视频",
                    },
                ],
            }
        }
    }
    after = bounded_inbound_context(packet)
    materials = after["inner_life_snapshot"]["materials"]
    assert [i["source_ref"] for i in materials["private_impressions"]] == [
        "impression:in-burst",
        "impression:high-salience-feeling",
    ]
    assert [p["influence_id"] for p in materials["perception"]] == [
        "perception:recent-video",
    ]
def test_bounded_inbound_context_preserves_silence_appraisal_and_pre_return_silence_during_return_burst():
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "我去忙会儿",
                            "dialogue_id": "d0",
                            "occurred_at": "2026-11-03T13:11:00Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "companion",
                            "text": "早上好呀",
                            "dialogue_id": "c1",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-11-03T23:02:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "人呢？还在睡吗",
                            "dialogue_id": "c2",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-11-04T03:02:00Z",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "你这顿饭吃得挺久啊",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-11-04T06:04:01Z",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "companion",
                            "text": "你还好意思说我",
                            "dialogue_id": "c3",
                            "delivery_state": "delivered",
                            "occurred_at": "2026-11-04T06:04:05Z",
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "哈哈哈哈，我昨晚通宵了",
                        "dialogue_id": "d2",
                        "occurred_at": "2026-11-04T06:04:22Z",
                        "continuity_reasons": ["current_turn"],
                    },
                },
                "since_he_last_spoke": {
                    "seconds": 2,
                    "prior_silence_seconds": 21,
                },
                "appraisals": {
                    "columns": ["ref", "conf", "since", "until", "readings", "excerpts"],
                    "stable_rows": [],
                    "volatile_last_row": [
                        "appraisal:silence-resentment",
                        7800,
                        "2026-11-04T05:02:00Z",
                        "2026-11-05T05:02:00Z",
                        [["发了好几轮都没人理，心里挺闷也有些窝火", "user", "partly_controllable", "moderate"]],
                        [],
                    ],
                },
            }
        }
    }
    after = bounded_inbound_context(packet, include_delivery_overlap=True)
    materials = after["inner_life_snapshot"]["materials"]
    assert materials["appraisals"]["volatile_last_row"][0] == "appraisal:silence-resentment"
    assert materials["since_he_last_spoke"]["silence_before_return_human"] == "16小时53分"
    timing = after["dialogue_observation_timing"]
    assert timing["silence_before_return_human"] == "16小时53分"
    assert "unanswered_companion_turns_before_return" not in timing
    assert "unanswered_wait_before_return_human" not in timing
def test_bounded_inbound_context_deduplicates_working_memory_prefetch_and_enriches_bitemporal_facts():
    packet = {
        "current_trigger_message": {"text": "你在忙啥呢"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-08T12:00:00+08:00"},
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "我昨晚熬夜改方案",
                            "dialogue_id": "d-visible",
                            "occurred_at": "2026-11-08T11:55:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "你在忙啥呢",
                        "dialogue_id": "d-now",
                        "occurred_at": "2026-11-08T12:00:00+08:00",
                    },
                },
                "relevant_facts": [
                    {
                        "source_ref": "fact:transient-situation",
                        "predicate_code": "situation.recent",
                        "source_excerpt": "前天晚上在赶社团海报",
                        "occurred_at": "2026-11-06T21:00:00+08:00",
                    },
                    {
                        "source_ref": "fact:durable-home",
                        "predicate_code": "location.hometown",
                        "source_excerpt": "老家在烟台",
                        "occurred_at": "2026-11-01T10:00:00+08:00",
                    },
                ],
                "appraisals": {
                    "columns": ["ref", "conf", "since", "until", "readings", "excerpts"],
                    "stable_rows": [
                        [
                            "appraisal:active-1",
                            7200,
                            "2026-11-08T12:00:00+08:00",
                            "2026-11-09T11:55:00+08:00",
                            [["他随口问我在忙什么", "user", "controllable", "low"]],
                            [],
                        ]
                    ],
                },
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "dialogue-episode:bare-emoji",
                            "source_slice": "recent_dialogue",
                            "text": "一段聊天：\n[2026-11-06T12:12+08:00 user:1]: 👀",
                        },
                        {
                            "source_ref": "fact:transient-situation",
                            "source_slice": "relevant_facts",
                            "text": "前天晚上在赶社团海报",
                        },
                        {
                            "source_ref": "appraisal:active-1",
                            "source_slice": "recalled_emotional_associations",
                            "text": "Remembered private interpretation — 他随口问我在忙什么 / user / controllable / low",
                        },
                        {
                            "source_ref": "appraisal:older-recalled",
                            "source_slice": "recalled_emotional_associations",
                            "text": "Remembered private interpretation — 他专门问我昨晚睡得怎么样，是在顺着前面的话关心我的状态。 / unknown / partly_controllable / moderate",
                        },
                    ]
                },
            },
        },
    }
    after = bounded_inbound_context(packet)
    materials = after["inner_life_snapshot"]["materials"]
    facts = {f["source_ref"]: f for f in materials["relevant_facts"]}
    assert facts["fact:transient-situation"]["occurred_age"] == "2天前"
    assert facts["fact:transient-situation"]["temporal_scope"] == "point_in_time_situation"
    assert facts["fact:transient-situation"]["temporal_note"] == "2天前当时的动态/处境，非今日现状"
    assert facts["fact:durable-home"]["occurred_age"] == "7天前"
    assert facts["fact:durable-home"]["temporal_scope"] == "durable_trait_or_identity"
    assert "temporal_note" not in facts["fact:durable-home"]
    auto_items = materials["automatic_prefetch"]["items"]
    assert [item["source_ref"] for item in auto_items] == ["appraisal:older-recalled"]
    assert auto_items[0]["text"] == "他专门问我昨晚睡得怎么样，是在顺着前面的话关心我的状态。"
def test_stage_posture_understanding_flows_into_lived_moment_and_current_inner_moment():
    from datetime import datetime, timezone
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    logical_time = datetime(2026, 11, 8, 4, 0, tzinfo=timezone.utc)
    raw_materials = {
        "memory_understandings": [
            {
                "source_ref": "understanding:habit-1",
                "facet": "private_self",
                "summary": "最近手头紧加上忙社团，习惯傍晚去丽娃河边散步顺便盘算开销。",
                "status": "active",
            },
            {
                "source_ref": "understanding:stance-1",
                "facet": "expression_stance",
                "summary": "对他还留着三分嘴硬，但他真关心我时会忍不住说实话。",
                "status": "active",
            },
        ]
    }
    lived = _rendered_lived_moment(raw_materials, logical_time, actor_ref="agent:companion")
    assert lived is not None
    assert "近期活法与心气：" in lived
    packet = {
        "current_trigger_message": {"text": "今晚有空聊聊吗"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": logical_time.isoformat()},
            "materials": {
                **raw_materials,
                "lived_moment": lived,
            },
        },
    }
    presented = present_context_evidence(packet)
    bounded = bounded_inbound_context(presented)
    cur_inner = bounded["current_trigger_message"].get("current_inner_moment", "")
    assert "近期活法与心气：" in cur_inner
    assert "丽娃河边散步" in cur_inner
def test_unshared_coordinate_and_full_understanding_tail_surface_in_lived_moment_and_shortcuts():
    from datetime import datetime, timezone
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    logical_time = datetime(2026, 11, 8, 4, 0, tzinfo=timezone.utc)
    aspirations_tail = "所以这段时间心里一直绷着根弦，精力被兼职和社团两头扯着，说话也没平时那么轻松。"
    raw_materials = {
        "recent_dialogue": {
            "stable_turns": [
                {
                    "speaker": "companion",
                    "text": "这周家里生活费减半，昨晚半夜还有人敲林晚的门核名单。",
                    "dialogue_id": "d-comp-1",
                    "occurred_at": "2026-11-07T14:00:00Z",
                }
            ],
            "volatile_last_turn": {
                "speaker": "counterpart",
                "text": "你们社团换届和勤工助学怎么样了？",
                "dialogue_id": "d-user-2",
                "occurred_at": "2026-11-08T04:00:00Z",
            },
        },
        "biographical_context": {
            "settled_biographical_coordinates": [
                {
                    "coordinate_ref": "biographical-coordinate:coord:allowance",
                    "summary": "家里突发变故导致生活费减半",
                    "privacy_class": "contextual",
                },
                {
                    "coordinate_ref": "biographical-coordinate:coord:club-workstudy",
                    "summary": "文学社换届盯场与学工办305勤工助学排班冲突",
                    "privacy_class": "contextual",
                },
            ]
        },
        "memory_understandings": [
            {
                "source_ref": "mu:rel-1",
                "facet": "subjective_relationship",
                "summary": "关系理解一：和他聊天能稍微松口气。",
                "status": "active",
            },
            {
                "source_ref": "mu:rel-2",
                "facet": "subjective_relationship",
                "summary": "关系理解二：虽然熟了但还是习惯先观察。",
                "status": "active",
            },
            {
                "source_ref": "mu:asp-1",
                "facet": "aspirations_conflicts",
                "summary": (
                    "家里生活费突然减半，学工办勤工助学岗位又被排进候补，社团换届活动还压在考前周末 -> "
                    + aspirations_tail
                ),
                "status": "active",
            },
        ],
    }
    lived = _rendered_lived_moment(raw_materials, logical_time, actor_ref="agent:companion")
    assert lived is not None
    assert "文学社换届盯场与学工办305勤工助学排班冲突（私下处境，未在聊天提过）" in lived
    assert "家里突发变故导致生活费减半（私下处境" not in lived
    assert aspirations_tail.rstrip("。") in lived
    packet = {
        "current_trigger_message": {"text": "你们社团换届和勤工助学怎么样了？"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": logical_time.isoformat()},
            "materials": {
                **raw_materials,
                "lived_moment": lived,
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "biographical-coordinate:coord:allowance",
                "S02": "biographical-coordinate:coord:club-workstudy",
            },
            "world_claim_source_refs": {
                "self_report": ["S01", "S02"],
            },
            "biographical_coordinate_authority": [
                {
                    "source_ref": "S01",
                    "value": {"summary": "家里突发变故导致生活费减半"},
                },
                {
                    "source_ref": "S02",
                    "value": {"summary": "文学社换届盯场与学工办305勤工助学排班冲突"},
                },
            ],
        },
    }
    presented = present_context_evidence(packet)
    bounded = bounded_inbound_context(presented)
    shortcuts = {
        item["alias"]: item
        for item in bounded["context_window"]["citable_memory_shortcuts"]
    }
    assert shortcuts["S02"].get("shared_in_chat") is False
    assert shortcuts["S02"].get("counterpart_prior_knowledge") == "never_mentioned_in_any_prior_chat"
    assert "shared_in_chat" not in shortcuts["S01"]
    cur_msg = bounded["current_trigger_message"]
    assert "信息差提醒：" in cur_msg.get("epistemic_prior_knowledge_mismatch", "")
    assert "勤工助学" in cur_msg.get("epistemic_prior_knowledge_mismatch", "")
    assert cur_msg["current_inner_moment"].startswith("信息差提醒：")
def test_read_triggered_priority_boost_memory_tree_and_continuous_trajectory():
    from datetime import datetime
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    logical_time = datetime.fromisoformat("2026-11-08T21:00:00+08:00")
    materials_for_moment = {
        "recently_ended_activities": [
            {
                "activity_kind": "study.self_study",
                "accepted_intention": "去二教自习室刷古代汉语习题",
                "outcome_summary": "刷完两套卷子手腕酸",
                "ended_at": "2026-11-08T16:30:00+08:00",
            },
            {
                "activity_kind": "errand.campus",
                "accepted_intention": "去学工办305交综测补审材料",
                "outcome_summary": "赶在下班前交上去了",
                "ended_at": "2026-11-08T18:10:00+08:00",
            },
        ],
    }
    lived = _rendered_lived_moment(materials_for_moment, logical_time)
    assert lived is not None
    assert "近期连续状态轨迹：今天已接连经历 2 段日常（去二教自习室刷古代汉语习题（刷完两套卷子手腕酸） → 去学工办305交综测补审材料（赶在下班前交上去了））" in lived
    packet = {
        "current_trigger_message": {"text": "你今天都在忙啥呢，还记得嘉兴包饺子那次吗"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": logical_time.isoformat()},
            "materials": {
                "lived_moment": lived,
                "recent_dialogue": {
                    "stable_turns": [],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "你今天都在忙啥呢",
                        "recorded_at": "2026-11-08T21:00:00+08:00",
                    },
                },
                "selected_recall": {
                    "items": [
                        {
                            "source_ref": "prehistory-story:jiaxing-dumplings",
                            "text": "小时候在嘉兴过年跟妈妈包饺子，把硬币包进了破皮的那只里",
                            "occurred_to": "2025-01-28T20:00:00+08:00",
                        }
                    ]
                },
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "exp:yesterday-rain",
                            "source_slice": "recent_self_experiences",
                            "text": "昨天傍晚从图书馆出来忘带伞，淋湿了半边袖子",
                            "occurred_to": "2026-11-07T18:30:00+08:00",
                        },
                        {
                            "source_ref": "imp:recalled-low-bp",
                            "source_slice": "private_impressions",
                            "text": "他上次顺口提了一句想来成都看银杏",
                            "importance_bp": 5200,
                            "recall_count": 2,
                            "occurred_to": "2026-11-06T12:00:00+08:00",
                        },
                    ]
                },
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": "exp:today-errand",
                            "text": "下午去学工办305把综测补审材料交上去了",
                            "occurred_to": "2026-11-08T18:10:00+08:00",
                        }
                    ]
                },
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "exp:yesterday-rain",
                "S02": "imp:recalled-low-bp",
                "S03": "prehistory-story:jiaxing-dumplings",
                "S04": "exp:today-errand",
            },
            "world_claim_source_refs": {
                "past_world": ["S01", "S02", "S03", "S04"],
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    auto_items = bounded["inner_life_snapshot"]["materials"]["automatic_prefetch"]["items"]
    assert [it["source_ref"] for it in auto_items] == ["imp:recalled-low-bp", "exp:yesterday-rain"]
    shortcuts = bounded["context_window"]["citable_memory_shortcuts"]
    assert [s["alias"] for s in shortcuts[:2]] == ["S02", "S03"]
    tree = bounded["context_window"]["memory_tree"]
    assert any(item.startswith("[S03]") for item in tree["layer_1_front"])
    assert any(item.startswith("[S04] (今天)") for item in tree["layer_1_front"])
    assert any(item.startswith("[S01] (昨天)") for item in tree["layer_2_recent"])
    assert "近期连续状态轨迹：" in bounded["current_trigger_message"]["current_inner_moment"]
def test_chat_disclosure_ledger_and_spontaneous_prehistory_flash():
    import json
    from datetime import datetime
    from types import SimpleNamespace
    from companion_daemon.world_v2.character_interior.contracts import (
        _rendered_lived_moment,
        chat_disclosure_ledger_scope,
        compile_chat_disclosure_ledger,
    )
    logical_time = datetime.fromisoformat("2026-11-08T12:00:00+08:00")
    proposal_json = json.dumps(
        {
            "proposal_id": "prop:1",
            "proposed_changes": [
                {
                    "kind": "expression_plan_transition",
                    "payload": {
                        "canonical_json": json.dumps(
                            {
                                "world_claims": [
                                    {
                                        "claim_text": "林晚和周叙把下周末的读书会筹备直接派给我牵头了。",
                                        "scope": "past_world",
                                        "source_refs": [
                                            "biography-coordinate:event:world-life:settled:world:1:occurrence:club-election"
                                        ],
                                    },
                                    {
                                        "claim_text": "大一那次跟周祺办闲置交换，当天少了张桌子还临时改了摆放图。",
                                        "scope": "past_world",
                                        "source_refs": [
                                            "prehistory-record:celia-expanded-university-u14:window:0:600"
                                        ],
                                    },
                                ]
                            }
                        )
                    },
                }
            ],
        }
    )
    fake_projection = SimpleNamespace(
        world_id="world:test-disclosure",
        world_revision=42,
        deliberation_revision=10,
        ledger_sequence=100,
        execution_receipts=(
            SimpleNamespace(action_id="act:1", observed_state="delivered"),
        ),
        stored_message_payloads={
            "payload:1": "读书会那事林晚他们直接摊派给我了，跟以前办交换活动那次一样乱。"
        },
        expression_plan_manifests=(
            SimpleNamespace(
                proposal_id="prop:1",
                beats=(SimpleNamespace(action_id="act:1", payload_ref="payload:1"),),
            ),
        ),
        minimal_reply_manifests=(),
        proposal_audits=(
            SimpleNamespace(proposal_id="prop:1", proposal_json=proposal_json),
        ),
    )
    ledger = compile_chat_disclosure_ledger(fake_projection)
    assert "读书会那事林晚他们直接摊派给我了，跟以前办交换活动那次一样乱。" in ledger.all_companion_texts
    assert "occurrence:club-election" in ledger.disclosed_claims_by_ref
    assert "prehistory-record:celia-expanded-university-u14" in ledger.disclosed_claims_by_ref
    raw_materials = {
        "recent_dialogue": [
            {"speaker": "companion", "text": "刚下课，准备去吃午饭。"},
            {"speaker": "counterpart", "text": "你们社团读书会和勤工助学那边怎么样了？"},
        ],
        "biographical_context": {
            "settled_biographical_coordinates": [
                {
                    "coordinate_ref": "occurrence:club-election",
                    "settlement_event_ref": "event:world-life:settled:world:1:occurrence:club-election",
                    "category": "campus",
                    "summary": "文学社换届碰头把下周末读书会筹备直接压给沈知栀。",
                },
                {
                    "coordinate_ref": "occurrence:work-study",
                    "settlement_event_ref": "event:world-life:settled:world:1:occurrence:work-study",
                    "category": "campus",
                    "summary": "学工办305勤工助学岗只剩两个候补名额。",
                },
            ]
        },
        "automatic_prefetch": {
            "items": [
                {
                    "source_ref": "prehistory-record:celia-expanded-university-u10:window:0:400",
                    "text": "[事件发生时间 2025-04-01] 第二次交换活动前，知栀答应确认几个人会不会来，当天有两个人没出现，桌子一侧空着。",
                    "prehistory": {"story": {"record_ref": "prehistory-record:celia-expanded-university-u10"}},
                },
                {
                    "source_ref": "prehistory-record:celia-expanded-university-u14:window:0:600",
                    "text": "[事件发生时间 2025-12-01] 十二月，第三次交换按此前商量的分工准备，活动当天早上原先说好能借的桌子少了一张。",
                    "prehistory": {"story": {"record_ref": "prehistory-record:celia-expanded-university-u14"}},
                },
            ]
        },
    }
    with chat_disclosure_ledger_scope(fake_projection):
        lived = _rendered_lived_moment(raw_materials, logical_time, actor_ref="agent:companion")
        assert lived is not None
        assert "文学社换届碰头把下周末读书会筹备直接压给我（此前已在聊天提过）" in lived
        assert "学工办305勤工助学岗只剩两个候补名额（私下处境，未在聊天提过）" in lived
        assert "脑海顺带闪过的旧事：第二次交换活动前，我答应确认几个人会不会来" in lived
        assert "过往经历，从未在聊天提过，仅心头自然闪回，是否顺势提起完全由你决定" in lived
        packet = {
            "current_trigger_message": {
                "text": "你们社团读书会和勤工助学那边怎么样了？",
                "current_inner_moment": lived,
            },
            "inner_life_snapshot": {
                "world_id": "world:test-disclosure",
                "cursor": {
                    "world_revision": 42,
                    "deliberation_revision": 10,
                    "ledger_sequence": 100,
                    "logical_time": logical_time.isoformat(),
                },
                "materials": raw_materials,
            },
            "expression_hard_boundaries": {
                "source_ref_aliases": {
                    "S01": "biography-coordinate:event:world-life:settled:world:1:occurrence:club-election",
                    "S02": "biography-coordinate:event:world-life:settled:world:1:occurrence:work-study",
                    "S03": "prehistory-record:celia-expanded-university-u10:window:0:400",
                    "S04": "prehistory-record:celia-expanded-university-u14:window:0:600",
                },
                "world_claim_source_refs": {
                    "past_world": ["S01", "S02", "S03", "S04"],
                },
                "biographical_coordinate_authority": [
                    {
                        "source_ref": "biography-coordinate:event:world-life:settled:world:1:occurrence:club-election",
                        "value": {
                            "coordinate_ref": "occurrence:club-election",
                            "summary": "文学社换届碰头把下周末读书会筹备直接压给沈知栀。",
                        },
                    },
                    {
                        "source_ref": "biography-coordinate:event:world-life:settled:world:1:occurrence:work-study",
                        "value": {
                            "coordinate_ref": "occurrence:work-study",
                            "summary": "学工办305勤工助学岗只剩两个候补名额。",
                        },
                    },
                ],
            },
        }
        bounded = bounded_inbound_context(packet)
        shortcuts = {
            s["alias"]: s
            for s in bounded["context_window"]["citable_memory_shortcuts"]
        }
        assert shortcuts["S01"]["shared_in_chat"] is True
        assert "林晚和周叙把下周末的读书会筹备直接派给我牵头了" in shortcuts["S01"]["previously_shared_claim"]
        assert shortcuts["S02"]["shared_in_chat"] is False
        assert shortcuts["S03"]["shared_in_chat"] is False
        assert shortcuts["S04"]["shared_in_chat"] is True
        assert "大一那次跟周祺办闲置交换" in shortcuts["S04"]["previously_shared_claim"]
        mismatch = bounded["current_trigger_message"]["epistemic_prior_knowledge_mismatch"]
        assert "勤工助学" in mismatch
        assert "读书会" not in mismatch
def test_lived_moment_surfaces_counterpart_life_browsed_tidbit_and_shared_callbacks() -> None:
    from datetime import datetime
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    logical_time = datetime.fromisoformat("2026-11-08T14:00:00+08:00")
    materials = {
        "relevant_facts": [
            {
                "fact_id": "fact:edu",
                "predicate_code": "profile.education",
                "subject_ref": "user:geoff",
                "occurred_at": "2026-08-16T10:00:00Z",
                "source_excerpt": "成都理工大四软件工程",
            },
            {
                "fact_id": "fact:sleep-visible-in-dialogue",
                "predicate_code": "routine.sleep_pattern",
                "subject_ref": "user:geoff",
                "occurred_at": "2026-11-06T09:00:00Z",
                "source_excerpt": "一觉睡到下午，头都是昏昏沉沉的",
            },
            {
                "fact_id": "fact:tooth",
                "predicate_code": "schedule.commitment",
                "subject_ref": "user:geoff",
                "occurred_at": "2026-11-04T06:00:00Z",
                "source_excerpt": "下午去看牙去了",
            },
        ],
        "perception": [
            {
                "influence_id": "life-influence:external-perception:shared-meme",
                "source_ref": "life-influence:external-perception:shared-meme",
                "accepted_at": "2026-11-08T02:00:00Z",
                "headline": "【命运石之门】全员抽象小剧场",
                "subjective_summary": "刷到命运石之门的抽象整活视频。",
            },
            {
                "influence_id": "life-influence:external-perception:pan-video",
                "source_ref": "life-influence:external-perception:pan-video",
                "accepted_at": "2026-11-08T01:00:00Z",
                "headline": "【美食制作】铁锅/不锈钢锅都能用：一套物理不粘公式，煎鱼豆腐都不粘",
                "subjective_summary": "讲物理不粘锅原理的做饭视频，弹幕里『煎鱼变鱼汤』看着就好笑。",
            },
        ],
        "automatic_prefetch": {
            "items": [
                {
                    "source_ref": "dialogue-episode:banter-pork",
                    "source_slice": "recent_dialogue",
                    "authority": "dialogue_record",
                    "text": "一段聊天：\n[11-05 18:20] 他：其实是东北菜的把子肉啦，肥瘦相间很香\n[11-05 18:21] 我：行吧，你替我多吃两口",
                }
            ]
        },
        "recent_dialogue": [
            {
                "dialogue_id": "dialogue:0",
                "speaker": "counterpart",
                "text": "一觉睡到下午，头都是昏昏沉沉的",
                "occurred_at": "2026-11-06T09:00:00Z",
                "continuity_reasons": ["recent"],
            },
            {
                "dialogue_id": "dialogue:0b",
                "speaker": "companion",
                "text": "刚才刷到个命运石之门的抽象整活视频笑死我了",
                "occurred_at": "2026-11-08T02:10:00Z",
                "continuity_reasons": ["recent"],
                "world_claim_refs": ["life-influence:external-perception:shared-meme"],
            },
            {
                "dialogue_id": "dialogue:1",
                "speaker": "counterpart",
                "text": "这会儿有点无聊，你在干嘛呢",
                "occurred_at": "2026-11-08T06:00:00Z",
                "continuity_reasons": ["current_turn"],
            },
        ],
    }
    lived = _rendered_lived_moment(materials, logical_time, actor_ref="agent:companion")
    assert lived is not None
    assert "心里记挂他的近况：[4天前]下午去看牙去了" in lived
    assert "成都理工" not in lived
    assert "手边刚刷到的闲事：【美食制作】铁锅/不锈钢锅都能用" in lived
    assert "煎鱼变鱼汤" in lived
    assert "被勾起的你们旧话头/小梗：他：其实是东北菜的把子肉啦" in lived
    packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-08T06:00:00Z"},
            "materials": {
                **materials,
                "lived_moment": lived,
            },
        },
        "current_trigger_message": {"text": "这会儿有点无聊，你在干嘛呢"},
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "life-influence:external-perception:pan-video",
            },
            "world_claim_source_refs": {
                "past_world": ["S01"],
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    inner_moment = bounded["current_trigger_message"]["current_inner_moment"]
    assert "心里记挂他的近况：[4天前]下午去看牙去了" in inner_moment
    assert "手边刚刷到的闲事：" in inner_moment
    assert "被勾起的你们旧话头/小梗：" in inner_moment
    shortcuts = {
        s["alias"]: s
        for s in bounded["context_window"]["citable_memory_shortcuts"]
    }
    assert "S01" in shortcuts
    assert "铁锅/不锈钢锅都能用" in shortcuts["S01"]["preview"]
def test_four_pillar_story_clusters_core_atlas_and_scope_alignment() -> None:
    import json
    from datetime import datetime
    import pytest
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.deliberation import ModelInput, ModelRoute, TriggerMessage
    from companion_daemon.world_v2.expression_draft import (
        TEXT_ONLY_EXPRESSION_CAPABILITIES,
        materialize_expression_draft,
    )
    from companion_daemon.world_v2.present_prompt import compile_slim_consider_payload
    logical_time = datetime.fromisoformat("2026-11-08T20:00:00+08:00")
    materials = {
        "relationship": [
            {
                "subject_ref": "user:geoff",
                "stage": "close_friend",
                "variables": {"closeness_bp": 6400, "trust_bp": 6800},
                "recent_authored_signals": [
                    {
                        "signal_code": "在他面前越来越不设防，受了委屈第一个想找他倒苦水",
                        "rationale_code": "每次吐槽他都会认真听完接住",
                    }
                ],
            }
        ],
        "memory_understandings": [
            {
                "facet": "subjective_relationship",
                "status": "active",
                "summary": "跟Geoff已经熟到可以连发一串消息倒苦水，不用端着。",
            },
            {
                "facet": "private_self",
                "status": "active",
                "summary": "社团换届和征文这两天堆在一起，心里绷得有点紧。",
            },
        ],
        "historical_activity_intentions": [
            {
                "plan_id": "plan:club-check",
                "planning_scope": "chat_life_intent",
                "accepted_intention": {"text": "先去活动室跟林晚把读书会分工对完再回来跟你细说"},
            }
        ],
        "recent_self_experiences": {
            "availability": "available",
            "items": [
                {
                    "context_kind": "committed_experience",
                    "experience_id": "experience:already-shared-breakfast",
                    "source_ref": "experience:already-shared-breakfast",
                    "settled_at": "2026-11-08T01:00:00Z",
                    "shared_in_chat": True,
                    "content": {
                        "world_consequence": {
                            "environment": {"text": "早上在河西食堂买到了最后两个热腾腾的豆沙包。"}
                        }
                    },
                },
                {
                    "context_kind": "committed_experience",
                    "experience_id": "experience:unshared-club-drama",
                    "source_ref": "experience:unshared-club-drama",
                    "plan_id": "plan:club-check",
                    "settled_at": "2026-11-08T10:30:00Z",
                    "shared_in_chat": False,
                    "content": {
                        "world_consequence": {
                            "intention_outcome": {
                                "intended_text": "去活动室跟林晚核对周六读书会借桌子和签到分工",
                            },
                            "environment": {
                                "text": "周叙临时说去拍作业把外联借桌子的活全甩出来，林晚当场把场地审批表也推到知栀手边。"
                            },
                        },
                        "character_response": {
                            "response_text": "我盯着那叠临时甩过来的表格又气又闷，憋着没在现场发作。"
                        },
                    },
                },
                {
                    "context_kind": "committed_experience",
                    "experience_id": "experience:unshared-printer-jam",
                    "source_ref": "experience:unshared-printer-jam",
                    "settled_at": "2026-11-08T11:15:00Z",
                    "shared_in_chat": False,
                    "content": {
                        "world_consequence": {
                            "environment": {
                                "text": "去文印店打场地审批表时机器卡纸，排在后面的男生还一直催。"
                            }
                        },
                        "character_response": {
                            "response_text": "本来就被甩锅憋了一肚子火，卡纸那一刻差点当场鼻子发酸。"
                        },
                    },
                },
            ],
        },
        "automatic_prefetch": {
            "items": [
                {
                    "source_ref": "prehistory-record:celia-expanded-university-u10:window:0:400",
                    "shared_in_chat": False,
                    "text": "[事件发生时间 2025-04-01] 大一下学期办第二次闲置交换前，知栀负责确认摊主名单，结果活动当天早上两个人临时爽约。",
                    "prehistory": {
                        "related_record_refs": ["prehistory-record:celia-expanded-university-u11"],
                        "story": {"record_ref": "prehistory-record:celia-expanded-university-u10"},
                    },
                },
                {
                    "source_ref": "prehistory-record:celia-expanded-university-u11:window:0:400",
                    "shared_in_chat": False,
                    "text": "[事件发生时间 2025-04-02] 活动结束后知栀一个人留到天黑把多借的折叠桌搬回仓库，回宿舍手腕酸得抬不起来。",
                    "prehistory": {
                        "related_record_refs": ["prehistory-record:celia-expanded-university-u10"],
                        "story": {"record_ref": "prehistory-record:celia-expanded-university-u11"},
                    },
                },
                {
                    "source_ref": "dialogue-episode:rainy-night-comfort:window:0:300",
                    "source_slice": "recent_dialogue",
                    "authority": "dialogue_record",
                    "text": "一段聊天：\n[2026-11-05] 我：上次在社团受委屈跟你说完心里松快多了。\n[2026-11-05] 他：以后谁再给你甩锅随时找我倒苦水。",
                },
            ]
        },
    }
    lived = _rendered_lived_moment(materials, logical_time, actor_ref="agent:companion")
    assert lived is not None
    assert "[由头：此前边聊边动念“先去活动室跟林晚把读书会分工对完再回来跟你细说”去做的]" in lived
    assert "原本打算去活动室跟林晚核对周六读书会借桌子和签到分工 → 周叙临时说去拍作业" in lived
    assert "当时反应：我盯着那叠临时甩过来的表格又气又闷" in lived
    assert " ➔ 紧接着[今天19:15]去文印店打场地审批表时机器卡纸" in lived
    assert "早上在河西食堂买到了最后两个热腾腾的豆沙包" not in lived
    assert "被勾起的你们旧话头/小梗：" in lived
    assert "➔ 由此留下的体会/心意：跟Geoff已经熟到可以连发一串消息倒苦水" in lived
    assert "大一下学期办第二次闲置交换前" in lived
    assert "｜关联前因/后续：活动结束后我一个人留到天黑把多借的折叠桌搬回仓库" in lived
    packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": logical_time.isoformat()},
            "materials": {**materials, "lived_moment": lived},
        },
        "current_trigger_message": {"text": "看你今天好像一直没怎么说话，怎么啦？"},
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "experience:unshared-club-drama",
                "S02": "experience:unshared-printer-jam",
                "S03": "prehistory-record:celia-expanded-university-u10:window:0:400",
                "S04": "dialogue-episode:rainy-night-comfort:window:0:300",
            },
            "world_claim_source_refs": {
                "past_world": ["S01", "S02", "S03"],
                "shared_history": ["S04"],
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    atlas = bounded["context_window"]["core_life_atlas"]
    assert "prehistory_story_clusters" in atlas
    assert any("[S03][未聊过]" in item for item in atlas["prehistory_story_clusters"])
    assert "shared_history_and_relationship_milestones" in atlas
    assert any(
        "[共同经历与关系因果链]" in item and "➔ 沉淀体会：" in item and "➔ 当下定位：" in item
        for item in atlas["shared_history_and_relationship_milestones"]
    )
    assert "active_life_arcs_and_recent_clusters" in atlas
    assert any(
        "[S01 ➔ S02][近期经历因果链]" in item and "➔ 紧接着后续[S02][未聊过]" in item
        for item in atlas["active_life_arcs_and_recent_clusters"]
    )
    assert len(json.dumps(atlas, ensure_ascii=False)) <= 3500
    slim_compiled = compile_slim_consider_payload(
        {
            "meaning_of_this": "他看出来我心情不好主动问我怎么了",
            "my_state": "一肚子委屈正好憋不住了，先把刚才活动室被甩锅的事倒出来，隔十秒再接着把文印店卡纸的事讲完",
            "messages": [
                "别提了，我今天差点在活动室气死",
                "本来去跟林晚核对周六读书会的分工，结果周叙临时说去拍作业直接把借桌子的活全甩出来了",
                "林晚倒好，顺手把场地审批表也推给我",
            ],
            "come_back": {
                "thought": "接着跟他吐槽去文印店打表还遇上卡纸、以及大一办闲置交换那次也是自己搬桌子到天黑的委屈",
                "after_seconds": 12,
            },
            "world_claims": [
                {
                    "claim_text": "周叙临时去拍作业把借桌子的活甩出来，林晚把场地审批表推给我",
                    "source_refs": ["S01"],
                }
            ],
        }
    )
    assert slim_compiled is not None
    assert slim_compiled["expression_draft"]["world_claims"][0]["scope"] == "past_world"
    assert slim_compiled["expression_draft"]["revisit"]["wait_seconds"] == 12
    model_context = {
        "world_id": "world:test",
        "actor_ref": "agent:companion",
        "logical_time": logical_time.isoformat(),
        "slices": {
            "current_situation": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": "situation:now",
                        "source_ref": "situation:now",
                        "value": {"location": "dorm"},
                        "source_bindings": [
                            {
                                "source_kind": "committed_event",
                                "authority_type": "situation_source:world_life",
                                "ref": "situation:now",
                                "source_world_revision": 5,
                                "immutable_hash": "a" * 64,
                            }
                        ],
                    }
                ],
            },
            "recent_experiences": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": "experience:unshared-club-drama",
                        "source_ref": "experience:unshared-club-drama",
                        "value": {"summary": "活动室甩锅"},
                        "source_bindings": [
                            {
                                "source_kind": "committed_event",
                                "authority_type": "ExperienceCommitted",
                                "ref": "experience:unshared-club-drama",
                                "source_world_revision": 4,
                                "immutable_hash": "b" * 64,
                            }
                        ],
                    }
                ],
            },
        },
    }
    req = ModelInput(
        call_id="call:pillar2",
        attempt_id="attempt:pillar2",
        route=ModelRoute(tier="flash", reason_code="test", router_version="1"),
        capsule_id="c" * 64,
        trigger_ref="event:obs:1",
        evaluated_world_revision=5,
        evaluated_deliberation_revision=2,
        evaluated_ledger_sequence=10,
        model_content_json=json.dumps(model_context, ensure_ascii=False),
        trigger_message=TriggerMessage(
            event_ref="event:obs:1",
            event_payload_hash="sha256:" + "d" * 64,
            source_world_revision=5,
            observation_ref="obs:1",
            actor="user:geoff",
            channel="qq:c2c",
            reply_target="qq:c2c:geoff",
            text="怎么啦？",
        ),
    )
    proposal = materialize_expression_draft(
        value={
            **slim_compiled["expression_draft"],
            "world_claims": [
                {
                    "claim_text": "现在在寝室，刚才在活动室被甩锅",
                    "scope": "current_world",
                    "source_refs": ["situation:now", "experience:unshared-club-drama"],
                }
            ],
        },
        request=req,
        capabilities=TEXT_ONLY_EXPRESSION_CAPABILITIES,
    )
    assert proposal.proposal_id.startswith("proposal:expression:")
    with pytest.raises(ValueError, match="outside its semantic source lane"):
        materialize_expression_draft(
            value={
                **slim_compiled["expression_draft"],
                "world_claims": [
                    {
                        "claim_text": "编造的外部事件",
                        "scope": "past_world",
                        "source_refs": ["experience:fabricated-not-in-context"],
                    }
                ],
            },
            request=req,
            capabilities=TEXT_ONLY_EXPRESSION_CAPABILITIES,
        )
def test_media_and_bilibili_perception_causal_chain_linkage():
    from datetime import datetime
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    now_iso = "2026-11-09T20:00:00+08:00"
    materials = {
        "recent_dialogue": {
            "stable_turns": [
                {
                    "dialogue_id": "diag:cp:cat-meme",
                    "speaker": "counterpart",
                    "occurred_at": "2026-11-09T18:00:00+08:00",
                    "text": "今天看到三花猫抢烤肠，太搞笑了吧",
                }
            ]
        },
        "recent_self_experiences": {
            "items": [
                {
                    "source_ref": "experience:canteen-sausage",
                    "experience_id": "experience:canteen-sausage",
                    "context_kind": "committed_experience",
                    "occurred_at": "2026-11-09T19:00:00+08:00",
                    "what_happened": "去河西食堂买烤肠，结果被操场边的三花猫盯上了，分了半根给它",
                }
            ]
        },
        "moments_i_can_share": {
            "availability": "available",
            "available_count": 1,
            "already_sent_count": 1,
            "items": [
                {
                    "source_ref": "experience:canteen-sausage",
                    "photo_in_hand": True,
                    "privacy_class": "shareable",
                    "what_happened": "三花猫蹲在食堂台阶上啃半根烤肠",
                }
            ],
        },
        "photos_i_shared": [
            {
                "delivery_id": "deliv:1",
                "about": "昨晚自习室桌上的热可可",
                "he_spoke_after": True,
                "when": "昨天",
            }
        ],
        "perception": [
            {
                "source_ref": "life-influence:external-perception:bilibili:cat-sausage",
                "influence_id": "life-influence:external-perception:bilibili:cat-sausage",
                "accepted_at": "2026-11-09T19:30:00+08:00",
                "headline": "三花猫为了抢一根烤肠能有多拼",
                "subjective_summary": "刷到这个三花猫抢烤肠的视频差点笑出声，跟刚才食堂那只一模一样",
            }
        ],
        "relevant_facts": [
            {
                "source_ref": "fact:shared-cocoa",
                "text": "昨晚聊起自习室的热可可，他夸杯子好看",
            }
        ],
        "memory_understandings": [
            {
                "status": "active",
                "facet": "subjective_relationship",
                "summary": "每次给他发随手拍的小日常他都会认真接话，让我很愿意跟他分享手头的新鲜事",
            }
        ],
        "relationship": [
            {
                "stage": "close_friend",
                "variables": {"closeness_bp": 6500, "trust_bp": 6800},
                "recent_authored_signals": [{"signal_code": "自然分享日常的默契"}],
            }
        ],
    }
    lived = _rendered_lived_moment(materials, datetime.fromisoformat(now_iso))
    assert lived is not None
    assert "当时顺手拍了照片在手头可发" in lived
    assert "手边刚刷到的闲事：[由头：此前聊天他提过“今天看到三花猫抢烤肠，太搞笑了吧”]三花猫为了抢一根烤肠能有多拼" in lived
    packet = {
        "current_trigger_message": {"text": "你在干嘛呢？"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": now_iso},
            "materials": {**materials, "lived_moment": lived},
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "experience:canteen-sausage",
                "S02": "life-influence:external-perception:bilibili:cat-sausage",
                "S03": "fact:shared-cocoa",
            },
            "world_claim_source_refs": {
                "past_world": ["S01", "S02", "S03"],
                "shared_history": ["S02", "S03"],
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    atlas = bounded["context_window"]["core_life_atlas"]
    arcs = "\n".join(atlas.get("active_life_arcs_and_recent_clusters", []))
    assert "[手头有照可发]" in arcs
    assert "[冲浪动态]" in arcs
    shared_ms = "\n".join(atlas.get("shared_history_and_relationship_milestones", []))
    assert "曾发过照片“昨晚自习室桌上的热可可”，他已回" in shared_ms
def test_multifaceted_memory_understandings_cross_day_flash_and_faded_grain() -> None:
    from datetime import datetime
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    now_iso = "2026-11-08T20:00:00+08:00"
    materials = {
        "memory_understandings": [
            {
                "status": "active",
                "facet": "personal_taste",
                "summary": "最近喝不惯太甜的奶茶，更偏爱微苦的热美式",
            },
            {
                "status": "active",
                "facet": "counterpart_portrait",
                "summary": "他嘴上总说摆烂，其实赶起实验死线比谁都较真，还不爱吃香菜",
            },
            {
                "status": "active",
                "facet": "shared_callback",
                "summary": "上次把把子肉听成肘子肉被他笑了半天，还欠他一顿夜宵",
            },
        ],
        "automatic_prefetch": {
            "items": [
                {
                    "source_ref": "experience:rainy-bus-stop",
                    "source_slice": "recent_self_experiences",
                    "authority": "experience",
                    "text": "两周前傍晚在望江校门公交站避雨，碰到一只蹭裤腿的橘猫",
                    "occurred_to": "2026-10-30T18:20:00+08:00",
                    "shared_in_chat": False,
                },
                {
                    "source_ref": "dialogue-episode:old-september-chat",
                    "source_slice": "recent_dialogue",
                    "authority": "dialogue_record",
                    "text": "一段聊天：\n[09-20 21:15] 他：我今天在食堂二楼点了碗红油抄手结果辣得猛灌冰水\n[09-20 21:16] 我：谁让你非选特辣",
                    "occurred_to": "2026-09-20T21:16:00+08:00",
                    "importance_bp": 4800,
                },
                {
                    "source_ref": "dialogue-episode:landmark-october-promise",
                    "source_slice": "recent_dialogue",
                    "authority": "dialogue_record",
                    "text": "一段聊天：\n[10-01 23:00] 他：等答辩完一定来成都请你吃火锅",
                    "occurred_to": "2026-10-01T23:00:00+08:00",
                    "importance_bp": 7800,
                },
            ]
        },
        "selected_recall": {
            "items": [
                {
                    "source_ref": "dialogue-episode:recalled-september-detail",
                    "source_slice": "recent_dialogue",
                    "authority": "dialogue_record",
                    "text": "一段聊天：\n[09-18 19:00] 他：那天在机房调代码调到十一点才回寝室",
                    "occurred_to": "2026-09-18T19:00:00+08:00",
                }
            ]
        },
    }
    lived = _rendered_lived_moment(materials, datetime.fromisoformat(now_iso), actor_ref="agent:companion")
    assert lived is not None
    assert "近期活法与心气：最近喝不惯太甜的奶茶，更偏爱微苦的热美式" in lived
    assert "平时对他的了解与喜好印象：他嘴上总说摆烂，其实赶起实验死线比谁都较真，还不爱吃香菜" in lived
    assert "脑海顺带闪过的旧事：两周前傍晚在望江校门公交站避雨，碰到一只蹭裤腿的橘猫" in lived
    lived_no_ep = _rendered_lived_moment(
        {"memory_understandings": materials["memory_understandings"]},
        datetime.fromisoformat(now_iso),
        actor_ref="agent:companion",
    )
    assert lived_no_ep is not None
    assert "被勾起的你们旧话头/小梗：上次把把子肉听成肘子肉被他笑了半天，还欠他一顿夜宵" in lived_no_ep
    packet = {
        "current_trigger_message": {"text": "最近降温好快"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": now_iso},
            "materials": {**materials, "lived_moment": lived},
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "experience:rainy-bus-stop",
                "S02": "dialogue-episode:old-september-chat",
                "S03": "dialogue-episode:landmark-october-promise",
                "S04": "dialogue-episode:recalled-september-detail",
            },
            "world_claim_source_refs": {
                "past_world": ["S01"],
                "shared_history": ["S02", "S03", "S04"],
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    shortcuts = {
        s["alias"]: s for s in bounded["context_window"]["citable_memory_shortcuts"]
    }
    assert shortcuts["S02"].get("faded_grain") is True
    assert shortcuts["S02"]["when_local"] == "个把月前的模糊印象"
    assert "久远模糊印象，需 recall 细想" in shortcuts["S02"]["preview"]
    assert "谁让你非选特辣" not in shortcuts["S02"]["preview"]
    assert shortcuts["S03"].get("faded_grain") is None
    assert "火锅" in shortcuts["S03"]["preview"]
    assert shortcuts["S04"].get("faded_grain") is None
    assert "十一点才回寝室" in shortcuts["S04"]["preview"]
    tree = bounded["context_window"]["memory_tree"]
    assert any(item.startswith("[S02] (模糊印象)") for item in tree.get("layer_3_deep", []))
def test_unsettled_pending_occurrences_aspiration_tension_and_recallable_own_messages() -> None:
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from companion_daemon.world_v2.character_interior.contracts import (
        _rendered_lived_moment,
        chat_disclosure_ledger_scope,
        compile_chat_disclosure_ledger,
    )
    from companion_daemon.world_v2.expression_draft import (
        ExpressionDraft,
        ExpressionDraftCapabilities,
        normalize_expression_draft_wire,
        validate_expression_draft_capabilities,
    )
    now_dt = datetime.fromisoformat("2026-11-11T16:00:00+08:00")
    materials = {
        "chat_disclosure_ledger": {"all_companion_texts": ["今天下午好困"]},
        "pending_world_occurrences": [
            {"premise": "投去校刊的散文初审还没出名单"},
            {"description": "宿舍楼下快递柜取件码一直没刷出来"},
        ],
        "aspirations": {
            "items": [
                {
                    "status": "active",
                    "text": "想周末去旧书市淘本绝版诗集",
                    "tension_summary": "月底生活费有点紧怕超支",
                }
            ]
        },
    }
    lived = _rendered_lived_moment(materials, now_dt, actor_ref="agent:companion")
    assert lived is not None
    assert "投去校刊的散文初审还没出名单（私下未在聊天提过）" in lived
    assert "宿舍楼下快递柜取件码一直没刷出来（私下未在聊天提过）" in lived
    assert "想周末去旧书市淘本绝版诗集（还在纠结：月底生活费有点紧怕超支）（私下心愿未在聊天提过）" in lived
    proj = SimpleNamespace(
        logical_time=now_dt,
        execution_receipts=(
            SimpleNamespace(
                action_id="act:recent-own",
                observed_state="provider_accepted",
                provider_ref="platform:message_id:88001",
                received_at=now_dt - timedelta(seconds=35),
            ),
            SimpleNamespace(
                action_id="act:expired-own",
                observed_state="provider_accepted",
                provider_ref="platform:message_id:88000",
                received_at=now_dt - timedelta(seconds=180),
            ),
        ),
        stored_message_payloads={
            "pay:recent": "哎呀打错字了是周六",
            "pay:expired": "三分多钟前发的老消息",
        },
        proposal_audits=(),
        expression_plan_manifests=(
            SimpleNamespace(
                proposal_id="prop:0",
                acceptance_event_ref="ev:0",
                beats=(SimpleNamespace(action_id="act:expired-own", payload_ref="pay:expired", text=None),),
            ),
            SimpleNamespace(
                proposal_id="prop:1",
                acceptance_event_ref="ev:1",
                beats=(SimpleNamespace(action_id="act:recent-own", payload_ref="pay:recent", text=None),),
            ),
        ),
        minimal_reply_manifests=(),
    )
    ledger = compile_chat_disclosure_ledger(proj)
    assert [m["message_id"] for m in ledger.recallable_own_messages] == ["88001"]
    caps = ExpressionDraftCapabilities(
        profile_id="expression:qq-napcat.1",
        modalities=("text", "typing"),
        max_beats=8,
        max_later_beats=2,
        reaction_options=(),
        sticker_options=(),
        media_request_mode="unavailable",
    )
    with chat_disclosure_ledger_scope(ledger):
        bounded = bounded_inbound_context(
            {
                "current_trigger_message": {"text": "周几呀？"},
                "inner_life_snapshot": {
                    "cursor": {"logical_time": now_dt.isoformat()},
                    "materials": {
                        "conversation": {
                            "entries": [{"line": "我（刚才）：[CQ:recall,id=777]"}]
                        }
                    },
                },
            }
        )
        assert bounded["context_window"]["recallable_own_messages"][0]["message_id"] == "88001"
        assert bounded["inner_life_snapshot"]["materials"]["conversation"]["entries"][0]["line"] == (
            "我（刚才）：[撤回了刚才发的一条消息]"
        )
        import json as _json
        import pytest
        valid_wire = normalize_expression_draft_wire(
            {
                "timing_choice": "now",
                "stance": "casual",
                "brief_rationale": "撤回刚才打错字的那句重说",
                "beats": [
                    {"recall_message_id": "88001"},
                    {"modality": "text", "text": "不对不对，是周日！"},
                ],
            }
        )
        valid_draft = ExpressionDraft.model_validate_json(_json.dumps(valid_wire))
        validate_expression_draft_capabilities(
            draft=valid_draft,
            capabilities=caps,
            provider_message_id="user-msg-999",
        )
        bad_wire = normalize_expression_draft_wire(
            {
                "timing_choice": "now",
                "stance": "casual",
                "brief_rationale": "试图撤回别人的消息",
                "beats": [{"recall_message_id": "user-msg-999"}],
            }
        )
        bad_draft = ExpressionDraft.model_validate_json(_json.dumps(bad_wire))
        with pytest.raises(ValueError, match="2-minute recall window"):
            validate_expression_draft_capabilities(
                draft=bad_draft,
                capabilities=caps,
                provider_message_id="user-msg-999",
            )
def test_cross_day_companion_utterance_retention_inner_narrative_and_schedule_dedup() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    repeated_schedule = (
        "华东师大校园学期日常安排：周二上午八点至十一点四十在一教204上中国现代文学史，"
        "下午两点在图书馆三楼古籍阅览室整理卡片，傍晚去丽娃河边散步。"
    )
    packet = {
        "current_trigger_message": {"text": "前天我跟你说我感冒的时候你回了我啥来着？"},
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "cursor": {"logical_time": "2026-11-12T12:00:00Z"},
            "materials": {
                "conversation": [
                    "他（2 天前）：我好像有点感冒发烧了",
                    "我（2 天前）：那你赶紧吃点药去睡一觉，别硬撑着熬夜",
                    "他（1 天前）：退烧了好多啦",
                    "我（1 天前）：退了就好，今天还敢喝冰水吗",
                    "我（10 分钟前）：刚下课回宿舍",
                    "我（5 分钟前）：外面风好大",
                ],
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "counterpart",
                            "text": "我好像有点感冒发烧了",
                            "dialogue_id": "u-day2",
                            "occurred_at": "2026-11-10T10:00:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "那你赶紧吃点药去睡一觉，别硬撑着熬夜",
                            "dialogue_id": "c-day2",
                            "occurred_at": "2026-11-10T10:01:00Z",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "退烧了好多啦",
                            "dialogue_id": "u-day1",
                            "occurred_at": "2026-11-11T10:00:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "退了就好，今天还敢喝冰水吗",
                            "dialogue_id": "c-day1",
                            "occurred_at": "2026-11-11T10:01:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "刚下课回宿舍",
                            "dialogue_id": "c-now1",
                            "occurred_at": "2026-11-12T11:50:00Z",
                        },
                        {
                            "speaker": "companion",
                            "text": "外面风好大",
                            "dialogue_id": "c-now2",
                            "occurred_at": "2026-11-12T11:55:00Z",
                        },
                    ],
                },
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": "exp:sched:1",
                            "text": "林晚让知栀去出具确认单，共用提交权限注销，不再处于待确认状态。",
                            "content": {
                                "world_consequence": {
                                    "environment": {
                                        "text": repeated_schedule,
                                        "proof_refs": ["p1", "p2"],
                                    }
                                }
                            },
                        }
                    ]
                },
                "week_diary": {
                    "items": [
                        {
                            "source_ref": "diary:sched:1",
                            "content": {
                                "world_consequence": {
                                    "environment": {
                                        "text": repeated_schedule,
                                        "proof_refs": ["p1"],
                                    }
                                }
                            },
                        }
                    ]
                },
                "world_planning": {
                    "items": [
                        {
                            "source_ref": "plan:sched:1",
                            "world_consequence": {
                                "environment": {
                                    "text": repeated_schedule,
                                    "proof_refs": ["p1"],
                                }
                            },
                        }
                    ]
                },
                "perception": [
                    {
                        "influence_id": "perc:bili:cat",
                        "accepted_at": "2026-11-12T11:30:00Z",
                        "headline": "小猫揣手晒太阳",
                        "channel": {"access_summary": "x" * 500},
                        "attended_context_refs": ["r1"],
                        "behavior_suggestion": "none",
                    }
                ],
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "exp:sched:1"},
            "world_claim_source_refs": {"past_world": ["S01"]},
        },
    }
    first_pass = present_context_evidence(packet)
    bounded = bounded_inbound_context(first_pass)
    live_win = bounded["current_trigger_message"]["live_chat_window"]
    assert "我（2 天前）：那你赶紧吃点药去睡一觉，别硬撑着熬夜" in live_win
    assert "我（1 天前）：退了就好，今天还敢喝冰水吗" in live_win
    narrative = bounded["context_window"].get("inner_continuity_narrative", "")
    assert "我自己手头正经历的事：" in narrative
    assert "知栀" not in narrative
    assert "出具确认单" not in narrative
    assert "给个准信" in narrative
    compacted = compact_slim4_inbound_wire(bounded)
    mats = compacted["inner_life_snapshot"]["materials"]
    assert "channel" not in mats["perception"][0]
    assert (
        mats["week_diary"]["items"][0]["content"]["world_consequence"]["environment"]["text"]
        == "（同近期日程记录）"
    )
    assert (
        mats["world_planning"]["items"][0]["world_consequence"]["environment"]["text"]
        == "（同近期日程记录）"
    )


def test_bounded_inbound_context_surfaces_unanswered_prior_counterpart_tail():
    packet = {
        "current_trigger_message": {
            "dialogue_id": "d_cur",
            "text": "👀",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-12T20:00:00+08:00"},
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "昨天忙得脚不沾地，刚喘口气",
                            "dialogue_id": "d1",
                            "occurred_at": "2026-11-12T10:00:00+08:00",
                        },
                        {
                            "speaker": "counterpart",
                            "text": "一觉睡到下午嘻嘻",
                            "dialogue_id": "d2",
                            "occurred_at": "2026-11-12T15:00:00+08:00",
                            "continuity_reasons": ["recent"],
                        },
                        {
                            "speaker": "counterpart",
                            "text": "你们每周都有旧书市场吗",
                            "dialogue_id": "d3",
                            "occurred_at": "2026-11-12T15:01:00+08:00",
                            "continuity_reasons": ["recent"],
                        },
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "👀",
                        "dialogue_id": "d_cur",
                        "occurred_at": "2026-11-12T20:00:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
    }
    bounded = bounded_inbound_context(packet)
    cur = bounded["current_trigger_message"]
    assert cur["unanswered_prior_counterpart_messages"] == [
        "一觉睡到下午嘻嘻",
        "你们每周都有旧书市场吗",
    ]
    assert "你们每周都有旧书市场吗" in cur["current_inner_moment"]


def test_prehistory_trace_mismatch_and_local_clock_anchor_in_current_inner_moment():
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    def _pkt(msg: str) -> dict:
        return {
            "current_trigger_message": {
                "dialogue_id": "d_cur",
                "text": msg,
            },
            "inner_life_snapshot": {
                "cursor": {"logical_time": "2026-11-18T09:35:00+08:00"},
                "materials": {
                    "lived_moment": "今天已经过的：文献检索课中途投影仪坏了三分钟。",
                    "recent_dialogue": {
                        "stable_turns": [
                            {
                                "speaker": "companion",
                                "text": "前两天去旧书店淘了两本散文集",
                                "dialogue_id": "d1",
                                "occurred_at": "2026-11-16T15:00:00+08:00",
                            }
                        ],
                        "volatile_last_turn": {
                            "speaker": "counterpart",
                            "text": msg,
                            "dialogue_id": "d_cur",
                            "occurred_at": "2026-11-18T09:35:00+08:00",
                            "continuity_reasons": ["current_turn"],
                        },
                    },
                },
            },
        }

    normal = bounded_inbound_context(_pkt("早啊，今天起这么早"))
    assert "此刻时间：09:35（上午）" in normal["current_trigger_message"]["current_inner_moment"]
    assert "epistemic_prior_knowledge_mismatch" not in normal["current_trigger_message"]

    normal_class = bounded_inbound_context(_pkt("上午啥课啊，这么折腾"))
    assert "epistemic_prior_knowledge_mismatch" not in normal_class["current_trigger_message"]

    unshared_prehistory = bounded_inbound_context(
        _pkt("话说你们校刊以前是不是出过那种印错字的乌龙")
    )
    mismatch = unshared_prehistory["current_trigger_message"].get(
        "epistemic_prior_knowledge_mismatch", ""
    )
    assert "信息差提醒：" in mismatch
    assert "校刊" in mismatch
    assert "第一反应是懵住" not in mismatch and "追问他从哪儿听说" not in mismatch
    assert unshared_prehistory["current_trigger_message"]["current_inner_moment"].startswith(
        "信息差提醒："
    )


def test_multidimensional_resonance_epistemic_masking_and_cross_month_arc_retention():
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    cross_month_arc = (
        "起初合办交换摊时觉得她认真靠得住，谁知十月排表时连续两次放鸽子失联害我熬夜顶场，"
        "后来大吵一架虽表面和好，如今心里对口头答应的事总多存一分戒备，既念旧情又怕再重蹈覆辙"
    )
    dilemma_pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_dil",
            "text": "社团聚餐结账时发现少了一百多块钱，大家都在低头看手机，我纠结要不要先垫上",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-18T20:10:00+08:00"},
            "materials": {
                "lived_moment": "刚忙完社团摊位分工，心里有点累又纠结要不要催搭档进度。",
                "memory_understandings": [
                    {
                        "facet": "relational_habit",
                        "status": "active",
                        "summary": cross_month_arc,
                    }
                ],
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": "exp:unshared-cost",
                            "shared_in_chat": False,
                            "text": "昨天买文具时发现比预算多花了几十块钱",
                        }
                    ]
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "下午刚回宿舍歇着",
                            "dialogue_id": "d_pre",
                            "occurred_at": "2026-11-18T17:00:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "社团聚餐结账时发现少了一百多块钱，大家都在低头看手机，我纠结要不要先垫上",
                        "dialogue_id": "d_dil",
                        "occurred_at": "2026-11-18T20:10:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
    }
    dil_out = bounded_inbound_context(dilemma_pkt)
    assert "epistemic_prior_knowledge_mismatch" not in dil_out["current_trigger_message"]
    dil_atlas = dil_out["context_window"]["core_life_atlas"]
    assert any(
        line.startswith("[过往抉择参照:") and ("闷亏" in line or "面子" in line)
        for line in dil_atlas.get("prehistory_story_clusters", ())
    )
    assert any(
        "如今心里对口头答应的事总多存一分戒备" in m
        for m in dil_atlas.get("shared_history_and_relationship_milestones", ())
    )

    dessert_pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_des",
            "text": "你毕业那年在甜品店打工是不是还把芒果雪冰洒客人袖子上自己赔钱了",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-18T20:15:00+08:00"},
            "materials": {
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "prehistory-record:celia-vivid-panorama-20y.h48_part_time_dessert_spill_shave_ice_event",
                            "epistemic_scope": "past_world",
                            "shared_in_chat": False,
                            "occurred_from": "2024-07-10T00:00:00+08:00",
                            "text": "毕业去甜品店打零工手滑把芒果雪冰洒客人白衣袖子上，死要面子自扣补贴赔干洗费，那周啃了五天白水挂面。",
                        }
                    ]
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "今天回宿舍歇着了",
                            "dialogue_id": "d0",
                            "occurred_at": "2026-11-18T18:00:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "你毕业那年在甜品店打工是不是还把芒果雪冰洒客人袖子上自己赔钱了",
                        "dialogue_id": "d_des",
                        "occurred_at": "2026-11-18T20:15:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "prehistory-record:celia-vivid-panorama-20y.h48_part_time_dessert_spill_shave_ice_event"
            },
            "world_claim_source_refs": {"past_world": ["S01"]},
        },
    }
    des_out = bounded_inbound_context(dessert_pkt)
    assert "信息差提醒：" in des_out["current_trigger_message"].get(
        "epistemic_prior_knowledge_mismatch", ""
    )
    des_shortcuts = des_out["context_window"].get("citable_memory_shortcuts", ())
    assert des_shortcuts
    assert "啃了五天白水挂面" not in des_shortcuts[0]["preview"]
    assert "细节暂收在心底" in des_shortcuts[0]["preview"]
    assert all(
        "啃" not in line and "挂面" not in line and "白面条" not in line
        for line in des_out["context_window"]["core_life_atlas"].get(
            "prehistory_story_clusters", ()
        )
    )

    from companion_daemon.world_v2.autobiographical_traces import match_causal_arc_resonance
    from companion_daemon.world_v2.plugins.memory_atlas import _strip_memory_boilerplate_prefix

    # First-person conversion closure for DB-compiled third-person prehistory scenes
    third_p_scene = "大橘连眼皮都懒得掀，反倒把她散下来滑在肩头的红皮筋扒拉掉地上，留她在门口笑得直拍大腿。九岁的知栀逗猫最拿手。"
    converted_scene = _strip_memory_boilerplate_prefix(third_p_scene, first_person_prehistory=True)
    assert "她" not in converted_scene and "知栀" not in converted_scene and "红皮筋" in converted_scene

    # 6D state-driven resonance without lexical overlap on surface query
    state_arcs = match_causal_arc_resonance(
        "在干嘛呢",
        active_affect_dims=("hurt", "resentment"),
        silence_gap_hours=26.0,
        relational_asymmetry=True,
    )
    assert state_arcs and int(state_arcs[0]["score_bp"]) >= 1400

    # Turn-1 epistemic masking ALSO covers 脑海顺带闪过的旧事 in lived_moment / current_inner_moment & parent arc
    dessert_with_flash_pkt = json.loads(json.dumps(dessert_pkt, ensure_ascii=False))
    dessert_with_flash_pkt["inner_life_snapshot"]["materials"]["lived_moment"] = (
        "此刻时间：20:15（晚上）。脑海顺带闪过的旧事：刚进甜品店打工手滑把大半坨芒果雪冰洒客人袖子上自扣工钱啃了五天白水挂面"
        "（过往经历，从未在聊天提过，仅心头自然闪回，是否顺势提起完全由你决定）。"
    )
    des_flash_out = bounded_inbound_context(dessert_with_flash_pkt)
    assert "啃了五天白水挂面" not in str(
        des_flash_out["inner_life_snapshot"]["materials"].get("lived_moment", "")
    )
    assert "啃了五天白水挂面" not in des_flash_out["current_trigger_message"].get(
        "current_inner_moment", ""
    )
    assert all(
        "打零工手滑" not in node and "白水挂面" not in node and "自扣补贴" not in node
        for nodes in (des_flash_out["context_window"].get("memory_tree") or {}).values()
        for node in nodes
    )

    # Street observation mentioning everyday noun "铁门" must NOT false-trigger epistemic mismatch
    street_cat_pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_cat",
            "text": "刚才在路边看到一只胖得卡在铁门缝里的三花猫，蹬了半天腿才挤过去",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-18T20:20:00+08:00"},
            "materials": {
                "lived_moment": "刚在宿舍泡好热茶歇会儿。",
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": "exp:cat-iron-gate",
                            "shared_in_chat": False,
                            "text": "早上路过老教学楼大铁门时看见门卫大叔在修门栓",
                        }
                    ]
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "刚回宿舍歇着",
                            "dialogue_id": "d_pre_cat",
                            "occurred_at": "2026-11-18T19:00:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "刚才在路边看到一只胖得卡在铁门缝里的三花猫，蹬了半天腿才挤过去",
                        "dialogue_id": "d_cat",
                        "occurred_at": "2026-11-18T20:20:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
    }
    street_out = bounded_inbound_context(street_cat_pkt)
    assert "epistemic_prior_knowledge_mismatch" not in street_out["current_trigger_message"]

    # Cross-month self_understandings / NPC arcs survive even when >6 recent daily experience fragments exist
    crowded_pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_crowd",
            "text": "这周末那个跨校活动你打算怎么弄",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-18T20:30:00+08:00"},
            "materials": {
                "lived_moment": "正琢磨周末安排。",
                "memory_understandings": [
                    {
                        "facet": "private_self",
                        "status": "active",
                        "summary": "起初林晚把值班推给我我总硬着头皮答应，十月两次熬夜顶场吃闷亏大吵一架后，如今对免费兜底越来越犹豫，既念室友面子又不想再误了自己的接稿安排",
                    }
                ],
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": f"exp:noise-{i}",
                            "shared_in_chat": False,
                            "text": f"今天日常第{i}件小事去食堂买豆浆顺手逛了趟超市买了包纸巾{i * 17}",
                        }
                        for i in range(1, 8)
                    ]
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "刚吃完晚饭",
                            "dialogue_id": "d_pre_cr",
                            "occurred_at": "2026-11-18T18:30:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "这周末那个跨校活动你打算怎么弄",
                        "dialogue_id": "d_crowd",
                        "occurred_at": "2026-11-18T20:30:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {f"S{i:02d}": f"exp:noise-{i}" for i in range(1, 8)},
            "world_claim_source_refs": {"current_world": [f"S{i:02d}" for i in range(1, 8)]},
        },
    }
    crowded_out = bounded_inbound_context(crowded_pkt)
    crowded_arcs = crowded_out["context_window"]["core_life_atlas"].get(
        "active_life_arcs_and_recent_clusters", ()
    )
    assert any("如今对免费兜底越来越犹豫" in line for line in crowded_arcs)


def test_undelivered_unknown_companion_messages_filtered_from_dialogue_and_conversation() -> None:
    from companion_daemon.world_v2.character_interior.contracts import _rendered_conversation

    ghost_ref = "dialogue:proactive:ghost-1"
    delivered_ref = "dialogue:proactive:real-1"
    pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_cur",
            "text": "在干嘛呢",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-18T22:55:00+08:00"},
            "materials": {
                "conversation": {
                    "contract": "conversation-view.1",
                    "entries": [
                        {"source_ref": ghost_ref, "line": "我（昨天）：没发出去的旧草稿"},
                        {"source_ref": delivered_ref, "line": "我（3小时前）：真发出去的话"},
                        {"source_ref": "d_cur", "line": "他：在干嘛呢"},
                    ],
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "dialogue_id": ghost_ref,
                            "speaker": "companion",
                            "delivery_state": "unknown",
                            "text": "没发出去的旧草稿",
                            "occurred_at": "2026-11-17T09:50:00+08:00",
                        },
                        {
                            "dialogue_id": delivered_ref,
                            "speaker": "companion",
                            "delivery_state": "delivered",
                            "text": "真发出去的话",
                            "occurred_at": "2026-11-18T19:55:00+08:00",
                        },
                    ],
                    "volatile_last_turn": {
                        "dialogue_id": "d_cur",
                        "speaker": "counterpart",
                        "delivery_state": "observed",
                        "text": "在干嘛呢",
                        "occurred_at": "2026-11-18T22:55:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
    }
    rendered = _rendered_conversation(
        {"recent_dialogue": pkt["inner_life_snapshot"]["materials"]["recent_dialogue"]["stable_turns"]}
    )
    assert all("没发出去的旧草稿" not in line for line in rendered)
    assert any("真发出去的话" in line for line in rendered)

    out = bounded_inbound_context(pkt)
    mats = out["inner_life_snapshot"]["materials"]
    stable_texts = [t["text"] for t in mats["recent_dialogue"]["stable_turns"]]
    assert "没发出去的旧草稿" not in stable_texts
    assert "真发出去的话" in stable_texts
    live_win = out["current_trigger_message"].get("live_chat_window", [])
    assert all("没发出去的旧草稿" not in line for line in live_win)
    assert any("真发出去的话" in line for line in live_win)


def test_ordinary_dinner_greeting_does_not_false_trigger_epistemic_mismatch_and_followed_topic_stops_repeating():
    from datetime import datetime
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
        _walking_in_counterpart_recent_life,
    )

    pkt = {
        "current_trigger_message": {
            "dialogue_id": "d_din",
            "text": "咋样，饭吃完了没，刚刚半天没动静还以为你掉食堂锅里了",
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-19T19:09:00+08:00"},
            "materials": {
                "lived_moment": "此刻时间：19:09（晚上）。",
                "automatic_prefetch": {
                    "items": [
                        {
                            "source_ref": "prehistory-record:celia-expanded-university-u15",
                            "epistemic_scope": "past_world",
                            "shared_in_chat": False,
                            "text": "晚饭吃完回宿舍和周祺商量闲置交换摊的排班，结果半夜因为灯没关红脸吵了一架。",
                        }
                    ]
                },
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "speaker": "companion",
                            "text": "那我在食堂找个亮堂点的地方打完饭再拍",
                            "dialogue_id": "d0",
                            "occurred_at": "2026-11-19T18:15:00+08:00",
                        }
                    ],
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "咋样，饭吃完了没，刚刚半天没动静还以为你掉食堂锅里了",
                        "dialogue_id": "d_din",
                        "occurred_at": "2026-11-19T19:09:00+08:00",
                        "continuity_reasons": ["current_turn"],
                    },
                },
            },
        },
    }
    out = bounded_inbound_context(pkt)
    assert "epistemic_prior_knowledge_mismatch" not in out["current_trigger_message"]
    assert "信息差提醒：" not in out["current_trigger_message"].get("current_inner_moment", "")

    # Once companion has already followed up on a recent counterpart topic, do not re-inject it via followed_snippets
    care = _walking_in_counterpart_recent_life(
        relevant_facts=[
            {
                "subject_ref": "user:counterpart",
                "predicate_code": "status.health",
                "text": "昨天下午去看牙医拔了智齿脸肿了",
                "occurred_at": "2026-11-18T15:00:00+08:00",
            }
        ],
        materials={
            "recent_dialogue": [
                {
                    "speaker": "companion",
                    "text": "你昨天去看牙医拔智齿，今天脸还肿着没？",
                    "occurred_at": "2026-11-19T18:00:00+08:00",
                },
                {
                    "speaker": "counterpart",
                    "text": "早消肿啦翻篇了",
                    "occurred_at": "2026-11-19T18:05:00+08:00",
                },
            ]
        },
        logical_time=datetime.fromisoformat("2026-11-19T19:10:00+08:00"),
    )
    assert care is None or "拔了智齿" not in care




