"""Comprehensive tests for Character Freedom Upgrades (Waves 1, 2, and 3):

- Wave 1A: timing_choice="silent" + come_back / revisit (inbound & proactive) + cooldown bypass
- Wave 1B: timing_choice="later" with voice & stickers through expression/payload/acceptance gates
- Wave 1C: 14 persistent affect dimensions (+guilt, jealousy, embarrassment, boredom, relief, curiosity)
- Wave 2A: Character-initiated active web search (Primary + Fallback, Mode A in-turn, Mode B two-stage,
           epistemic honesty framing, cooldown bypass, full snippet preservation in proactive prompt)
- Wave 2B: 12-source external perception registry (7 Bilibili partitions + 5 verified Chinese RSS)
- Wave 3:  Character-initiated named-NPC outreach via lightweight single-shot NpcEcology event-machine bridge
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest

from companion_daemon.world_v2.affect_target_bounds import (
    AFFECT_DIMENSIONS,
    ACUTE_RESET_AFFECT_DIMENSIONS,
    HEART_WORRY_AFFECT_DIMENSIONS,
    POSITIVE_BUILDUP_AFFECT_DIMENSIONS,
)
from companion_daemon.world_v2.character_interior.nl_first_wire import (
    conversation_nl_first_system_prompt,
    extract_nl_first_slim_envelope,
    parse_nl_first_response,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    _WorldStimulusAppraisalResult,
)
from companion_daemon.world_v2.expression_draft import (
    ExpressionBeatDraftChoice,
    ExpressionDraft,
    RevisitDraft,
)
from companion_daemon.world_v2.expression_payload_contract import (
    validate_materialized_expression_payload,
)
from companion_daemon.world_v2.external_world_perception.registry import (
    load_external_perception_source_registry,
)
from companion_daemon.world_v2.mood_view import MOOD_LABELS
from companion_daemon.world_v2.npc_outreach_store import (
    InMemoryCharacterNpcOutreachStore,
    SQLiteCharacterNpcOutreachStore,
    pop_pending_npc_outreach,
    stash_pending_npc_outreach,
)
from companion_daemon.world_v2.outreach_impulse_store import (
    InMemoryCharacterOutreachImpulseStore,
)
from companion_daemon.world_v2.present_prompt import (
    compile_slim_consider_payload,
)
from companion_daemon.world_v2.proactive_action import _proactive_opportunity_context
from companion_daemon.world_v2.web_search_executor import (
    WEB_SEARCH_FOLLOWUP_PREFIX,
    WebSearchBundle,
    WebSearchResultItem,
    execute_character_web_search,
    format_web_search_followup_thought,
    pop_pending_web_search_followup,
    render_web_search_pass1b_prompt,
    stash_pending_web_search_followup,
)


NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


class _StubPass2Provider:
    def __init__(self, response_obj: dict[str, object]) -> None:
        self._raw = json.dumps(response_obj, ensure_ascii=False)
        self.calls: list[list[dict[str, str]]] = []

    async def complete_json(self, messages: list[dict[str, str]], *, temperature: float = 0.0) -> str:
        self.calls.append(messages)
        return self._raw


# ---------------------------------------------------------------------------
# Wave 1A: silent + come_back / revisit
# ---------------------------------------------------------------------------


def test_wave1a_silent_with_come_back_compiles_into_silent_revisit() -> None:
    slim = {
        "my_state": "刚下课有点累，先不想马上回，过会儿洗完澡再看看。",
        "my_stance": "现在不想敷衍回他，留个念头过会儿再想。",
        "messages": [],
        "world_claims": [],
        "come_back": {"thought": "洗完澡看看要不要回他刚才那句", "after_seconds": 1800},
    }
    compiled = compile_slim_consider_payload(slim, allow_nontext=True)
    assert compiled is not None
    expr = compiled["expression_draft"]
    assert expr["timing_choice"] == "silent"
    assert expr["beats"] == []
    assert expr["revisit"] is not None
    assert expr["revisit"]["thought"] == "洗完澡看看要不要回他刚才那句"
    assert expr["revisit"]["wait_seconds"] == 1800

    draft = ExpressionDraft.model_validate(
        {
            "timing_choice": "silent",
            "beats": (),
            "revisit": RevisitDraft(
                thought="洗完澡看看要不要回他刚才那句",
                wait_seconds=1800,
                expires_after_seconds=3600,
            ),
            "brief_rationale": "先不回，洗完澡再想想",
            "stance": "quiet",
        }
    )
    assert draft.revisit is not None
    assert draft.revisit.thought == "洗完澡看看要不要回他刚才那句"


# ---------------------------------------------------------------------------
# Wave 1B: later + voice & stickers
# ---------------------------------------------------------------------------


def test_wave1b_later_allows_voice_and_sticker_payloads() -> None:
    slim = {
        "my_state": "等两分钟再发条语音加个表情包逗他",
        "my_stance": "故意晾一会儿",
        "messages": [
            {"voice": "（刚喝完水）喂，你也太能拖了吧"},
            {"sticker_id": "qq-face:179"},
        ],
        "world_claims": [],
        "later": 120,
    }
    compiled = compile_slim_consider_payload(slim, allow_nontext=True)
    assert compiled is not None
    expr = compiled["expression_draft"]
    assert expr["timing_choice"] == "later"
    assert expr["delay_seconds"] == 120
    assert expr["beats"][0]["modality"] == "text"
    assert expr["beats"][0]["text"].startswith("[CQ:voice]")
    assert expr["beats"][1] == {"modality": "sticker", "sticker_id": "qq-face:179"}

    # Validate materialized payload for deferred sticker (action_kind="followup")
    sticker_body = json.dumps(
        {"sticker_id": "qq-face:179", "version": "expression-sticker.1"},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    validate_materialized_expression_payload(
        action_kind="followup",
        content_type="application/vnd.world-v2.sticker+json",
        body=sticker_body,
        expected_provider_message_id=None,
    )

    # ExpressionDraft also accepts later with sticker + voice beats
    draft = ExpressionDraft(
        timing_choice="later",
        delay_seconds=120,
        expires_after_seconds=600,
        beats=(
            ExpressionBeatDraftChoice(modality="text", text="[CQ:voice]晚点说"),
            ExpressionBeatDraftChoice(modality="sticker", sticker_id="qq-face:179"),
        ),
        brief_rationale="过两分钟再发语音和表情包",
        stance="relaxed",
    )
    assert len(draft.beats) == 2


@pytest.mark.asyncio
async def test_wave1b_nl_first_allows_later_with_voice_and_sticker() -> None:
    packet: dict[str, object] = {
        "expression_capabilities": {
            "sticker_options": {"qq-face:179": "doge"},
        },
        "expression_hard_boundaries": {"world_claim_source_refs": {}},
        "appraisal_affect_hard_boundaries": {"active_affect_heads": []},
        "inner_life_snapshot": {"materials": {}},
    }
    raw_p1 = (
        "【第一反应】\n先晾他一会儿再发语音加狗头\n"
        "【水下心思】\n逗他一下\n"
        "【QQ发出】\n[语音]（憋笑）才想起来回你\n[表情:qq-face:179]\n"
        "【顺带打算】\n把上面两条延后 90 秒再发。\n"
    )
    parsed = parse_nl_first_response(
        raw_p1,
        packet=packet,
        recall_available=True,
        media_request_available=False,
    )
    provider = _StubPass2Provider({"world_claims": [], "ungrounded_claims": [], "later": 90})
    outer_json, _ = await extract_nl_first_slim_envelope(
        provider=provider,
        parsed=parsed,
        packet=packet,
        media_request_available=False,
    )
    outer = json.loads(outer_json)
    inner = json.loads(outer["payload_json"])
    assert inner["later"] == 90
    assert inner["messages"] == [
        {"voice": "（憋笑）才想起来回你"},
        {"sticker_id": "qq-face:179"},
    ]


# ---------------------------------------------------------------------------
# Wave 1C: 14 Persistent Affect Dimensions
# ---------------------------------------------------------------------------


def test_wave1c_fourteen_affect_dimensions_supported_end_to_end() -> None:
    new_dims = {"guilt", "jealousy", "embarrassment", "boredom", "relief", "curiosity"}
    assert len(AFFECT_DIMENSIONS) == 14
    assert new_dims.issubset(set(AFFECT_DIMENSIONS))
    assert {"guilt", "jealousy"}.issubset(HEART_WORRY_AFFECT_DIMENSIONS)
    assert {"embarrassment", "boredom"}.issubset(ACUTE_RESET_AFFECT_DIMENSIONS)
    assert {"relief", "curiosity"}.issubset(POSITIVE_BUILDUP_AFFECT_DIMENSIONS)
    assert new_dims.issubset(set(MOOD_LABELS))

    for dim in sorted(new_dims):
        compiled = compile_slim_consider_payload(
            {
                "my_state": f"心里涌起一点 {dim}",
                "my_stance": "如实感受",
                "messages": ["嗯"],
                "world_claims": [],
                "affect": "open",
                "components": [{"dimension": dim, "target_intensity_bp": 3200}],
            },
            allow_nontext=True,
        )
        assert compiled is not None
        assert compiled["appraisal_draft"]["affect"] == "open"
        assert compiled["appraisal_draft"]["components"][0]["dimension"] == dim

    # Bogus dimension must still fail closed
    with pytest.raises(ValueError, match="dimension"):
        compile_slim_consider_payload(
            {
                "my_state": "奇怪",
                "my_stance": "测试",
                "messages": ["嗯"],
                "world_claims": [],
                "affect": "open",
                "components": [{"dimension": "ennui", "target_intensity_bp": 3200}],
            },
            allow_nontext=True,
        )


# ---------------------------------------------------------------------------
# Wave 2A: Character-Initiated Active Web Search (Primary + Fallback, Mode A & B)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wave2a_web_search_primary_and_fallback_and_epistemic_framing() -> None:
    # 1. Primary DeepSeek /v1/tools/search success
    def primary_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/v1/tools/search")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "上海周末天气预报",
                        "site_name": "中国天气网",
                        "date": "2026-11-23",
                        "url": "https://weather.example/sh",
                        "summary": "周六多云转晴，12到19度，微风。",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(primary_handler)) as client:
        bundle = await execute_character_web_search(
            "上海周末天气",
            api_key="test-key",
            http_client=client,
        )
    assert bundle.ok is True
    assert bundle.provider == "deepseek_tools_search"
    assert len(bundle.results) == 1
    assert bundle.results[0].ref_id == "W1"
    assert "中国天气网" in bundle.results[0].site_name

    # Epistemic honesty framing in Mode A and Mode B
    p1b_prompt = render_web_search_pass1b_prompt(bundle)
    assert "不是你原本就知道的" in p1b_prompt
    assert "我刚搜了下" in p1b_prompt
    assert "周六多云转晴" in p1b_prompt

    followup_thought = format_web_search_followup_thought(bundle)
    assert followup_thought.startswith(WEB_SEARCH_FOLLOWUP_PREFIX)
    assert "不是你原本就知道的" in followup_thought
    assert len(followup_thought) <= 1550

    # Proactive occasion description preserves full search snippet (> 130 chars)
    fake_opp = SimpleNamespace(
        source_kind="situation_change",
        authored_outreach_thought=followup_thought,
        stimulus_event_refs=("ev:1",),
    )
    note = _proactive_opportunity_context(
        opportunity=fake_opp,
        event=SimpleNamespace(),
        head=None,
        projection=SimpleNamespace(),
    )
    assert "周六多云转晴" in note
    assert "不要装作本来就知道" in note

    # 2. Automatic fallback to chat/completions deepseek_web_search when primary returns 503
    seen_paths: list[str] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path.endswith("/v1/tools/search"):
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"][0]["type"] == "deepseek_web_search"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "刚搜到该展览开放至本月底。",
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url_citation": {
                                        "title": "美术馆公告",
                                        "url": "https://museum.example/notice",
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(fallback_handler)) as client:
        fb_bundle = await execute_character_web_search(
            "美术馆展览截止时间",
            api_key="test-key",
            http_client=client,
        )
    assert fb_bundle.ok is True
    assert fb_bundle.provider == "deepseek_web_search_fallback"
    assert len(seen_paths) == 2
    assert fb_bundle.results[0].title == "美术馆公告"


@pytest.mark.asyncio
async def test_wave2a_nl_first_mode_a_and_mode_b_web_search_parsing() -> None:
    prompt_with_ws = conversation_nl_first_system_prompt(
        identity_instruction="你是20岁大学生。",
        recall_available=True,
        web_search_available=True,
    )
    assert "[上网查:<搜索关键词>]" in prompt_with_ws
    assert "绝不要把刚搜到的结果说成自己本来就知道的" in prompt_with_ws

    packet: dict[str, object] = {
        "expression_capabilities": {},
        "expression_hard_boundaries": {"world_claim_source_refs": {}},
        "appraisal_affect_hard_boundaries": {"active_affect_heads": []},
        "inner_life_snapshot": {
            "materials": {
                "protagonist_npc_relationships": [
                    "npc:lin-ya(close_friend)：宿舍好朋友林雅"
                ]
            }
        },
    }

    # Mode A: single-line [上网查:...] -> kind="web_search"
    raw_mode_a = (
        "【第一反应】\n这个电影名字我还真没听过，搜一下看看\n"
        "【水下心思】\n先查完再自然跟他说\n"
        "【QQ发出】\n[上网查:新海诚新作上映时间]\n"
    )
    parsed_a = parse_nl_first_response(
        raw_mode_a,
        packet=packet,
        recall_available=True,
        media_request_available=False,
        web_search_available=True,
    )
    assert parsed_a.kind == "web_search"
    assert parsed_a.web_search_query == "新海诚新作上映时间"
    assert parsed_a.messages == ()

    # Mode B Way 1: normal bubble + inline [上网查:...] -> tag stripped from QQ bubbles, sidecar populated
    raw_mode_b1 = (
        "【第一反应】\n哎这个我真不知道，先回一句再查\n"
        "【水下心思】\n不晾着他，先说一声我搜一下\n"
        "【QQ发出】\n这个我还真不太清楚，等我顺手搜一下\n[上网查:新海诚新作上映时间]\n"
    )
    parsed_b1 = parse_nl_first_response(
        raw_mode_b1,
        packet=packet,
        recall_available=True,
        media_request_available=False,
        web_search_available=True,
    )
    assert parsed_b1.kind == "decision"
    assert parsed_b1.messages == ("这个我还真不太清楚，等我顺手搜一下",)
    assert parsed_b1.web_search_query == "新海诚新作上映时间"

    sidecar_b1: dict[str, object] = {}
    p2_b1 = _StubPass2Provider({"world_claims": [], "ungrounded_claims": []})
    await extract_nl_first_slim_envelope(
        provider=p2_b1,
        parsed=parsed_b1,
        packet=packet,
        media_request_available=False,
        web_search_available=True,
        sidecar_out=sidecar_b1,
    )
    assert sidecar_b1["web_search_followup"] == {
        "query": "新海诚新作上映时间",
        "after_seconds": 12,
    }

    # Mode B Way 2 + Wave 3 contact_npc extracted via Pass 2 from 【顺带打算】
    raw_mode_b2 = (
        "【第一反应】\n我真没听过，顺便也问问林雅\n"
        "【水下心思】\n先应一声，搜一下再回来告诉他\n"
        "【QQ发出】\n等等我查一下这个\n"
        "【顺带打算】\n顺手上网查一下“华师大秋季书展时间”，15秒后回来告诉他；顺便待会儿发消息问问 npc:lin-ya 周末去不去书展。\n"
    )
    parsed_b2 = parse_nl_first_response(
        raw_mode_b2,
        packet=packet,
        recall_available=True,
        media_request_available=False,
        web_search_available=True,
    )
    sidecar_b2: dict[str, object] = {}
    p2_b2 = _StubPass2Provider(
        {
            "world_claims": [],
            "ungrounded_claims": [],
            "web_search_followup": {"query": "华师大秋季书展时间", "after_seconds": 15},
            "contact_npc": {"npc_ref": "npc:lin-ya", "intent": "问林雅周末去不去书展"},
        }
    )
    await extract_nl_first_slim_envelope(
        provider=p2_b2,
        parsed=parsed_b2,
        packet=packet,
        media_request_available=False,
        web_search_available=True,
        sidecar_out=sidecar_b2,
    )
    assert sidecar_b2["web_search_followup"] == {
        "query": "华师大秋季书展时间",
        "after_seconds": 15,
    }
    assert sidecar_b2["contact_npc"] == {
        "npc_ref": "npc:lin-ya",
        "intent": "问林雅周末去不去书展",
    }

    # Unknown/hallucinated NPC ref MUST be rejected silently from sidecar_out
    sidecar_bad_npc: dict[str, object] = {}
    p2_bad = _StubPass2Provider(
        {
            "world_claims": [],
            "ungrounded_claims": [],
            "contact_npc": {"npc_ref": "npc:nonexistent-ghost", "intent": "瞎编的"},
        }
    )
    await extract_nl_first_slim_envelope(
        provider=p2_bad,
        parsed=parsed_b2,
        packet=packet,
        media_request_available=False,
        web_search_available=True,
        sidecar_out=sidecar_bad_npc,
    )
    assert "contact_npc" not in sidecar_bad_npc

    # Stash round-trip helpers
    stash_pending_web_search_followup("trace:ws:1", query="测试", after_seconds=10)
    assert pop_pending_web_search_followup("trace:ws:1") == ("测试", 10)
    assert pop_pending_web_search_followup("trace:ws:1") is None


def test_wave2a_outreach_impulse_store_accepts_silent_revisit_and_web_search_followup() -> None:
    store = InMemoryCharacterOutreachImpulseStore(world_id="world:test")
    long_thought = WEB_SEARCH_FOLLOWUP_PREFIX + " " + ("实测搜到的资料。" * 80)
    assert len(long_thought) > 500
    rec = store.record(
        actor_ref="agent:companion",
        source_purpose="web_search_followup",
        source_event_ref="ev:obs:1",
        source_event_hash="a" * 64,
        thought=long_thought,
        created_at=NOW + timedelta(seconds=12),
        ttl_seconds=1800,
    )
    assert rec.source_purpose == "web_search_followup"
    assert len(rec.thought) > 500
    # Visible in list_active before due time (for next_consideration_at allow_future=True)
    # and created_at > NOW (deferred until NOW+12s)
    active = store.list_active(actor_ref="agent:companion", now=NOW)
    assert len(active) == 1
    assert active[0].impulse_id == rec.impulse_id
    assert active[0].created_at == NOW + timedelta(seconds=12)
    assert active[0].created_at > NOW
    assert active[0].created_at <= NOW + timedelta(seconds=15)


# ---------------------------------------------------------------------------
# Wave 2B: 12-Source External Perception Registry
# ---------------------------------------------------------------------------


def test_wave2b_twelve_source_external_perception_registry() -> None:
    cfg = Path("configs/external-perception-sources.bilibili.json")
    registry = load_external_perception_source_registry(cfg)
    enabled = {src.source_id for src in registry.sources if src.enabled}
    assert len(enabled) == 12
    expected_rss = {
        "cn.culture.sspai.feed.v1",
        "cn.culture.gcores.feed.v1",
        "cn.culture.ftchinese.lifestyle.v1",
        "cn.culture.chinanews.culture.v1",
        "cn.life.chinanews.life.v1",
    }
    expected_bili = {
        "cn.social.bilibili.popular.v1",
        "cn.social.bilibili.life.v1",
        "cn.social.bilibili.food.v1",
        "cn.social.bilibili.cinephile.v1",
        "cn.social.bilibili.music.v1",
        "cn.social.bilibili.fashion.v1",
        "cn.social.bilibili.knowledge.v1",
    }
    assert expected_rss.issubset(enabled)
    assert expected_bili.issubset(enabled)


# ---------------------------------------------------------------------------
# Wave 3: Character-Initiated Named-NPC Outreach (Single-Shot Bridge)
# ---------------------------------------------------------------------------


def test_wave3_npc_outreach_store_and_world_stimulus_contract(tmp_path: Path) -> None:
    # SQLite store persistence, filtering by active NPCs, and single-shot mark_consumed
    db_path = tmp_path / "npc_outreach_test.sqlite"
    store = SQLiteCharacterNpcOutreachStore(path=db_path, world_id="world:test")
    req = store.record(
        actor_ref="agent:companion",
        target_npc_ref="npc:lin-ya",
        intent_text="发微信问林雅下午自习室还有没有空位",
        source_purpose="inbound_turn",
        source_event_ref="ev:obs:42",
        created_at=NOW,
    )
    # Idempotent re-record returns same request_id
    req_dup = store.record(
        actor_ref="agent:companion",
        target_npc_ref="npc:lin-ya",
        intent_text="发微信问林雅下午自习室还有没有空位",
        source_purpose="inbound_turn",
        source_event_ref="ev:obs:42",
        created_at=NOW,
    )
    assert req_dup.request_id == req.request_id

    # Unavailable NPC is not popped
    assert store.next_pending(as_of=NOW, available_npc_refs=("npc:someone-else",)) is None
    # Active NPC IS popped
    popped = store.next_pending(as_of=NOW, available_npc_refs=("npc:lin-ya", "npc:chen-wei"))
    assert popped is not None
    assert popped.target_npc_ref == "npc:lin-ya"
    assert "自习室" in popped.intent_text

    # Single-shot consumption
    assert store.mark_consumed(
        request_id=popped.request_id,
        outcome_status="occurrence_settled",
        consumed_at=NOW + timedelta(minutes=5),
    ) is True
    assert store.next_pending(as_of=NOW + timedelta(minutes=6), available_npc_refs=("npc:lin-ya",)) is None

    # In-process stash round-trip
    stash_pending_npc_outreach("trace:npc:1", target_npc_ref="npc:lin-ya", intent_text="约晚饭")
    assert pop_pending_npc_outreach("trace:npc:1") == ("npc:lin-ya", "约晚饭")
    assert pop_pending_npc_outreach("trace:npc:1") is None

    # _WorldStimulusAppraisalResult accepts optional contact_npc cleanly
    parsed_ws = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "no_change",
            "brief_rationale": "刚看到活动预告，想约林雅一起去",
            "behavior_tendency": "约室友",
            "stance": "随性",
            "display_strategy": "发条消息问问",
            "confidence": 6000,
            "contact_npc": {"npc_ref": "npc:lin-ya", "intent": "问林雅周末去不去旧书市集"},
        }
    )
    assert parsed_ws.contact_npc is not None
    assert parsed_ws.contact_npc.npc_ref == "npc:lin-ya"
    assert "旧书市集" in parsed_ws.contact_npc.intent

    # Malformed contact_npc coerces gracefully to None without breaking appraisal
    parsed_bad = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "no_change",
            "brief_rationale": "没事",
            "behavior_tendency": "继续",
            "stance": "平静",
            "display_strategy": "无",
            "confidence": 5000,
            "contact_npc": {"npc_ref": "not-an-npc", "intent": ""},
        }
    )
    assert parsed_bad.contact_npc is None


@pytest.mark.asyncio
async def test_wave1_and_wave2_social_initiative_cooldown_bypass_and_future_schedule(
    tmp_path: Path,
) -> None:
    from companion_daemon.world_v2.outreach_impulse_store import outreach_impulse_store_for_ledger
    from companion_daemon.world_v2.schemas import WorldEvent
    from companion_daemon.world_v2.social_initiative import (
        SocialInitiativeCompiler,
        SocialInitiativePolicy,
    )
    from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

    world_id = "world:freedom-cooldown:test"
    ledger = SQLiteWorldLedger(path=tmp_path / "cooldown.sqlite", world_id=world_id)
    boot = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:boot:1",
        world_id=world_id,
        event_type="WorldStarted",
        logical_time=NOW,
        created_at=NOW,
        actor="system:boot",
        source="test",
        trace_id="trace:boot",
        causation_id="cause:boot",
        correlation_id="corr:boot",
        idempotency_key="idem:boot:1",
        payload={},
    )
    obs = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:obs:recent",
        world_id=world_id,
        event_type="ObservationRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor="user:geoff",
        source="qq:c2c",
        trace_id="trace:obs:1",
        causation_id="cause:obs:1",
        correlation_id="corr:obs:1",
        idempotency_key="idem:obs:recent",
        payload={
            "observation_id": "obs:recent",
            "text": "你知道这个展什么时候结束吗",
        },
    )
    ledger.commit(
        (boot, obs),
        expected_world_revision=0,
        expected_deliberation_revision=0,
        commit_id="commit:boot",
    )

    store = outreach_impulse_store_for_ledger(ledger)
    due_at = NOW + timedelta(seconds=15)
    ws_thought = format_web_search_followup_thought(
        WebSearchBundle(
            query="上海当代艺术馆展期",
            results=(
                WebSearchResultItem(
                    ref_id="W1",
                    title="展期公告",
                    site_name="美术馆官网",
                    date="2026-11-23",
                    url="https://example.test/exhibit",
                    summary="展期持续到12月15日，周一闭馆。",
                ),
            ),
            provider="override",
            ok=True,
        )
    )
    store.record(
        actor_ref="agent:companion",
        source_purpose="web_search_followup",
        source_event_ref=obs.event_id,
        source_event_hash=obs.payload_hash,
        thought=ws_thought,
        created_at=due_at,
        ttl_seconds=1800,
    )

    policy = SocialInitiativePolicy(
        inside_out_outreach_only=True,
    )
    si = SocialInitiativeCompiler(
        ledger=ledger,
        actor_ref="agent:companion",
        policy=policy,
    )

    # Before due_at (NOW+5s): not fired yet, peek_next_due returns exact due_at
    early_proj = ledger.project().model_copy(update={"logical_time": NOW + timedelta(seconds=5)})
    assert await si.next_opportunity(early_proj) is None
    assert await si.peek_next_due(early_proj) == due_at

    # At due_at (NOW+15s): fires immediately EVEN THOUGH recent contact was only 15s ago (< 900s cooldown)!
    due_proj = ledger.project().model_copy(update={"logical_time": due_at})
    opp = await si.next_opportunity(due_proj)
    assert opp is not None
    assert opp.authored_outreach_thought is not None
    assert "展期持续到12月15日" in opp.authored_outreach_thought


def test_wave3_npc_ecology_outreach_stimulus_selection_and_actor_prompt(
    tmp_path: Path,
) -> None:
    from companion_daemon.world_v2.npc_ecology import NpcEcology, NpcEcologyStimulus
    from companion_daemon.world_v2.npc_outreach_store import npc_outreach_store_for_ledger
    from companion_daemon.world_v2.schemas import ProjectionCursor
    from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

    ledger = SQLiteWorldLedger(path=tmp_path / "npc_bridge.sqlite", world_id="world:npc-bridge:test")
    store = npc_outreach_store_for_ledger(ledger)
    req = store.record(
        actor_ref="agent:companion",
        target_npc_ref="npc:lin-ya",
        intent_text="发微信问林雅晚上要不要一起去图书馆",
        source_purpose="world_stimulus_appraisal",
        source_event_ref="ev:stim:99",
        created_at=NOW,
    )

    # NpcEcologyStimulus accepts outreach coordinates without requiring focus_plan_ref
    stim = NpcEcologyStimulus(
        cursor=ProjectionCursor(world_revision=1, deliberation_revision=0, ledger_sequence=1),
        wake_event_ref="ev:clock:1",
        source_event_refs=("ev:clock:1",),
        epoch_ref=f"outreach:{req.request_id}",
        outreach_npc_ref="npc:lin-ya",
        outreach_intent_text=req.intent_text,
        outreach_request_id=req.request_id,
    )
    assert stim.outreach_npc_ref == "npc:lin-ya"

    # Build minimal shell NpcEcology to verify has_due_work & _selected_npc_ref_from_projection
    ecology = NpcEcology.__new__(NpcEcology)
    ecology._ledger = ledger
    ecology._available_actor_refs = lambda _proj: frozenset({"npc:lin-ya", "npc:chen-wei"})  # type: ignore[method-assign]
    ecology._pending_actor_event_ref = lambda _proj: None  # type: ignore[method-assign]
    ecology._unresolved_active_plan = lambda _proj: None  # type: ignore[method-assign]
    fake_proj = SimpleNamespace(
        logical_time=NOW + timedelta(minutes=1),
        npcs=(
            SimpleNamespace(npc_id="chen-wei", status="active"),
            SimpleNamespace(npc_id="lin-ya", status="active"),
        ),
        plans=(),
        world_occurrences=(),
    )
    assert ecology.has_due_work(projection=fake_proj) is True
    assert ecology._selected_npc_ref_from_projection(stimulus=stim, projection=fake_proj) == "npc:lin-ya"

    # After single-shot consumption, has_due_work drops back to False
    assert store.mark_consumed(
        request_id=req.request_id,
        outcome_status="no_op",
        consumed_at=NOW + timedelta(minutes=2),
    ) is True
    assert ecology.has_due_work(projection=fake_proj) is False

