"""Unit & integration tests for conversational reply splitting, period trim, and decoupled replyer."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import httpx
import pytest

from companion_daemon.llm import DeepSeekChatModel
from companion_daemon.world_v2.character_interior.inbound_author import _InboundCharacterAuthor
from companion_daemon.world_v2.character_interior.reply_post_process import (
    post_process_expression_draft,
    split_conversational_messages,
    strip_casual_trailing_period,
)
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.visible_independent_review_configuration import GroundedVisibleReviewer
from test_production_turn_application import NOW, _config, _DeliveredTransport, _Identities, _Router
from test_slim_atomic_author import _CurrentSlimHTTP, _slim
from test_whole_candidate_author import _inbound
from world_v2_application import (
    build_sqlite_world_v2_test_application,
    compose_fixture_character_interior,
)


def test_strip_casual_trailing_period_preserves_question_bang_ellipsis_and_stickers():
    assert strip_casual_trailing_period("先吃点清淡的吧。") == "先吃点清淡的吧"
    assert strip_casual_trailing_period("你晚上还出门吗？") == "你晚上还出门吗？"
    assert strip_casual_trailing_period("真的假的！") == "真的假的！"
    assert strip_casual_trailing_period("无语死了。。") == "无语死了。。"
    assert strip_casual_trailing_period("[sticker:hug]") == "[sticker:hug]"
    assert strip_casual_trailing_period("链接放这 https://example.com/a.") == "链接放这 https://example.com/a."


def test_split_conversational_messages_respects_quotes_urls_and_budget():
    split = split_conversational_messages(
        ("先吃点清淡的吧。我下午也要去超市一趟，你要不要我顺便帮你带瓶电解质水？",),
        max_bubbles=4,
    )
    assert split == (
        "先吃点清淡的吧。",
        "我下午也要去超市一趟，你要不要我顺便帮你带瓶电解质水？",
    )

    quoted = split_conversational_messages(
        ('他刚刚发消息说“先别出门。外面在下大雨”。那我干脆等雨停了再去买奶茶！',),
        max_bubbles=4,
    )
    assert quoted == (
        '他刚刚发消息说“先别出门。外面在下大雨”。',
        "那我干脆等雨停了再去买奶茶！",
    )

    with_url_and_decimal = split_conversational_messages(
        ("温度设到1.3效果挺自然的。你可以看看 https://example.com/v1.3/doc 再决定！",),
        max_bubbles=4,
    )
    assert with_url_and_decimal == (
        "温度设到1.3效果挺自然的。",
        "你可以看看 https://example.com/v1.3/doc 再决定！",
    )

    capped = split_conversational_messages(
        ("第一句先这样说吧。第二句接着补充。第三句继续问问你。第四句最后收个尾！",),
        max_bubbles=2,
    )
    assert len(capped) == 2


def test_post_process_expression_draft_preserves_said_as_nontext_and_silent():
    shaped = post_process_expression_draft(
        {
            "timing_choice": "now",
            "beats": [
                {"modality": "reaction", "reaction_id": "1"},
                {"modality": "text", "text": "先吃点清淡的吧。我下午也顺便去趟超市，要我带瓶水吗？"},
                {"modality": "text", "text": "那我们就这么说定了。"},
            ],
            "private_turn_state": {
                "affect": "no_change",
                "matters_bp": {},
                "we_are": "close_friend",
                "calling_it": "死党",
                "said_as": "那我们就这么说定了。",
            },
        },
        max_bubbles=4,
    )
    assert shaped["beats"] == [
        {"modality": "reaction", "reaction_id": "1"},
        {"modality": "text", "text": "先吃点清淡的吧"},
        {"modality": "text", "text": "我下午也顺便去趟超市，要我带瓶水吗？"},
        {"modality": "text", "text": "那我们就这么说定了。"},
    ]

    silent = {
        "timing_choice": "silent",
        "beats": [],
    }
    assert post_process_expression_draft(silent) == silent


class _DecoupledHTTP(_CurrentSlimHTTP):
    def __init__(self, *, first_payload: dict[str, object], stage2_response: object):
        super().__init__(first_payload=first_payload)
        self.stage2_response = stage2_response

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        messages = body.get("messages") or []
        sys_text = str(messages[0].get("content") or "") if messages else ""
        if "口语化顺气" in sys_text:
            self.requests.append(body)
            if isinstance(self.stage2_response, Exception):
                raise self.stage2_response
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"role": "assistant", "content": json.dumps(self.stage2_response, ensure_ascii=False)}}
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 15, "total_tokens": 35},
                },
            )
        return await super().__call__(request)


async def _run_single_turn_with_author(tmp_path, monkeypatch, http: _CurrentSlimHTTP):
    monkeypatch.setenv("COMPANION_DISABLE_DEBUG_USAGE_LEDGER", "1")
    models = [
        DeepSeekChatModel(
            "offline-fixture",
            "https://fixture.invalid",
            "deepseek-v4-flash",
            thinking_enabled=False,
            transport=httpx.MockTransport(http),
        )
        for _ in range(2)
    ]
    capabilities = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(
        update={"private_turn_state_mode": "required"}
    )
    author = _InboundCharacterAuthor(
        flash_model=models[0],
        expression_capabilities=capabilities,
        require_explicit_authored_decision_fields=True,
        whole_candidate_mode=True,
        atomic_tool_envelope_version="slim4",
        inbound_context_window=True,
        visible_source_review_model=GroundedVisibleReviewer(source_model=models[1]),
        visible_source_review_version="25",
        reply_splitter_enabled=True,
        decoupled_replyer_enabled=True,
    )
    app = build_sqlite_world_v2_test_application(
        path=tmp_path / "reply-post.sqlite",
        config=replace(
            _config(),
            expression_capabilities=capabilities,
            expression_episode_mode="off",
            expression_action_kinds=capabilities.action_kinds,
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
        assert (await app.drain_actions_once()).status == "settled"
        evidence = app.export_replay_evidence()
        return outcome, evidence
    finally:
        app.close()
        await asyncio.gather(*(m.aclose() for m in models))


@pytest.mark.asyncio
async def test_inbound_author_runs_decoupled_replyer_and_splitter_preserving_appraisal(
    tmp_path, monkeypatch
):
    http = _DecoupledHTTP(
        first_payload={
            **_slim(),
            "feel": {"happy": "+1"},
            "messages": ["外面降温确实挺冷的。我等会打算去买杯热饮，你要不要顺便带一杯？"],
        },
        stage2_response={
            "messages": ["嘶，今晚是挺冷的。我待会去楼下买热饮，你要不要顺手带一杯？"],
        },
    )
    outcome, evidence = await _run_single_turn_with_author(tmp_path, monkeypatch, http)
    assert outcome.status == "action_authorized", outcome
    delivered = tuple(item.text for item in evidence.projection.stored_message_payloads)
    assert delivered == (
        "嘶，今晚是挺冷的",
        "我待会去楼下买热饮，你要不要顺手带一杯？",
    )
    assert any("口语化顺气" in str(r["messages"][0]["content"]) for r in http.requests)


@pytest.mark.asyncio
async def test_decoupled_replyer_fails_open_to_stage1_on_malformed_output(
    tmp_path, monkeypatch
):
    http = _DecoupledHTTP(
        first_payload={
            **_slim(),
            "messages": ["外面确实冷了。先添件衣服吧！"],
        },
        stage2_response={"unexpected_key": 123},
    )
    outcome, evidence = await _run_single_turn_with_author(tmp_path, monkeypatch, http)
    assert outcome.status == "action_authorized", outcome
    assert tuple(item.text for item in evidence.projection.stored_message_payloads) == (
        "外面确实冷了",
        "先添件衣服吧！",
    )


def test_extract_style_cues_reads_nested_context_window():
    from companion_daemon.world_v2.character_interior.reply_post_process import _extract_style_cues

    payload = json.dumps(
        {
            "context_window": {
                "spoken_style_anchors": [{"situation": "熬夜", "habit": "困死了快"}],
                "recent_jargon": [{"term": "ddl", "count": 2}],
            }
        },
        ensure_ascii=False,
    )
    cues = _extract_style_cues(payload)
    assert cues["spoken_style_anchors"] == [{"situation": "熬夜", "habit": "困死了快"}]
    assert cues["recent_jargon"] == [{"term": "ddl", "count": 2}]


@pytest.mark.asyncio
async def test_decoupled_replyer_sets_attributable_model_call_scope():
    from companion_daemon.llm import _MODEL_CALL_PURPOSE
    from companion_daemon.world_v2.character_interior.reply_post_process import (
        refine_expression_draft_with_decoupled_replyer,
    )
    from companion_daemon.world_v2.model_usage_budget import VISIBLE_INBOUND_PURPOSES

    seen_purposes: list[str] = []

    class _ScopeRecordingProvider:
        async def complete_json(self, messages, *, temperature: float):
            seen_purposes.append(_MODEL_CALL_PURPOSE.get())
            return json.dumps({"messages": ["行，周六见"]}, ensure_ascii=False)

    assert "decoupled_replyer" in VISIBLE_INBOUND_PURPOSES
    refined = await refine_expression_draft_with_decoupled_replyer(
        expression_draft={
            "timing_choice": "now",
            "beats": [{"modality": "text", "text": "好的，那我们周六见吧。"}],
        },
        provider=_ScopeRecordingProvider(),
        model_content_json="{}",
        temperature=1.0,
    )
    assert seen_purposes == ["decoupled_replyer"]
    assert refined["beats"] == [{"modality": "text", "text": "行，周六见"}]
