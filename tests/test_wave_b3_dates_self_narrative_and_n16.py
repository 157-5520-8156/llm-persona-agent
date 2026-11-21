from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.world_v2.biographical_lifecycle import BiographicalLifecycleCatalog
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    _memory_consolidation_provider_payload,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.memory_consolidation_contract import (
    CONTRACT,
    HOST_SOURCE_BINDING,
    UNDERSTANDING_CONTRACT,
    MemoryReviewBatch,
    expand_understanding_dispositions,
    tool_contract,
    validate_payload,
)
from companion_daemon.world_v2.memory_consolidation_runtime import (
    _is_counterpart_dyadic_candidate,
    balanced_memory_batch,
)
from companion_daemon.world_v2.plugins.fate_world.walking_in import (
    PersonalSpecialDateCue,
    _calendar_day_phrase,
    _walking_in_ambient_scene,
    extract_personal_special_date_cues,
)
from companion_daemon.world_v2.plugins.memory_atlas import (
    WAVE_A1_EPISTEMIC_TAGS,
    _annotate_unshared_materials_and_trigger,
    _build_core_life_atlas,
    _walking_in_shared_dialogue_callback,
    _walking_in_spontaneous_memory_flash,
    extract_wave_a1_spotlight_understandings,
)
from companion_daemon.world_v2.proactive_action import (
    _ADVISORY_VALUE_MAX,
    _proactive_advisory_value,
    _proactive_opportunity_context,
    _proactive_personal_date_clause,
)

SH = ZoneInfo("Asia/Shanghai")


def _make_fact_obj(
    *,
    subject_ref: str = "user:geoff",
    predicate_code: str = "situation.recent",
    source_excerpt: str = "",
    value: object = None,
    status: str = "active",
    privacy_class: str = "private",
    committed_at: datetime | None = None,
) -> SimpleNamespace:
    values = SimpleNamespace(
        subject_ref=subject_ref,
        predicate_code=predicate_code,
        source_excerpt=source_excerpt,
        text=source_excerpt,
        value=value,
        status=status,
        privacy_class=privacy_class,
    )
    return SimpleNamespace(
        values=values,
        committed_at=committed_at,
        updated_at=committed_at,
    )


def _make_ambient_opportunity() -> SimpleNamespace:
    return SimpleNamespace(
        source_kind="ambient_presence",
        source_id="clock:ambient:1",
        source_event_ref="event:clock:1",
        stimulus_event_refs=(),
        cadence_reason_codes=(),
    )


# ---------------------------------------------------------------------------
# N05 (B70): Sparse Personal & Dyadic Special Date Cues
# ---------------------------------------------------------------------------


def test_n05_companion_birthday_sources_window_and_no_fabrication() -> None:
    bio = {"birth_date": "2005-04-12", "calendar_context_tags": []}

    # Exact day (0), tomorrow (1), 2 days ahead (2)
    cues_today = extract_personal_special_date_cues(
        datetime(2027, 4, 12, 9, 0, tzinfo=SH), biographical_context=bio
    )
    assert len(cues_today) == 1
    assert isinstance(cues_today[0], PersonalSpecialDateCue)
    assert cues_today[0].kind == "companion_birthday"
    assert cues_today[0].days_until == 0
    assert cues_today[0].label_zh == "自己生日"
    assert "04-12" in cues_today[0].advisory_en

    cues_1d = extract_personal_special_date_cues(
        datetime(2027, 4, 11, 21, 0, tzinfo=SH), biographical_context=bio
    )
    assert len(cues_1d) == 1 and cues_1d[0].days_until == 1 and cues_1d[0].label_zh == "明天自己生日"

    cues_2d = extract_personal_special_date_cues(
        datetime(2027, 4, 10, 8, 0, tzinfo=SH), biographical_context=bio
    )
    assert len(cues_2d) == 1 and cues_2d[0].days_until == 2 and cues_2d[0].label_zh == "后天自己生日"

    # Outside lookahead window (3 days before or 1 day after) -> completely silent
    assert (
        extract_personal_special_date_cues(
            datetime(2027, 4, 9, 23, 0, tzinfo=SH), biographical_context=bio
        )
        == ()
    )
    assert (
        extract_personal_special_date_cues(
            datetime(2027, 4, 13, 0, 5, tzinfo=SH), biographical_context=bio
        )
        == ()
    )

    # Withheld biographical context never surfaces personal date
    assert (
        extract_personal_special_date_cues(
            datetime(2027, 4, 12, 9, 0, tzinfo=SH),
            biographical_context={"birth_date": "2005-04-12", "privacy_class": "withhold"},
        )
        == ()
    )

    # CompanionIdentityFrame stable_identity_facts grounding
    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        stable_identity_facts=("沈知栀，生日是2005年4月12日，来自浙江嘉兴。",),
    )
    cues_frame = extract_personal_special_date_cues(
        datetime(2027, 4, 12, 10, 0, tzinfo=SH), identity_frame=frame
    )
    assert len(cues_frame) == 1
    assert cues_frame[0].source_kind == "identity_frame"
    assert cues_frame[0].label_zh == "自己生日"

    # Cryptographic SHA-256 verification via reviewed_timeline_ref against world_seed.yaml
    seed_path = Path(__file__).resolve().parents[1] / "configs" / "world_seed.yaml"
    seed_catalog = BiographicalLifecycleCatalog.from_yaml(
        path=seed_path, timezone_name="Asia/Shanghai"
    )
    verified_bio = {
        "reviewed_timeline_ref": f"reviewed-biography:{seed_catalog.document_hash}",
        "season": "spring",
        "current_residence_context_tags": ["residence:campus_dorm"],
    }
    cues_seed = extract_personal_special_date_cues(
        datetime(2027, 4, 12, 14, 0, tzinfo=SH), biographical_context=verified_bio
    )
    assert len(cues_seed) == 1 and cues_seed[0].label_zh == "自己生日"

    # Unverified/arbitrary biographical context NEVER fabricates a birthday
    assert (
        extract_personal_special_date_cues(
            datetime(2027, 4, 12, 14, 0, tzinfo=SH),
            biographical_context={"reviewed_timeline_ref": "reviewed-biography:" + "0" * 64},
        )
        == ()
    )
    assert extract_personal_special_date_cues(datetime(2027, 4, 12, 14, 0, tzinfo=SH)) == ()

    # Year wrap-around (Dec 30 -> Jan 1) & Leap-day handling (Feb 29 in non-leap year -> Feb 28)
    wrap_cues = extract_personal_special_date_cues(
        datetime(2026, 12, 30, 10, 0, tzinfo=SH),
        biographical_context={"birth_date": "2004-01-01"},
    )
    assert len(wrap_cues) == 1 and wrap_cues[0].days_until == 2 and wrap_cues[0].label_zh == "后天自己生日"

    leap_cues = extract_personal_special_date_cues(
        datetime(2027, 2, 28, 10, 0, tzinfo=SH),
        biographical_context={"birth_date": "2004-02-29"},
    )
    assert len(leap_cues) == 1 and leap_cues[0].days_until == 0


def test_n05_counterpart_birthday_strictly_grounded_and_rejects_noise() -> None:
    now_dt = datetime(2026, 11, 21, 14, 0, tzinfo=SH)

    # 1. Explicit predicate fact (2 days ahead: 11-23)
    explicit_fact = _make_fact_obj(
        predicate_code="profile.birthday",
        value={"date": "2003-11-23"},
        committed_at=datetime(2026, 10, 1, 10, 0, tzinfo=SH),
    )
    cues = extract_personal_special_date_cues(now_dt, facts=[explicit_fact])
    assert len(cues) == 1
    assert cues[0].kind == "counterpart_birthday"
    assert cues[0].days_until == 2
    assert cues[0].label_zh == "后天他生日"

    # 2. Explicit self-declared excerpt with preceding unrelated negation clause
    declared_fact = _make_fact_obj(
        predicate_code="situation.recent",
        source_excerpt="之前一直没说，我生日是11月22号",
        committed_at=datetime(2026, 10, 1, 10, 0, tzinfo=SH),
    )
    cues_decl = extract_personal_special_date_cues(now_dt, facts=[declared_fact])
    assert len(cues_decl) == 1 and cues_decl[0].days_until == 1 and cues_decl[0].label_zh == "明天他生日"

    # 3. Active counterpart_portrait understanding
    cues_mu = extract_personal_special_date_cues(
        now_dt,
        memory_understandings=[
            {
                "status": "active",
                "facet": "counterpart_portrait",
                "summary": "他生日是11月21号，不太喜欢搞太大排场。",
            }
        ],
    )
    assert len(cues_mu) == 1 and cues_mu[0].days_until == 0 and cues_mu[0].label_zh == "他生日"

    # 4. Strict rejection of third-party, withdrawn, withheld, uncertain, and wishlist entries
    noisy_facts = [
        _make_fact_obj(source_excerpt="我妈生日是11月21号，今天得去买蛋糕"),
        _make_fact_obj(source_excerpt="你生日是11月21号对吧"),
        _make_fact_obj(source_excerpt="我不是11月21号生日啦"),
        _make_fact_obj(
            subject_ref="npc:roommate-lin",
            predicate_code="profile.birthday",
            source_excerpt="11月21日",
        ),
        _make_fact_obj(
            predicate_code="profile.birthday",
            source_excerpt="11月21日",
            status="withdrawn",
        ),
        _make_fact_obj(
            predicate_code="profile.birthday",
            source_excerpt="11月21日",
            privacy_class="withhold",
        ),
    ]
    noisy_understandings = [
        {
            "status": "active",
            "facet": "shared_wishlist",
            "summary": "聊过他生日11月21号以后想去海边看日出。",
        },
        {
            "status": "active",
            "facet": "counterpart_portrait",
            "summary": "我一直不知道他生日是不是11月21号。",
        },
        {
            "status": "superseded",
            "facet": "counterpart_portrait",
            "summary": "他生日是11月21号。",
        },
    ]
    assert (
        extract_personal_special_date_cues(
            now_dt, facts=noisy_facts, memory_understandings=noisy_understandings
        )
        == ()
    )


def test_n05_relationship_milestones_half_year_and_annual_sparse() -> None:
    first_fact = _make_fact_obj(
        predicate_code="profile.display_name",
        source_excerpt="Geoff",
        committed_at=datetime(2026, 7, 27, 11, 52, tzinfo=timezone.utc),  # 2026-07-27 local
    )

    # Ordinary day (2026-11-21) -> completely silent
    assert (
        extract_personal_special_date_cues(
            datetime(2026, 11, 21, 14, 0, tzinfo=SH), facts=[first_fact]
        )
        == ()
    )
    # Day 0 -> silent
    assert (
        extract_personal_special_date_cues(
            datetime(2026, 7, 27, 22, 0, tzinfo=SH), facts=[first_fact]
        )
        == ()
    )
    # Monthly non-milestone (1 month later) -> silent (strictly sparse!)
    assert (
        extract_personal_special_date_cues(
            datetime(2026, 8, 27, 12, 0, tzinfo=SH), facts=[first_fact]
        )
        == ()
    )

    # 6-month mark (2027-01-27): 2 days ahead & exact day
    hy_2d = extract_personal_special_date_cues(
        datetime(2027, 1, 25, 10, 0, tzinfo=SH), facts=[first_fact]
    )
    assert len(hy_2d) == 1 and hy_2d[0].label_zh == "后天认识满半年"

    hy_0d = extract_personal_special_date_cues(
        datetime(2027, 1, 27, 10, 0, tzinfo=SH), facts=[first_fact]
    )
    assert len(hy_0d) == 1 and hy_0d[0].label_zh == "认识满半年"
    assert "6-month acquaintance mark today (01-27)" in hy_0d[0].advisory_en

    # 1st annual anniversary (2027-07-27) & 2nd annual anniversary (2028-07-27)
    ann1 = extract_personal_special_date_cues(
        datetime(2027, 7, 27, 10, 0, tzinfo=SH), facts=[first_fact]
    )
    assert len(ann1) == 1 and ann1[0].label_zh == "认识满一周年"
    assert "1y since first contact today (07-27)" in ann1[0].advisory_en

    ann2 = extract_personal_special_date_cues(
        datetime(2028, 7, 26, 10, 0, tzinfo=SH), facts=[first_fact]
    )
    assert len(ann2) == 1 and ann2[0].label_zh == "明天认识满2周年"

    # Month-end clamping (2026-08-31 + 6 months -> 2027-02-28)
    clamp_cues = extract_personal_special_date_cues(
        datetime(2027, 2, 28, 10, 0, tzinfo=SH), first_contact_at="2026-08-31"
    )
    assert len(clamp_cues) == 1 and clamp_cues[0].label_zh == "认识满半年"


def test_n05_calendar_day_phrase_and_ambient_scene_integration() -> None:
    # Ordinary holiday without personal dates stays clean & compatible
    xmas = _calendar_day_phrase(
        datetime(2026, 12, 25, 19, 0, tzinfo=SH),
        {"calendar_context_tags": ["term:exam_week"]},
    )
    assert xmas == "12月25日周五（圣诞节、考试周、周末将至）"

    # Companion birthday + exam_week surfaces cleanly without dropping birthday
    bday_cal = _calendar_day_phrase(
        datetime(2027, 4, 12, 10, 0, tzinfo=SH),
        {"birth_date": "2005-04-12", "calendar_context_tags": ["term:exam_week"]},
    )
    assert bday_cal is not None
    assert "4月12日周一" in bday_cal
    assert "自己生日" in bday_cal
    assert "考试周" in bday_cal

    # _walking_in_ambient_scene surfaces verified world_seed birthday automatically via hash ref
    seed_path = Path(__file__).resolve().parents[1] / "configs" / "world_seed.yaml"
    seed_catalog = BiographicalLifecycleCatalog.from_yaml(
        path=seed_path, timezone_name="Asia/Shanghai"
    )
    ambient = _walking_in_ambient_scene(
        [
            {
                "season": "spring",
                "reviewed_timeline_ref": f"reviewed-biography:{seed_catalog.document_hash}",
                "current_residence_context_tags": ["residence:campus_dorm"],
            }
        ],
        logical_time=datetime(2027, 4, 11, 20, 0, tzinfo=SH),
    )
    assert ambient is not None
    assert "明天自己生日" in ambient
    assert "生日快乐" not in ambient  # ZERO hardcoded greeting scripts


def test_n05_proactive_ambient_presence_hook_and_256_char_budget() -> None:
    opp = _make_ambient_opportunity()
    ev = SimpleNamespace(payload=lambda: {})
    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        stable_identity_facts=("沈知栀，生日是2005年4月12日，来自浙江嘉兴。",),
    )

    # 1. Ordinary day: zero personal date clause, unchanged ambient_presence context
    proj_ordinary = SimpleNamespace(
        logical_time=datetime(2026, 11, 21, 14, 0, tzinfo=SH),
        facts=(),
        memory_understandings=(),
        committed_world_event_refs=(),
        message_observations=(),
    )
    assert _proactive_personal_date_clause(proj_ordinary, identity_frame=frame) == ""
    ctx_ordinary = _proactive_opportunity_context(
        opportunity=opp, event=ev, head=None, projection=proj_ordinary, identity_frame=frame
    )
    assert "Personal date note:" not in ctx_ordinary

    # 2. Companion birthday day: concise, strictly non-directive, survives 256-char advisory budget
    proj_bday = SimpleNamespace(
        logical_time=datetime(2027, 4, 12, 11, 0, tzinfo=SH),
        facts=(
            _make_fact_obj(
                predicate_code="profile.birthday",
                value={"date": "2003-04-13"},
                committed_at=datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc),
            ),
        ),
        memory_understandings=(),
        committed_world_event_refs=(),
        message_observations=(),
    )
    ctx_bday = _proactive_opportunity_context(
        opportunity=opp, event=ev, head=None, projection=proj_bday, identity_frame=frame
    )
    assert "Personal date note:" in ctx_bday
    assert "her birthday today (04-12)" in ctx_bday
    assert "counterpart birthday tomorrow (04-13)" in ctx_bday
    assert "Timing evidence only; she decides." in ctx_bday
    assert "happy birthday" not in ctx_bday.lower()
    assert "生日快乐" not in ctx_bday

    adv_val = _proactive_advisory_value(
        opportunity_context=ctx_bday, source_kind="ambient_presence"
    )
    assert len(adv_val) <= _ADVISORY_VALUE_MAX
    assert "Personal date note:" in adv_val
    assert "her birthday today (04-12)" in adv_val
    assert "Timing evidence only; she decides." in adv_val

    # 3. Combined with prospective cues: personal date note STILL survives inside 256-char budget
    proj_both = SimpleNamespace(
        logical_time=datetime(2027, 4, 12, 11, 0, tzinfo=SH),
        facts=(),
        memory_understandings=(
            {
                "status": "active",
                "facet": "prospective_concern",
                "summary": "他之前说今天下午三点要去参加软件工程毕设中期答辩还得交纸质材料",
                "selected_at": "2027-04-10T12:00:00+08:00",
            },
        ),
        committed_world_event_refs=(),
        message_observations=(),
    )
    ctx_both = _proactive_opportunity_context(
        opportunity=opp, event=ev, head=None, projection=proj_both, identity_frame=frame
    )
    adv_both = _proactive_advisory_value(
        opportunity_context=ctx_both, source_kind="ambient_presence"
    )
    assert len(adv_both) <= _ADVISORY_VALUE_MAX
    assert "Personal date note: her birthday today (04-12)." in adv_both
    assert "Prospective cues" in adv_both


def test_n05_read_only_epoch2_grounded_dates_verification() -> None:
    db_path = Path("/Users/geoff/Projects/Girl-Agent/data/companion.epoch2.sqlite")
    if not db_path.is_file():
        pytest.skip("production epoch2 sqlite not present in environment")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        wid = "world:companion-v2:qq-c2c:geoff"
        bio_row = conn.execute(
            "SELECT json_extract(event_json, '$.payload_json') "
            "FROM world_v2_events "
            "WHERE world_id = ? AND json_extract(event_json, '$.event_type') = 'BiographicalTimelineConfigured' "
            "ORDER BY ledger_sequence DESC LIMIT 1",
            (wid,),
        ).fetchone()
        assert bio_row is not None
        bio_doc = json.loads(bio_row[0])["document"]
        assert bio_doc["birth_date"] == "2005-04-12"

        doc_hash = hashlib.sha256(
            json.dumps(bio_doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        bio_ctx = {"reviewed_timeline_ref": f"reviewed-biography:{doc_hash}"}

        fact_rows = [
            json.loads(r[0])
            for r in conn.execute(
                "SELECT item_json FROM world_v2_head_state_items WHERE world_id = ? AND field = 'facts'",
                (wid,),
            )
        ]
    finally:
        conn.close()

    # Grounded facts verify earliest counterpart contact = 2026-07-27, no counterpart birthday
    assert (
        extract_personal_special_date_cues(
            datetime(2026, 11, 21, 14, 0, tzinfo=SH),
            biographical_context=bio_ctx,
            facts=fact_rows,
        )
        == ()
    )
    # Half-year milestone from 2026-07-27 -> 2027-01-27
    hy = extract_personal_special_date_cues(
        datetime(2027, 1, 27, 10, 0, tzinfo=SH),
        biographical_context=bio_ctx,
        facts=fact_rows,
    )
    assert any(c.kind == "relationship_milestone" and c.label_zh == "认识满半年" for c in hy)
    # Companion birthday -> 2027-04-12
    bd = extract_personal_special_date_cues(
        datetime(2027, 4, 12, 10, 0, tzinfo=SH),
        biographical_context=bio_ctx,
        facts=fact_rows,
    )
    assert any(c.kind == "companion_birthday" and c.label_zh == "自己生日" for c in bd)
    # 1st anniversary -> 2027-07-27
    an = extract_personal_special_date_cues(
        datetime(2027, 7, 27, 10, 0, tzinfo=SH),
        biographical_context=bio_ctx,
        facts=fact_rows,
    )
    assert any(c.kind == "relationship_milestone" and c.label_zh == "认识满一周年" for c in an)


# ---------------------------------------------------------------------------
# N06 (B76): Mutable self_narrative Layer + Revision / Supersession
# ---------------------------------------------------------------------------


def test_n06_self_narrative_contract_provider_guidance_and_revision_lifecycle() -> None:
    # 1. tool_contract description explicitly documents mutable self_narrative
    contract = tool_contract(
        capability_payload={
            "world_id": "world:test",
            "offered_tokens": ["m0", "m1"],
            "understanding_tokens": ["u0"],
            "understanding_source_tokens": ["m0", "m1"],
            "understanding_contract": UNDERSTANDING_CONTRACT,
            "source_binding": HOST_SOURCE_BINDING,
        },
        source_refs=("mem:0", "mem:1"),
        recall_allowed=False,
        compact_synthesis_transport=True,
        named_choices=True,
        quote_handles=True,
    )
    desc = contract.provider_tools[0]["function"]["description"]
    assert "self_narrative" in desc
    assert "revised or released" in desc

    # 2. structured_role provider payload injects ⑫ self_narrative guidance in compact & non-compact modes
    base_cap = {
        "offered_tokens": ["m0"],
        "memories": [
            {
                "token": "m0",
                "candidate": {"candidate_id": "c0"},
                "reading": {"source_excerpts": [{"text": "今天终于没硬撑着熬夜，直接把活推到明天了"}]},
            }
        ],
        "standing_understandings": [
            {
                "token": "u0",
                "facet": "self_narrative",
                "summary": "以前总觉得自己很能扛事，再累也不肯松口。",
            }
        ],
        "understanding_instruction": "⑪ relational_norms：两人自然长出的相处分寸。",
    }
    compact_payload = _memory_consolidation_provider_payload(base_cap, compact=True)
    assert "⑫ self_narrative" in compact_payload["understanding_instruction"]
    assert "revise 或 release" in compact_payload["understanding_instruction"]
    assert compact_payload["understanding_instruction"].count("⑫ self_narrative") == 1

    non_compact_payload = _memory_consolidation_provider_payload(base_cap, compact=False)
    assert "⑫ self_narrative" in non_compact_payload["understanding_instruction"]
    # Idempotent if already present
    again = _memory_consolidation_provider_payload(non_compact_payload, compact=False)
    assert again["understanding_instruction"].count("⑫ self_narrative") == 1

    # 3. Full retain -> revise -> release lifecycle validation on MemoryReviewBatch
    readings = {
        "m0": {"source_excerpts": [{"text": "今天排班撞车我没像以前那样硬扛，直接开口让人帮了把"}]},
        "m1": {"source_excerpts": [{"text": "其实真被晾了一整天我还是会介意，没自己嘴上说得那么无所谓"}]},
    }
    # Compact disposition=retain with 1 predecessor -> expands to operation="revise"
    compact_revise = expand_understanding_dispositions(
        {
            "contract": CONTRACT,
            "choices": [
                {"candidate_token": "m0", "disposition": "retain", "next_review_hours": 72},
                {"candidate_token": "m1", "disposition": "retain", "next_review_hours": 72},
            ],
            "understandings": [
                {
                    "disposition": "retain",
                    "predecessor_tokens": ["u0"],
                    "facet": "self_narrative",
                    "summary": "我最近才发现自己其实没以前那么爱硬撑了，真扛不住的时候开口求助反而松快。",
                    "confidence_bp": 7800,
                    "evidence_quotes": [
                        {"source_token": "m0", "quote": "没像以前那样硬扛，直接开口让人帮了把"}
                    ],
                },
                {
                    "disposition": "retain",
                    "predecessor_tokens": [],
                    "facet": "self_narrative",
                    "summary": "原以为我不在意消息被晾着，真碰上了心里还是会介意一阵。",
                    "confidence_bp": 7400,
                    "evidence_quotes": [
                        {"source_token": "m1", "quote": "真被晾了一整天我还是会介意"}
                    ],
                },
            ],
        }
    )
    validate_payload(
        compact_revise,
        frozenset({"m0", "m1"}),
        source_tokens={"m0", "m1"},
        predecessor_tokens={"u0"},
        readings=readings,
    )
    batch = MemoryReviewBatch.model_validate_json(json.dumps(compact_revise))
    assert [u.operation for u in batch.understandings or ()] == ["revise", "retain"]
    assert all(u.facet == "self_narrative" for u in batch.understandings or ())

    # Release an outdated self_narrative
    compact_release = expand_understanding_dispositions(
        {
            "contract": CONTRACT,
            "choices": [
                {"candidate_token": "m0", "disposition": "retain", "next_review_hours": 72},
            ],
            "understandings": [
                {
                    "disposition": "release",
                    "predecessor_tokens": ["u0"],
                    "facet": "self_narrative",
                    "summary": "早先觉得自己必须凡事硬扛的想法已经被近期经历推翻，不再成立。",
                    "confidence_bp": 8000,
                    "evidence_quotes": [
                        {"source_token": "m0", "quote": "没像以前那样硬扛，直接开口让人帮了把"}
                    ],
                }
            ],
        }
    )
    validate_payload(
        compact_release,
        frozenset({"m0"}),
        source_tokens={"m0"},
        predecessor_tokens={"u0"},
        readings=readings,
    )
    rel_batch = MemoryReviewBatch.model_validate_json(json.dumps(compact_release))
    assert rel_batch.understandings is not None and rel_batch.understandings[0].operation == "release"


def test_n06_self_narrative_no_bucketing_or_shared_prefix_collision() -> None:
    # Bucketing in memory_consolidation_runtime stays purely source_kind / subject_ref based
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    self_exp = SimpleNamespace(
        candidate_id="exp:self_narrative_source",
        values=SimpleNamespace(
            source_bindings=(SimpleNamespace(source_kind="experience", source_id="exp:1"),),
            subject_ref="agent:companion",
            subject_refs=None,
            status="active",
            reviewed_at=now - timedelta(days=2),
            review_due_at=now - timedelta(hours=1),
        ),
        updated_at=now - timedelta(hours=3),
    )
    cp_fact = SimpleNamespace(
        candidate_id="fact:cp",
        values=SimpleNamespace(
            source_bindings=(SimpleNamespace(source_kind="fact", source_id="fact:1"),),
            subject_ref="user:geoff",
            subject_refs=None,
            status="active",
            reviewed_at=now - timedelta(days=2),
            review_due_at=now - timedelta(hours=1),
        ),
        updated_at=now - timedelta(hours=3),
    )
    assert _is_counterpart_dyadic_candidate(self_exp) is False
    assert _is_counterpart_dyadic_candidate(cp_fact) is True
    batched = balanced_memory_batch([self_exp, cp_fact], limit=8)
    assert [c.candidate_id for c in batched] == ["fact:cp", "exp:self_narrative_source"]

    # self_narrative NEVER routes into shared_dialogue_callback or shared_history_and_relationship_milestones
    mats = {
        "logical_time": "2026-11-21T12:00:00+08:00",
        "memory_understandings": [
            {
                "status": "active",
                "facet": "self_narrative",
                "summary": "我最近才发现自己其实没以前那么爱硬撑了，累了愿意顺口承认。",
            },
            {
                "status": "superseded",
                "facet": "self_narrative",
                "summary": "早先总以为我无论多累都能一个人死扛到底。",
            },
        ],
    }
    assert _walking_in_shared_dialogue_callback(materials=mats) is None
    atlas = _build_core_life_atlas(mats, [], logical_time="2026-11-21T12:00:00+08:00")
    assert all("没以前那么爱硬撑" not in line for line in atlas.get("shared_history_and_relationship_milestones", []))
    assert all("没以前那么爱硬撑" not in line for line in atlas.get("counterpart_recent_claims_and_facts", []))
    arcs = atlas.get("active_life_arcs_and_recent_clusters", [])
    assert any(
        WAVE_A1_EPISTEMIC_TAGS["self_narrative"] in line and "没以前那么爱硬撑" in line
        for line in arcs
    )
    # Superseded self_narrative is never projected
    assert all("死扛到底" not in line for line in arcs)

    # Does NOT false-trigger epistemic_prior_knowledge_mismatch
    result = {
        "current_trigger_message": {
            "text": "我觉得你最近其实没以前那么爱硬撑了，挺好的呀",
        }
    }
    _annotate_unshared_materials_and_trigger(
        result,
        {
            **mats,
            "recent_dialogue": [{"speaker": "companion", "text": "刚吃完午饭歇会儿"}],
        },
    )
    assert "epistemic_prior_knowledge_mismatch" not in result["current_trigger_message"]


# ---------------------------------------------------------------------------
# N16: Rich First-Person Presentation, Proactive Spotlight & slim4 Hygiene
# ---------------------------------------------------------------------------


def test_n16_all_five_facets_first_person_no_jargon_and_slim4_zero_violations() -> None:
    now_iso = "2026-11-21T15:00:00+08:00"
    materials = {
        "logical_time": now_iso,
        "memory_understandings": [
            {
                "status": "active",
                "facet": "self_narrative",
                "source_ref": "u:sn_old",
                "updated_at": "2026-11-10T10:00:00+08:00",
                "summary": "沈知栀以前觉得自己不在意被人放鸽子。",
            },
            {
                "status": "active",
                "facet": "self_narrative",
                "source_ref": "u:sn_new",
                "updated_at": "2026-11-20T18:00:00+08:00",
                "summary": "原以为我不在意「被晾着」这种事，真碰上了心里还是会介意一阵。",
            },
            {
                "status": "active",
                "facet": "personal_longing",
                "source_ref": "u:pl",
                "summary": "知栀最近路过暗房教室，心里悄悄有点想学黑白胶片冲卷。",
            },
            {
                "status": "active",
                "facet": "cherished_object",
                "source_ref": "u:co",
                "summary": "他之前送的那枚绿色帆布书签我一直夹在随身笔记里。",
            },
            {
                "status": "active",
                "facet": "relational_norms",
                "source_ref": "u:rn",
                "summary": "我们俩平时互损带句玩笑话不往心里去，但聊正经烦心事都会收住。",
            },
            {
                "status": "active",
                "facet": "shared_wishlist",
                "source_ref": "u:sw",
                "summary": "随口聊过以后秋天一起去苏州平江路喝茶听评弹。",
            },
        ],
    }

    # 1. Atlas uses clean Chinese facet labels, zero English internal schema jargon, zero 「」 brackets
    atlas = _build_core_life_atlas(materials, [], logical_time=now_iso)
    all_atlas_lines = [line for lines in atlas.values() for line in lines]
    joined_atlas = "\n".join(all_atlas_lines)
    for jargon in (
        "self_narrative",
        "personal_longing",
        "cherished_object",
        "relational_norms",
        "shared_wishlist",
        "「",
        "」",
    ):
        assert jargon not in joined_atlas
    assert "[阶段心气:自我认识]" in joined_atlas
    assert "[阶段心气:心头小念头]" in joined_atlas
    assert "[阶段心气:常伴旧物]" in joined_atlas
    assert "[长期体会:共同畅想]" in joined_atlas
    assert "[长期体会:相处分寸]" in joined_atlas
    # Legacy third-person self references converted to first-person
    assert "知栀最近路过暗房教室" not in joined_atlas
    assert "我最近路过暗房教室" in joined_atlas

    # 2. Proactive attention spotlight surfaces all 5 facets cleanly (picking freshest self_narrative!)
    ref_to_id = {
        "u:sn_old": "S00",
        "u:sn_new": "S01",
        "u:pl": "S02",
        "u:co": "S03",
        "u:rn": "S04",
        "u:sw": "S05",
    }
    inner, pretext = extract_wave_a1_spotlight_understandings(materials, ref_to_id)
    assert [i["focus_kind"] for i in inner] == ["self_narrative", "personal_longing", "relational_norms"]
    assert [i["focus_kind"] for i in pretext] == ["cherished_object", "shared_wishlist"]
    by_kind = {item["focus_kind"]: item for item in (*inner, *pretext)}
    assert by_kind["self_narrative"]["citeable_id"] == "S01"
    assert "真碰上了心里还是会介意" in by_kind["self_narrative"]["text"]
    assert "「" not in by_kind["self_narrative"]["text"]
    assert "我最近路过暗房教室" in by_kind["personal_longing"]["text"]
    assert "知栀" not in by_kind["personal_longing"]["text"]
    for kind in ("self_narrative", "personal_longing", "cherished_object", "relational_norms", "shared_wishlist"):
        assert WAVE_A1_EPISTEMIC_TAGS[kind] in by_kind[kind]["text"]
        assert kind not in by_kind[kind]["text"]  # no raw English schema key in Chinese prose

    # 3. Spontaneous memory flash surfaces personal_longing, cherished_object, and self_narrative in first-person
    seen_flash_kinds: set[str] = set()
    for hour in range(24):
        fl = _walking_in_spontaneous_memory_flash(
            materials=materials,
            logical_time=datetime(2026, 11, 21, hour, 0, tzinfo=timezone.utc),
        )
        assert fl is not None
        assert fl.startswith("脑海顺带闪过的旧事：")
        assert "「" not in fl and "」" not in fl
        assert "知栀" not in fl
        for kind in ("self_narrative", "personal_longing", "cherished_object"):
            if WAVE_A1_EPISTEMIC_TAGS[kind] in fl:
                seen_flash_kinds.add(kind)
    assert seen_flash_kinds == {"self_narrative", "personal_longing", "cherished_object"}

    # Anti-repetition suppresses recently mentioned self_narrative
    sn_only = {
        "logical_time": now_iso,
        "memory_understandings": [
            {
                "status": "active",
                "facet": "self_narrative",
                "summary": "原以为我不在意被晾着这种事，真碰上了心里还是会介意一阵。",
            }
        ],
    }
    assert (
        _walking_in_spontaneous_memory_flash(
            materials=sn_only,
            companion_texts=["原以为我不在意被晾着这种事，真碰上了心里还是会介意一阵"],
            logical_time=datetime(2026, 11, 21, 15, 0, tzinfo=SH),
        )
        is None
    )

    # 4. slim4 single-place hygiene & audit_slim4_context_health pass with ZERO violations
    packet = {
        "inner_life_snapshot": {
            "materials": {
                **materials,
                "memory_understandings": [
                    mu for mu in materials["memory_understandings"] if mu["source_ref"] != "u:sn_old"
                ],
            }
        },
        "context_window": {
            "core_life_atlas": atlas,
            "inner_continuity_narrative": "不应残留的第四层复述",
        },
        "current_trigger_message": {
            "text": "今晚打算干嘛呀",
            "current_inner_moment": (
                "此刻时间：20:10（晚上）；眼前环境余光：校内宿舍起居空间，11月21日周六（周末时段）；"
                "脑海顺带闪过的旧事：[动态自我认识，可随新经历修正] 原以为我不在意被晾着这种事，真碰上了心里还是会介意一阵"
            ),
        },
    }
    cleaned = enforce_single_place_slim4_hygiene(packet)
    health = audit_slim4_context_health(cleaned)
    assert health.violations == ()
    assert health.max_self_prose_regions <= 1
    assert health.legacy_corner_bracket_count == 0
    assert health.inner_continuity_redundant is False
    assert health.has_non_present_inner_moment_clauses is False
