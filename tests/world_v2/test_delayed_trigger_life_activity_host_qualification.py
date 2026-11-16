from __future__ import annotations

from datetime import UTC, datetime, timedelta
import asyncio
import json
from pathlib import Path
import re

import pytest

from companion_daemon.config import Settings
from companion_daemon.delayed_trigger_catalog import load_delayed_trigger_catalog
from companion_daemon.llm import FakeCompanionModel
from companion_daemon.world_v2.qq_c2c_host import build_qq_c2c_host


_CATALOG = Path("configs/delayed_trigger_qualification.v1.yaml")
_SCENARIO_ID = "life.activity-lifecycle-public-host.1"
_AFTERMATH_SCENARIO_ID = "life.aftermath-outcome-public-host.1"


@pytest.fixture
def scripted_life_start(monkeypatch) -> datetime:
    """These static providers exercise an ordinary opportunity, not its lottery.

    A different authority-manifest hash can legitimately draw a disturbance,
    whose durable consequences these providers do not author. Chance/diversity
    qualification remains separate; no production policy is changed here.
    """
    import companion_daemon.world_v2.life_development_runtime as runtime
    monkeypatch.setattr(runtime.LifeDevelopmentRuntime, "_resolve_occasion_draw",
                        lambda self, **kwargs: runtime.LIFE_DEVELOPMENT_OPPORTUNITY_REF)
    return datetime(2026, 10, 19, 23, 36, 20, tzinfo=UTC)


class _PlanWorldAuthor:
    model = "fixture:life-activity-public-world-author"
    semantic_authority_id = "semantic-authority:fixture:life-activity-public-world-author"

    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> str:
        del temperature
        self.calls += 1
        joined = "\n".join(message.get("content", "") for message in messages)
        matches = re.findall(r'"(?:query_ref|trigger_ref)"\s*:\s*"([^"]+)"', joined)
        wake_ref = next(
            (item for item in reversed(matches) if item.startswith("event:trigger:clock:")),
            None,
        )
        if wake_ref is None:
            raise AssertionError("public life author did not receive a clock wake ref")
        return json.dumps(
            {
                "decision": "propose",
                "authored_subject_ref": "agent:companion",
                "causal_authority": "character_choice",
                "outcome_resolution_authority": "world_contingency",
                "premise_scope": "external_opportunity",
                "premise": "楼下临时有一场可以自由参加的小放映。",
                "premise_claim_refs": ["local:claim:public-screening"],
                "claim_declarations": [
                    {
                        "claim_id": "local:claim:public-screening",
                        "summary": "楼下出现一场可以自由参加的小放映。",
                        "scope": "novel_world_generation",
                        "subject_scope": "world_environment",
                        "source_refs": [],
                    }
                ],
                "timing": {"mode": "now", "duration_minutes": 30},
                "anchor_refs": [wake_ref],
                "location_ref": None,
                "entity_refs": [],
                "privacy_class": "shareable",
                "outcomes": [
                    {
                        "experienced_by_ref": "agent:companion",
                        "world_consequence": {"contract": "world-consequence.2", "environment_text": "放映平静地结束了。"},
                        "privacy_class": "shareable",
                        "relative_plausibility_weight": 1,
                        "claim_refs": ["local:claim:public-screening"],
                        "provisional_npcs": [],
                        "dynamic_life_direction": None,
                    },
                    {
                        "experienced_by_ref": "agent:companion",
                        "world_consequence": {"contract": "world-consequence.2", "environment_text": "中途下了一点小雨，放映提前结束。"},
                        "privacy_class": "shareable",
                        "relative_plausibility_weight": 1,
                        "claim_refs": ["local:claim:public-screening"],
                        "provisional_npcs": [],
                        "dynamic_life_direction": None,
                    },
                ],
            },
            ensure_ascii=False,
        )


class _CharacterChoiceWorldAuthor(_PlanWorldAuthor):
    """Use the same public plan source with model-owned outcome settlement."""

    model = "fixture:life-aftermath-character-choice-world-author"
    semantic_authority_id = "semantic-authority:fixture:life-aftermath-character-choice-world-author"

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> str:
        raw = await super().complete(messages, temperature=temperature)
        payload = json.loads(raw)
        payload["causal_authority"] = "character_choice"
        payload["outcome_resolution_authority"] = "character_choice"
        return json.dumps(payload, ensure_ascii=False)


class _LifeSourceReviewer:
    model = "fixture:life-activity-source-reviewer"
    semantic_authority_id = "semantic-authority:fixture:life-activity-source-reviewer"

    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> str:
        del temperature
        self.calls += 1
        if messages and "focused novel-origin critic" in messages[0].get("content", ""):
            return json.dumps(
                {
                    "decision": "supported",
                    "unsupported_claims": [],
                    "unsupported_provisional_npcs": [],
                    "unsupported_outcome_prerequisites": [],
                    "undeclared_premise_fragments": [],
                    "reason": "No prior history or imported prerequisite is present.",
                }
            )
        return json.dumps(
            {
                "decision": "supported",
                "unsupported_claim_ids": [],
                "undeclared_fact_fragments": [],
                "typed_location_conflicts": [],
                "reason": "The bounded fixture proposal is source-closed.",
            }
        )


class _CharacterModel(FakeCompanionModel):
    model = "fixture:life-activity-character"
    supports_required_tool_choice = True

    def __init__(self) -> None:
        super().__init__()
        self.outcome_offered_tokens: tuple[str, ...] = ()
        self.outcome_selected_tokens: list[str] = []

    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str:
        purpose = json.loads(messages[-1]["content"])["inner_turn"]["purpose"]
        expected_tools = {
            "life_development_choice": "character_role_life_development_choice_v2",
            "activity_lifecycle_choice": "character_role_activity_lifecycle_choice_v1",
            "outcome_selection": "character_role_outcome_selection_v1",
            "world_stimulus_appraisal": "character_role_world_stimulus_appraisal_v8",
        }
        expected_name = expected_tools.get(purpose)
        capability = json.loads(messages[-1]["content"])["capability_manifest"]["payload"]
        if purpose == "activity_lifecycle_choice" and capability.get("self_directed_intent"):
            expected_name = {
                "character-interior-activity-lifecycle-capability.7": "character_role_activity_lifecycle_choice_v4",
                "character-interior-activity-lifecycle-capability.9": "character_role_activity_lifecycle_choice_v6",
            }[capability["contract"]]
        if expected_name is not None:
            assert tools and len(tools) == 1
            assert tools[0]["function"]["name"] == expected_name
            assert tool_choice == {
                "type": "function",
                "function": {"name": expected_name},
            }
        else:
            assert tools is None
            assert tool_choice is None
        return await self.complete(messages, temperature=temperature)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
    ) -> str:
        self.calls.append(messages)
        try:
            request = json.loads(messages[-1]["content"])
            inner_turn = request["inner_turn"]
            purpose = inner_turn["purpose"]
            source_refs = request["capability_manifest"]["source_refs"]
        except (IndexError, KeyError, TypeError, json.JSONDecodeError):
            return await super().complete(messages, temperature=temperature)
        if purpose == "world_stimulus_appraisal":
            return json.dumps({
                "status": "no_change", "summary": "本次不作新的回应。",
                "attended_source_refs": source_refs, "decision": None,
                "recall_query": None, "proposals": [],
            }, ensure_ascii=False)
        if purpose == "life_development_choice":
            chosen_start = datetime.fromisoformat(
                request["capability_manifest"]["payload"]["executable_envelope"]["opens_at"]
            )
            payload = {
                "completion": {
                    "decision": "accept",
                    "intention_summary": "我想去看看。",
                    "importance_bp": 4_300,
                    "opens_at": chosen_start.isoformat(),
                    "closes_at": (chosen_start + timedelta(minutes=30)).isoformat(),
                    "participant_refs": [],
                }
            }
        elif purpose == "activity_lifecycle_choice":
            capability = request["capability_manifest"]["payload"]
            if capability.get("self_directed_intent"):
                # This scripted case owns one invitation Plan, not a separate
                # daily agenda. Return a valid current day-opening decision.
                payload = {"decision": "no_op"}
            else:
                payload = {"decision": "select",
                           "selected_token": capability["openings"][0]["opening_token"]}
        elif purpose == "outcome_selection":
            offered_tokens = request["capability_manifest"]["payload"]["offered_tokens"]
            self.outcome_offered_tokens = tuple(offered_tokens)
            selected_token = offered_tokens[-1]
            self.outcome_selected_tokens.append(selected_token)
            payload = {
                "selected_token": selected_token,
                "adopt_proposed_life_direction": False,
                "character_life_direction": None,
            }
        else:
            return await super().complete(messages, temperature=temperature)
        return json.dumps(
            {
                "status": "decision",
                "summary": "我自己做了这个选择。",
                "attended_source_refs": source_refs,
                "decision": {
                    "source_refs": source_refs,
                    "payload": payload,
                },
                "recall_query": None,
                "proposals": [],
            },
            ensure_ascii=False,
        )


class _Delivery:
    async def send_text(self, _recipient_id: str, _text: str) -> dict[str, object]:
        return {"status": "ok", "data": {"message_id": "life-activity-text"}}

    async def send_reaction(
        self,
        _recipient_id: str,
        *,
        message_id: str,
        reaction_id: str,
    ) -> dict[str, object]:
        del message_id, reaction_id
        return {"status": "failed"}

    async def send_sticker(
        self,
        _recipient_id: str,
        *,
        sticker_id: str,
    ) -> dict[str, object]:
        del sticker_id
        return {"status": "failed"}

    async def send_typing(
        self,
        _recipient_id: str,
        *,
        state: str,
    ) -> dict[str, object]:
        del state
        return {"status": "ok", "data": {"message_id": "life-activity-typing"}}

    async def get_message(
        self,
        _recipient_id: str,
        *,
        message_id: str,
    ) -> dict[str, object]:
        return {"status": "ok", "retcode": 0, "data": {"message_id": message_id}}


def _host_scenario(nodeid: str, *, scenario_id: str = _SCENARIO_ID) -> None:
    evidence = load_delayed_trigger_catalog(_CATALOG).host_scenario(scenario_id)
    assert evidence.test_nodeid == nodeid
    assert evidence.mechanism_ids == (
        ("life.activity_lifecycle",)
        if scenario_id == _SCENARIO_ID
        else ("life.aftermath_outcome",)
    )


@pytest.mark.asyncio
async def test_public_host_activity_lifecycle_is_role_owned_and_effect_once(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    scripted_life_start: datetime,
) -> None:
    _host_scenario(request.node.nodeid)
    started_at = scripted_life_start
    scheduler_clock = {"now": started_at}
    database = tmp_path / "life-activity-host-qualification.sqlite"
    settings = Settings(
        _env_file=None,
        database_path=database,
        PRIMARY_USER_ID="geoff",
        WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        WORLD_V2_LIFE_SOURCE_REVIEW_ENABLED=False,
    )

    async def skip_pacing(seconds: float) -> None:
        scheduler_clock["now"] += timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)

    world_author = _PlanWorldAuthor()
    character_model = _CharacterModel()
    source_reviewer = _LifeSourceReviewer()

    def build():
        return build_qq_c2c_host(
            settings=settings,
            recipient_id="10001",
            bootstrap_at=started_at,
            model=character_model,
            world_support_model=world_author,
            life_source_closure_model=source_reviewer,
            delivery=_Delivery(),
            ingress_now=lambda: scheduler_clock["now"],
            ingress_sleep=skip_pacing,
            action_due_now=lambda: scheduler_clock["now"],
            use_configured_recall_embedding=False,
        )

    host = build()
    try:
        first_due = started_at + timedelta(minutes=10)
        await host.tick(
            tick_id="life-activity-public-plan",
            logical_time_from=started_at,
            logical_time_to=first_due,
            observed_at=first_due,
            reason="life_activity_public_plan",
            run_life_ecology=True,
        )
        host.export_replay_evidence()
        # The plan, if any, is the author's; the effect-once claim below is what
        # this test protects, not the absence of a consultation.
        assert world_author.calls == 1
        assert len(host.export_replay_evidence().projection.plans) == 1
        await host.drain(max_action_units=8, max_background_units=16)
        repeated = host.export_replay_evidence()
        await host.aclose()
        host = build()
        await host.drain(max_action_units=8, max_background_units=16)
        cold = host.export_replay_evidence()
        assert cold.cursor == repeated.cursor
        assert cold.projection.semantic_hash == repeated.projection.semantic_hash
    finally:
        await host.aclose()


@pytest.mark.asyncio
async def test_public_host_aftermath_outcome_is_role_owned_and_effect_once(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    scripted_life_start: datetime,
) -> None:
    _host_scenario(request.node.nodeid, scenario_id=_AFTERMATH_SCENARIO_ID)
    started_at = scripted_life_start
    scheduler_clock = {"now": started_at}
    settings = Settings(
        _env_file=None,
        database_path=tmp_path / "life-aftermath-outcome-host-qualification.sqlite",
        PRIMARY_USER_ID="geoff",
        WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        WORLD_V2_LIFE_SOURCE_REVIEW_ENABLED=False,
    )

    async def skip_pacing(seconds: float) -> None:
        scheduler_clock["now"] += timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)

    world_author = _CharacterChoiceWorldAuthor()
    character_model = _CharacterModel()
    source_reviewer = _LifeSourceReviewer()

    def build():
        return build_qq_c2c_host(
            settings=settings,
            recipient_id="10001",
            bootstrap_at=started_at,
            model=character_model,
            world_support_model=world_author,
            life_source_closure_model=source_reviewer,
            delivery=_Delivery(),
            ingress_now=lambda: scheduler_clock["now"],
            ingress_sleep=skip_pacing,
            action_due_now=lambda: scheduler_clock["now"],
            use_configured_recall_embedding=False,
        )

    host = build()
    try:
        plan_due = started_at + timedelta(minutes=10)
        await host.tick(
            tick_id="life-aftermath-public-plan",
            logical_time_from=started_at,
            logical_time_to=plan_due,
            observed_at=plan_due,
            reason="life_aftermath_public_plan",
            run_life_ecology=True,
        )
        assert world_author.calls == 1
        plans = host.export_replay_evidence().projection.plans
        assert len(plans) == 1
        # Open and settle the actual owned activity through public clock ticks.
        # Stopping after plan creation would never exercise outcome selection.
        opened_at = plan_due + timedelta(seconds=1)
        scheduler_clock["now"] = opened_at
        await host.tick(tick_id="life-aftermath-public-open", logical_time_from=plan_due,
                        logical_time_to=opened_at, observed_at=opened_at,
                        reason="life_aftermath_public_open", run_life_ecology=True)
        occurrence = next(o for o in host.export_replay_evidence().projection.world_occurrences
                          if o.trigger_ref == plans[0].plan_id)
        end = occurrence.time_window.closes_at
        scheduler_clock["now"] = end
        await host.tick(tick_id="life-aftermath-public-settle", logical_time_from=opened_at,
                        logical_time_to=end, observed_at=end,
                        reason="life_aftermath_public_settle", run_life_ecology=True)
        settled = next(o for o in host.export_replay_evidence().projection.world_occurrences
                       if o.occurrence_id == occurrence.occurrence_id)
        expected_token = character_model.outcome_offered_tokens[-1]
        assert settled.status == "settled"
        assert settled.settled_outcome_ref == expected_token
        assert character_model.outcome_selected_tokens == [expected_token]
        await host.drain(max_action_units=8, max_background_units=16)
        repeated = host.export_replay_evidence()
        await host.aclose()
        host = build()
        await host.drain(max_action_units=8, max_background_units=16)
        cold = host.export_replay_evidence()
        assert cold.cursor == repeated.cursor
        assert cold.projection.semantic_hash == repeated.projection.semantic_hash
        assert cold.projection.semantic_hash == cold.replay.semantic_hash
        assert character_model.outcome_selected_tokens == [expected_token]
    finally:
        await host.aclose()
