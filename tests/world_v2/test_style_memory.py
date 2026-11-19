from __future__ import annotations
import asyncio
from datetime import UTC, datetime, timedelta
import httpx
import pytest
from companion_daemon.llm import DeepSeekChatModel
from companion_daemon.world_v2.character_interior.inbound_author import _InboundCharacterAuthor
from companion_daemon.world_v2.character_interior.inbound_context_window import bounded_inbound_context
from companion_daemon.world_v2.character_interior.style_memory import (
    SQLiteStyleMemoryStore,
    extract_expression_habits,
    extract_jargon_candidates,
    is_clean_style_habit,
)
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.visible_independent_review_configuration import GroundedVisibleReviewer
from test_slim_atomic_author import _CurrentSlimHTTP, _slim
def test_expression_habit_filter_blocks_ai_slop_and_meta():
    assert not is_clean_style_habit("我不是讨厌早起，而是真的睡不醒")
    assert not is_clean_style_habit("不是说不可以，只是比较麻烦")
    assert not is_clean_style_habit("综上所述，我觉得这样安排比较合理")
    assert not is_clean_style_habit("这个事在S01里已经写过了")
    assert not is_clean_style_habit("不然真要把我身体搞垮了（揉眼睛）")
    assert not is_clean_style_habit("下次再也不熬夜了(握拳)")
    assert not is_clean_style_habit("不过你说得对，下次不能这么惯着了")
    assert is_clean_style_habit("哈哈真的假的呀")
    habits = extract_expression_habits(
        "笑死，你这也太拼了。不然真要把我身体搞垮了（揉眼睛）。不过好在都搞定啦。不是不支持你，而是担心你累坏。"
    )
    assert habits == ("笑死，你这也太拼了",)
    jargon = dict(extract_jargon_candidates("这几天确实有点拼头了，我们组明天的早八真是要命，还得赶ddl"))
    assert "早八" in jargon
    assert "ddl" in jargon
    assert "头了" not in jargon
    assert "这几" not in jargon
    assert "们组" not in jargon
    assert "点拼头" not in jargon
    assert "组明天" not in jargon
    noisy = dict(
        extract_jargon_candidates(
            "连人影都见不着，开会时间都挤不出来，到底忙啥啊，改排版改到凌晨两点，睡饱才有力气吐槽，熬成这样周末太早别叫我起不来，强多了，咱俩这没提醒会儿"
        )
    )
    for broken in (
        "见不",
        "挤不",
        "底忙啥",
        "改排版改",
        "凌晨两点",
        "睡饱才",
        "熬成这样周末",
        "早别叫",
        "起不",
        "强多",
        "咱俩这",
        "没提醒",
        "会儿",
    ):
        assert broken not in noisy
def test_jargon_miner_and_offline_bigram_retrieval(tmp_path):
    store = SQLiteStyleMemoryStore(
        path=tmp_path / "world.sqlite",
        world_id="world:test",
    )
    try:
        rows = [
            {
                "dialogue_id": "d1",
                "speaker": "counterpart",
                "text": "明天的早八真是要命，还得赶ddl",
                "occurred_at": "2026-11-10T08:00:00+08:00",
            },
            {
                "dialogue_id": "d2",
                "speaker": "companion",
                "text": "救命，早八加ddl直接连环暴击了属于是",
                "occurred_at": "2026-11-10T08:01:00+08:00",
            },
            {
                "dialogue_id": "d3",
                "speaker": "counterpart",
                "text": "周末去猫咖撸猫放松一下，早八加ddl真顶不住",
                "occurred_at": "2026-11-10T12:00:00+08:00",
            },
            {
                "dialogue_id": "d4",
                "speaker": "companion",
                "text": "冲冲冲，记得多拍点小猫咪发我，灭霸穿校服跑早操",
                "occurred_at": "2026-11-10T12:01:00+08:00",
            },
            {
                "dialogue_id": "d5",
                "speaker": "counterpart",
                "text": "今天也有早八",
                "continuity_reasons": ["current_turn"],
            },
        ]
        first_added = store.sync_from_dialogue(rows)
        second_added = store.sync_from_dialogue(rows)
        assert first_added >= 2
        assert second_added == 0, "idempotent sync must not duplicate already-mined turns"
        anchors = store.retrieve_anchors(query_text="今晚也在赶ddl，明天又是早八")
        assert len(anchors.spoken_style_anchors) >= 1
        assert anchors.spoken_style_anchors[0]["habit"] == "救命，早八加ddl直接连环暴击了属于是"
        unrelated = store.retrieve_anchors(query_text="完全无关的另一件事完全不搭边")
        assert unrelated.spoken_style_anchors == ()
        jargon_terms = {item["term"] for item in anchors.recent_jargon}
        assert {"早八", "ddl"} <= jargon_terms
        assert "今天" not in jargon_terms and "什么" not in jargon_terms
        store.record_delivered_turn(
            situation_text="刚去操场跑了两圈好喘",
            companion_texts=("慢慢走别急着坐下", "先喝点温水缓一缓"),
            turn_key="multi-bubble",
        )
        deduped = store.retrieve_anchors(query_text="去操场跑完好喘")
        assert len([item for item in deduped.spoken_style_anchors if item["situation"] == "刚去操场跑了两圈好喘"]) == 1
    finally:
        store.close()
def test_style_memory_embedding_similarity_and_graceful_fallback(tmp_path):
    class _FakeEmbedding:
        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            vectors: list[tuple[float, ...]] = []
            for text in texts:
                if "雨" in text or "伞" in text:
                    vectors.append((0.95, 0.05))
                else:
                    vectors.append((0.05, 0.95))
            return tuple(vectors)
    store = SQLiteStyleMemoryStore(
        path=tmp_path / "emb.sqlite",
        world_id="world:emb",
        semantic_embedding=_FakeEmbedding(),
    )
    try:
        store.record_delivered_turn(
            situation_text="外面突然暴雨",
            companion_texts=("还好没出门哈哈",),
            turn_key="t1",
        )
        store.record_delivered_turn(
            situation_text="食堂新开了面馆",
            companion_texts=("走啊晚上去尝尝",),
            turn_key="t2",
        )
        matched = store.retrieve_anchors(query_text="忘带伞淋了雨")
        assert matched.spoken_style_anchors[0]["habit"] == "还好没出门哈哈"
    finally:
        store.close()
    class _FailingEmbedding:
        def embed(self, _texts: tuple[str, ...]):
            raise RuntimeError("embedding service offline")
    fallback_store = SQLiteStyleMemoryStore(
        path=tmp_path / "fallback.sqlite",
        world_id="world:emb",
        semantic_embedding=_FailingEmbedding(),
    )
    try:
        fallback_store.record_delivered_turn(
            situation_text="图书馆抢座好难",
            companion_texts=("早起去三楼占靠窗的",),
            turn_key="f1",
        )
        anchors = fallback_store.retrieve_anchors(query_text="图书馆抢座")
        assert anchors.spoken_style_anchors[0]["habit"] == "早起去三楼占靠窗的"
    finally:
        fallback_store.close()
def test_bounded_inbound_context_emits_style_keys_only_when_nonempty():
    now = datetime(2026, 11, 12, 14, 0, tzinfo=UTC)
    base_packet = {
        "inner_life_snapshot": {
            "logical_time": now.isoformat(),
            "materials": {
                "recent_dialogue": [
                    {
                        "dialogue_id": "d1",
                        "speaker": "counterpart",
                        "text": "走吗去买奶茶",
                        "occurred_at": (now - timedelta(minutes=2)).isoformat(),
                        "continuity_reasons": ["current_turn"],
                    }
                ],
                "situation": {"location_ref": "loc:dorm"},
                "cognition": {},
                "recent_self_experiences": [],
                "perception": {},
                "remembered_material": {},
                "relationship": {},
                "world_context": {},
            },
        }
    }
    plain = bounded_inbound_context(base_packet)
    assert "spoken_style_anchors" not in plain["context_window"]
    assert "recent_jargon" not in plain["context_window"]
    assert "style_memory_note" not in plain["context_window"]
    enriched = bounded_inbound_context(
        base_packet,
        spoken_style_anchors=[{"situation": "约买奶茶", "habit": "走啊我要少冰"}],
        recent_jargon=[{"term": "少冰", "context": "少冰三分糖", "count": 2}],
    )
    cw = enriched["context_window"]
    assert cw["spoken_style_anchors"] == [{"situation": "约买奶茶", "habit": "走啊我要少冰"}]
    assert cw["recent_jargon"] == [{"term": "少冰", "context": "少冰三分糖", "count": 2}]
    assert "语感" in cw["style_memory_note"]
@pytest.mark.asyncio
async def test_inbound_author_syncs_and_surfaces_style_memory_into_context_window(tmp_path):
    store = SQLiteStyleMemoryStore(path=tmp_path / "author_style.sqlite", world_id="world:author")
    now = datetime(2026, 11, 12, 15, 0, tzinfo=UTC)
    http = _CurrentSlimHTTP(first_payload={**_slim(), "messages": ["走起呀"]})
    models = [
        DeepSeekChatModel(
            "offline",
            "https://fixture.invalid",
            "fixture",
            thinking_enabled=False,
            transport=httpx.MockTransport(http),
        )
        for _ in range(2)
    ]
    capabilities = QQ_NAPCAT_EXPRESSION_CAPABILITIES.model_copy(update={"private_turn_state_mode": "required"})
    author = _InboundCharacterAuthor(
        flash_model=models[0],
        expression_capabilities=capabilities,
        require_explicit_authored_decision_fields=True,
        whole_candidate_mode=True,
        atomic_tool_envelope_version="slim2",
        inbound_context_window=True,
        visible_source_review_model=GroundedVisibleReviewer(source_model=models[1]),
        visible_source_review_version="25",
        style_memory_store=store,
    )
    try:
        store.record_delivered_turn(
            situation_text="昨晚熬夜写ddl写不完了",
            companion_texts=("摸摸头，写完ddl我请你喝热可可",),
            counterpart_texts=("昨晚熬夜写ddl写不完了",),
            turn_key="older-turn-1",
            occurred_at=(now - timedelta(days=2)).isoformat(),
        )
        packet = {
            "inner_life_snapshot": {
                "logical_time": now.isoformat(),
                "materials": {
                    "recent_dialogue": [
                        {
                            "dialogue_id": "turn1-u",
                            "speaker": "counterpart",
                            "text": "今晚熬夜写ddl好累",
                            "occurred_at": (now - timedelta(minutes=10)).isoformat(),
                        },
                        {
                            "dialogue_id": "turn1-a",
                            "speaker": "companion",
                            "text": "这句刚发过不用回喂",
                            "occurred_at": (now - timedelta(minutes=9)).isoformat(),
                        },
                        {
                            "dialogue_id": "turn2-u",
                            "speaker": "counterpart",
                            "text": "我也快被ddl逼疯了",
                            "occurred_at": now.isoformat(),
                            "continuity_reasons": ["current_turn"],
                        },
                    ],
                    "situation": {"location_ref": "loc:dorm"},
                    "cognition": {},
                    "recent_self_experiences": [],
                    "perception": {},
                    "remembered_material": {},
                    "relationship": {},
                    "world_context": {},
                },
            }
        }
        bounded = await author._bounded_inbound_context(packet)
        cw = bounded["context_window"]
        assert any(item["habit"] == "摸摸头，写完ddl我请你喝热可可" for item in cw["spoken_style_anchors"])
        assert all(item["habit"] != "这句刚发过不用回喂" for item in cw["spoken_style_anchors"])
        assert any(item["term"] == "ddl" for item in cw["recent_jargon"])
    finally:
        store.close()
        await asyncio.gather(*(m.aclose() for m in models))


def test_style_memory_production_disables_self_echo_isolates_companion_jargon_and_expires_ttl(tmp_path):
    store = SQLiteStyleMemoryStore(
        path=tmp_path / "prod_style.sqlite",
        world_id="world:prod",
        enable_self_style_anchors=False,
        ttl_days=30,
    )
    now = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
    try:
        # Companion-only phrasing & weird symbol hallucinations must NEVER enter habits or counterpart_jargon
        store.record_delivered_turn(
            situation_text="你现在在吃什么嘛",
            companion_texts=(
                "▲ 我人都还在队伍里站着呢，灭霸穿校服跑早操",
                "灭霸穿校服跑早操真的笑死",
            ),
            counterpart_texts=(),
            turn_key="comp-only",
            occurred_at=now.isoformat(),
        )
        # Old counterpart slang (45 days ago) should expire under 30-day TTL
        store.record_delivered_turn(
            situation_text="",
            companion_texts=(),
            counterpart_texts=("国庆去爬青城山累瘫了", "青城山台阶太陡"),
            turn_key="old-jargon",
            occurred_at=(now - timedelta(days=45)).isoformat(),
        )
        # Fresh counterpart slang (2 days ago) used >= 2 times should survive
        store.record_delivered_turn(
            situation_text="",
            companion_texts=(),
            counterpart_texts=("今晚又赶论文ddl", "论文ddl写到头秃"),
            turn_key="fresh-jargon",
            occurred_at=(now - timedelta(days=2)).isoformat(),
        )
        anchors = store.retrieve_anchors(query_text="你现在在吃什么嘛 赶ddl", now=now)
        assert anchors.spoken_style_anchors == ()
        terms = {item["term"] for item in anchors.recent_jargon}
        assert "ddl" in terms
        assert "灭霸" not in terms
        assert "早操" not in terms
        assert "青城山" not in terms
        assert not is_clean_style_habit("▲ 我人都还在队伍里站着呢")
    finally:
        store.close()


def test_turn_store_prune_terminal_respects_exclude_purposes(tmp_path):
    import sqlite3
    from companion_daemon.world_v2.character_interior.turn_store import (
        open_sqlite_character_interior_turn_store,
    )

    db_path = tmp_path / "turns.sqlite"
    store = open_sqlite_character_interior_turn_store(path=db_path, world_id="world:test")
    old_ts = datetime(2026, 10, 1, 0, 0, tzinfo=UTC).isoformat()
    recent_ts = datetime(2026, 11, 18, 0, 0, tzinfo=UTC).isoformat()
    try:
        with sqlite3.connect(db_path) as conn:
            for idx, (purpose, state, ts) in enumerate(
                [
                    ("world_stimulus_appraisal", "terminal", old_ts),
                    ("inbound_turn", "terminal", old_ts),
                    ("fact_memory_retention", "terminal", old_ts),
                    ("prehistory_memory_batch", "terminal", old_ts),
                    ("inbound_turn", "terminal", recent_ts),
                    ("inbound_turn", "claimed", old_ts),
                ]
            ):
                conn.execute(
                    """
                    INSERT INTO world_v2_character_interior_turns (
                        world_id, actor_ref, inner_turn_id, phase, purpose,
                        subject_ref, trigger_ref, cursor_json, request_hash,
                        snapshot_id, snapshot_hash, capability_hash, state,
                        lease_owner, lease_expires_at, terminal_result_json, terminal_result_hash,
                        attempt_ordinal, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "world:test",
                        "agent:companion",
                        f"turn:{idx}",
                        "consider",
                        purpose,
                        f"subj:{idx}",
                        f"trig:{idx}",
                        "{}",
                        f"rh:{idx}",
                        f"sid:{idx}",
                        f"sh:{idx}",
                        f"ch:{idx}",
                        state,
                        None if state == "terminal" else "owner:1",
                        None if state == "terminal" else ts,
                        "{}" if state == "terminal" else None,
                        "th" if state == "terminal" else None,
                        1,
                        ts,
                    ),
                )
            conn.commit()
        pruned = store.prune_terminal(
            world_id="world:test",
            before=datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
            limit=100,
            exclude_purposes=("fact_memory_retention", "prehistory_memory_batch"),
        )
        assert pruned == 2
        with sqlite3.connect(db_path) as conn:
            remaining = {
                (r[0], r[1], r[2])
                for r in conn.execute(
                    "SELECT inner_turn_id, purpose, state FROM world_v2_character_interior_turns"
                ).fetchall()
            }
        assert remaining == {
            ("turn:2", "fact_memory_retention", "terminal"),
            ("turn:3", "prehistory_memory_batch", "terminal"),
            ("turn:4", "inbound_turn", "terminal"),
            ("turn:5", "inbound_turn", "claimed"),
        }
    finally:
        store.close()

