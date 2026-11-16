"""Tests for Bilibili popular video external perception and video-sharing source closure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json

import httpx
import pytest

from companion_daemon.world_v2.expression_draft import (
    ExpressionBeatDraftChoice,
    ExpressionDraft,
    PrivateTurnState,
     TEXT_ONLY_EXPRESSION_CAPABILITIES,
    WorldClaimDraft,
    materialize_expression_draft,
    world_claim_source_refs_by_scope,
)
from companion_daemon.world_v2.external_perception_events import (
    ExternalPerceptionChannelProof,
    ExternalPerceptionProjection,
    ExternalSignalSnapshotProjection,
    compile_external_perception_life_influences,
)
from companion_daemon.world_v2.external_world_perception import (
    BILIBILI_POPULAR_URL,
    BilibiliPopularAdapter,
    build_production_source_profiles,
    load_external_perception_source_registry,
)
from companion_daemon.world_v2.deliberation import ModelInput, ModelRoute, TriggerMessage
from companion_daemon.world_v2.model_facing_context import compact_chat_model_facing_context
from companion_daemon.world_v2.proposal_envelope import ProposalEvidenceRef


@pytest.mark.asyncio
async def test_bilibili_popular_adapter_parses_video_items_and_rejects_malformed() -> None:
    payload = {
        "code": 0,
        "message": "0",
        "ttl": 1,
        "data": {
            "list": [
                {
                    "bvid": "BV1xx411c7mD",
                    "title": "挑战在大学食堂连吃一周减脂餐，第3天破防了",
                    "desc": "本来想认真减脂，结果阿姨手抖之后直接加了一碗红烧肉",
                    "tname": "日常",
                    "pubdate": 1761350400,
                    "owner": {"mid": 12345, "name": "阿柴今天吃什么"},
                    "stat": {"view": 528000, "like": 46200, "danmaku": 3100},
                    "rcmd_reason": {"content": "百万播放"},
                },
                {
                    "bvid": "invalid_bvid",
                    "title": "bad item",
                    "pubdate": 1761350400,
                },
            ]
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == BILIBILI_POPULAR_URL
        assert request.headers.get("referer") == "https://www.bilibili.com/"
        return httpx.Response(
            200,
            headers={"content-type": "application/json; charset=utf-8"},
            content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = BilibiliPopularAdapter(http_client=client)
        now = datetime(2026, 10, 25, 6, 0, tzinfo=UTC)
        page = await adapter.fetch(
            after=None,
            observed_at=now,
            deadline_at=now + timedelta(seconds=10),
            limit=10,
        )

    assert len(page.items) == 1
    assert page.parser_rejected_item_count == 1
    item = page.items[0]
    assert item.upstream_item_id == "bvid:BV1xx411c7mD"
    assert item.signal_kind == "bilibili_popular_video"
    assert item.canonical_url == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert "【日常】挑战在大学食堂连吃一周减脂餐，第3天破防了（UP主：阿柴今天吃什么）" == item.headline
    assert "UP主：阿柴今天吃什么" in item.licensed_summary
    assert "热门标签：百万播放" in item.licensed_summary
    assert "播放 52.8万" in item.licensed_summary
    assert "https://www.bilibili.com/video/BV1xx411c7mD" in item.licensed_summary


def test_checked_in_bilibili_registry_loads_and_builds_live_profiles() -> None:
    registry = load_external_perception_source_registry(
        "configs/external-perception-sources.bilibili.json"
    )
    enabled = [item for item in registry.sources if item.enabled]
    assert any(
        item.source_id == "cn.social.bilibili.popular.v1"
        and item.adapter_kind == "bilibili_popular"
        and item.policy.may_quote
        and item.policy.may_expose_to_character_model
        and item.policy.may_freeze_durable_snapshot
        for item in enabled
    )
    client = httpx.AsyncClient(trust_env=False)
    try:
        result = build_production_source_profiles(
            deployment_mode="live",
            registry_path="configs/external-perception-sources.bilibili.json",
            http_client=client,
        )
        assert result.status == "ready"
        assert any(
            isinstance(profile.adapter, BilibiliPopularAdapter)
            for profile in result.source_profiles
        )
    finally:
        # No network I/O was performed.
        pass


def test_external_perception_influence_preserves_url_and_authorizes_world_claims() -> None:
    from companion_daemon.world_v2.external_perception_events import (
        canonical_external_perception_json,
        external_perception_value_hash,
    )
    from companion_daemon.world_v2.schemas import ProjectionCursor

    visible_material = {
        "headline": "【日常】挑战在大学食堂连吃一周减脂餐，第3天破防了（UP主：阿柴今天吃什么）",
        "canonical_url": "https://www.bilibili.com/video/BV1xx411c7mD",
    }
    visible_json = canonical_external_perception_json(visible_material)
    visible_hash = external_perception_value_hash(visible_material)
    snapshot = ExternalSignalSnapshotProjection(
        snapshot_ref="ext-snapshot:bili:1",
        signal_revision_ref="ext-rev:bili:1",
        source_id="cn.social.bilibili.popular.v1",
        upstream_publisher_ref="publisher:bilibili",
        upstream_item_id="bvid:BV1xx411c7mD",
        source_policy_revision="bilibili-popular-direct-api-live-2026-10-25",
        source_payload_hash="1" * 64,
        normalized_hash="2" * 64,
        headline="【日常】挑战在大学食堂连吃一周减脂餐，第3天破防了（UP主：阿柴今天吃什么）",
        licensed_summary="B站热门视频《挑战在大学食堂连吃一周减脂餐，第3天破防了》（BV号：BV1xx411c7mD）；UP主：阿柴今天吃什么；链接：https://www.bilibili.com/video/BV1xx411c7mD",
        canonical_url="https://www.bilibili.com/video/BV1xx411c7mD",
        published_at=datetime(2026, 10, 25, 5, 0, tzinfo=UTC),
        observed_at=datetime(2026, 10, 25, 5, 30, tzinfo=UTC),
        expires_at=datetime(2026, 10, 25, 11, 30, tzinfo=UTC),
        model_visible_material_json=visible_json,
        model_visible_material_hash=visible_hash,
        may_expose_to_character_model=True,
        may_quote=True,
        may_freeze_durable_snapshot=True,
        acceptance_id="acc:bili:1",
        attention_attempt_id="attempt:1",
        model_result_event_ref="event:model:1",
        model_result_event_payload_hash="4" * 64,
        accepted_event_ref="event:external-perception:snapshot:1",
        accepted_event_payload_hash="3" * 64,
        accepted_world_revision=10,
    )
    perception = ExternalPerceptionProjection(
        acceptance_id="acc:bili:1",
        perception_id="ext-perception:bili:1",
        actor_ref="character:shen_zhizhi",
        attention_attempt_id="attempt:1",
        window_id="window:1",
        pinned_cursor=ProjectionCursor(
            world_revision=10,
            deliberation_revision=1,
            ledger_sequence=10,
        ),
        encountered_world_time=datetime(2026, 10, 25, 5, 35, tzinfo=UTC),
        observed_wall_time=datetime(2026, 10, 25, 5, 35, tzinfo=UTC),
        candidate_ref="candidate:bili:1",
        candidate_snapshot_hash="5" * 64,
        snapshot_ref="ext-snapshot:bili:1",
        snapshot_event_ref="event:external-perception:snapshot:1",
        snapshot_event_payload_hash="3" * 64,
        channel=ExternalPerceptionChannelProof(
            channel_ref="channel:public_information_read:bili",
            channel_kind="public_information_feed",
            proof_refs=("event:cap:bili",),
            proof_hash="7" * 64,
            access_summary="public Bilibili popular feed",
        ),
        subjective_summary="刚刷B站看到一个挑战在大学食堂吃一周减脂餐结果第3天被红烧肉破防的视频，太真实了",
        epistemic_notes="B站热门公开视频，仅代表UP主发布的视频内容",
        attended_context_refs=("situation:1",),
        attention_model_result_ref="call:1",
        attention_model_event_ref="event:model:1",
        attention_model_event_payload_hash="4" * 64,
        privacy_class="shareable",
        accepted_event_ref="event:external-perception:recorded:1",
        accepted_event_payload_hash="6" * 64,
        accepted_world_revision=11,
    )

    class _Proj:
        external_signal_snapshots = (snapshot,)
        external_perceptions = (perception,)

    influences = compile_external_perception_life_influences(_Proj())
    assert len(influences) == 1
    inf = influences[0]
    assert inf.canonical_url == "https://www.bilibili.com/video/BV1xx411c7mD"

    raw_context = {
        "world_id": "world:test",
        "actor_ref": "character:shen_zhizhi",
        "consumer_scope": "character_cognition",
        "context_compiler_version": "v2",
        "logical_time": "2026-10-25T06:00:00+00:00",
        "world_revision": 12,
        "deliberation_revision": 1,
        "ledger_sequence": 12,
        "viewer_privacy_ceiling": "private",
        "slices": {
            "perception_results": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": inf.influence_id,
                        "source_ref": inf.influence_id,
                        "privacy_class": "private",
                        "value": inf.model_dump(mode="json"),
                        "source_bindings": [
                            {
                                "ref": inf.source_event_ref,
                                "source_kind": "committed_event",
                                "authority_type": "ExternalPerceptionRecorded",
                                "source_world_revision": inf.source_world_revision,
                                "immutable_hash": "6" * 64,
                            }
                        ],
                    }
                ],
            }
        },
    }
    compacted_json = compact_chat_model_facing_context(json.dumps(raw_context))
    compacted = json.loads(compacted_json)
    lanes = world_claim_source_refs_by_scope(
        context=compacted,
        stable_identity_source_refs=frozenset(),
    )
    assert inf.influence_id in lanes["current_world"]
    assert inf.influence_id in lanes["past_world"]

    req = ModelInput(
        call_id="call:share:1",
        attempt_id="attempt:share:1",
        route=ModelRoute(
            tier="flash",
            reason_code="test",
            router_version="test.v1",
        ),
        trigger_ref="event:obs:1",
        evaluated_world_revision=12,
        evaluated_deliberation_revision=1,
        evaluated_ledger_sequence=12,
        capsule_id="7" * 64,
        model_content_json=json.dumps(raw_context),
        trigger_evidence=(
            ProposalEvidenceRef(
                ref_id="event:obs:1",
                evidence_kind="observed_message",
                source_world_revision=12,
                immutable_hash="sha256:" + "8" * 64,
            ),
        ),
        trigger_message=TriggerMessage(
            event_ref="event:obs:1",
            observation_ref="event:obs:1",
            actor="user:1",
            channel="qq",
            reply_target="qq:private:1",
            text="在干嘛呢",
            source_world_revision=12,
            event_payload_hash="sha256:" + "8" * 64,
        ),
    )
    draft_dict = ExpressionDraft(
        private_turn_state=PrivateTurnState(
            contract="private-turn-state.1",
            inner_state_summary="正摸鱼刷B站看到个减脂餐被红烧肉破防的视频，顺手发给他乐一下",
            attended_source_refs=(inf.influence_id,),
        ),
        timing_choice="now",
        turn_posture="continue",
        stance="warm_engaged",
        confidence=8500,
        brief_rationale="share funny bilibili video",
        impulse_summary="share video",
        beats=(
            ExpressionBeatDraftChoice(
                modality="text",
                text="刚在B站刷到阿柴今天吃什么的《挑战在大学食堂连吃一周减脂餐，第3天破防了》，看到阿姨手抖加红烧肉那段笑死我了 https://www.bilibili.com/video/BV1xx411c7mD",
            ),
        ),
        world_claims=(
            WorldClaimDraft(
                claim_text="刚在B站刷到UP主阿柴今天吃什么的视频《挑战在大学食堂连吃一周减脂餐，第3天破防了》（BV1xx411c7mD）",
                scope="past_world",
                source_refs=(inf.influence_id,),
            ),
        ),
    ).model_dump(mode="json")

    proposal = materialize_expression_draft(
        value=draft_dict,
        request=req,
        capabilities=TEXT_ONLY_EXPRESSION_CAPABILITIES,
        private_state_context_json=compacted_json,
    )
    assert any(
        ev.ref_id == "event:external-perception:recorded:1"
        and ev.evidence_kind == "committed_world_event"
        for ev in proposal.evidence_refs
    )


def test_bilibili_vision_and_funnel_helpers_match_dsh_bili_scroll_invariants() -> None:
    import io
    import struct
    from PIL import Image
    from companion_daemon.world_v2.external_world_perception.bilibili import (
        _cover_url,
        _crop_tile,
        _https,
        _image_headers,
        _should_inspect_frames,
        _snapshot_entries,
        _unpack_pvdata_entries,
    )

    assert _https("http://i0.hdslb.com/a.jpg") == "https://i0.hdslb.com/a.jpg"
    assert _https("//i0.hdslb.com/b.jpg") == "https://i0.hdslb.com/b.jpg"
    assert _cover_url("http://i0.hdslb.com/d.jpg@1c.png") == "https://i0.hdslb.com/d.jpg@512w.jpg"
    assert sorted(k.lower() for k in _image_headers()) == ["referer", "user-agent"]

    # 6-hour video seconds must not be mistaken for milliseconds
    sec = {"index": [0, 0, 5, 10, 5538, 22163]}
    assert [t for t, _ in _snapshot_entries(sec, 22164.0)] == [0.0, 0.0, 5.0, 10.0, 5538.0, 22163.0]
    ms = {"index": [0, 5000, 22163000]}
    assert [t for t, _ in _snapshot_entries(ms, 22164.0)] == [0.0, 5.0, 22163.0]

    pv_raw = struct.pack(">3H", 0, 12, 48)
    assert _unpack_pvdata_entries(pv_raw) == [(0.0, 0), (12.0, 1), (48.0, 2)]

    # 2x1 sprite sheet: tile 1 should crop the right half (480x270 blue tile)
    sheet = Image.new("RGB", (960, 270), (255, 0, 0))
    sheet.paste(Image.new("RGB", (480, 270), (0, 0, 255)), (480, 0))
    buf = io.BytesIO()
    sheet.save(buf, format="PNG")
    tile_bytes = _crop_tile(buf.getvalue(), 1, 480, 270)
    cropped = Image.open(io.BytesIO(tile_bytes)).convert("RGB")
    assert cropped.size == (480, 270)
    r, _g, b = cropped.getpixel((240, 135))
    assert r < 40 and b > 200

    # Subtitle-first gating: rich talk subtitle skips vision; missing subtitle or visual category triggers vision
    long_talk_sub = (
        "[0s]今天跟大家聊聊我们组上周重构数据库遇到的一个奇葩死锁问题 "
        "[15s]当时线上告警突然响了，我们排查了整整三个小时才发现是事务隔离级别配错了 "
        "[40s]最后把索引顺序调过来之后延迟立刻降到了两毫秒以内，真的太刺激了"
    )
    assert _should_inspect_frames(entry={"tname": "社科·法律·心理"}, subtitle_excerpt=long_talk_sub) is False
    assert _should_inspect_frames(entry={"tname": "美食制作"}, subtitle_excerpt=long_talk_sub) is True
    assert _should_inspect_frames(entry={"tname": "日常"}, subtitle_excerpt="") is True


@pytest.mark.asyncio
async def test_inbound_qq_bilibili_json_card_and_shortlink_enrichment() -> None:
    from companion_daemon.world_v2.external_world_perception.bilibili import (
        _INBOUND_BILI_SUMMARY_CACHE,
        _VIDEO_ENRICHMENT_CACHE,
        enrich_qq_fragment_with_bilibili_video,
    )
    from companion_daemon.world_v2.qq_ingress_policy import normalize_onebot_qq_ingress

    _INBOUND_BILI_SUMMARY_CACHE.clear()
    _VIDEO_ENRICHMENT_CACHE.clear()

    bili_card_json = json.dumps(
        {
            "app": "com.tencent.miniapp_01",
            "prompt": "[QQ小程序]哔哩哔哩",
            "meta": {
                "detail_1": {
                    "appid": "1109937557",
                    "title": "哔哩哔哩",
                    "desc": "挑战在大学食堂连吃一周减脂餐，第3天破防了",
                    "qqdocurl": "https://b23.tv/abcDEF1",
                }
            },
        },
        ensure_ascii=False,
    )
    raw_event = {
        "post_type": "message",
        "message_type": "private",
        "user_id": "2849281720",
        "message_id": "msg-bili-card-1",
        "time": 1761350400,
        "message": [
            {"type": "json", "data": {"data": bili_card_json}},
            {"type": "text", "data": {"text": "快看这个笑死我了"}},
        ],
    }

    fragment = normalize_onebot_qq_ingress(raw_event)
    assert fragment is not None
    assert fragment.text is not None
    assert "https://b23.tv/abcDEF1" in fragment.text
    assert "快看这个笑死我了" in fragment.text

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://b23.tv/abcDEF1":
            return httpx.Response(
                302,
                headers={"Location": "https://www.bilibili.com/video/BV1xx411c7mD?share_source=qq"},
            )
        if url == "https://api.bilibili.com/x/web-interface/view?bvid=BV1xx411c7mD":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "bvid": "BV1xx411c7mD",
                        "aid": 999,
                        "cid": 888,
                        "title": "挑战在大学食堂连吃一周减脂餐，第3天破防了",
                        "desc": "本来想认真减脂，结果阿姨手抖加了一碗红烧肉",
                        "tname": "社科·法律·心理",
                        "duration": 180,
                        "pubdate": 1761350400,
                        "owner": {"name": "阿柴今天吃什么"},
                        "stat": {"view": 528000, "like": 46200, "danmaku": 3100},
                    },
                },
            )
        if url == "https://api.bilibili.com/x/player/wbi/v2?bvid=BV1xx411c7mD&cid=888":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "subtitle": {
                            "subtitles": [
                                {
                                    "lan": "ai-zh",
                                    "lan_doc": "中文（自动生成）",
                                    "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/test.json",
                                }
                            ]
                        }
                    },
                },
            )
        if url == "https://aisubtitle.hdslb.com/bfs/ai_subtitle/test.json":
            return httpx.Response(
                200,
                json={
                    "body": [
                        {"from": 0.0, "content": "第一天我们在二楼窗口点了水煮鸡胸肉和西兰花，味道淡得像在嚼纸板"},
                        {"from": 42.5, "content": "到了第三天中午实在扛不住了，阿姨问我要不要淋点红烧肉汁，我直接鬼使神差说来一整份红烧肉"},
                        {"from": 95.0, "content": "最后称体重不仅没瘦反而重了一斤半，减脂计划彻底宣告破产"},
                    ]
                },
            )
        if url == "https://comment.bilibili.com/888.xml":
            return httpx.Response(
                200,
                text='<i><d p="43.0,1,25,16777215,0,0,0,0">阿姨：看你怪可怜的</d></i>',
            )
        if url == "https://api.bilibili.com/x/v2/reply?type=1&oid=999&sort=2&ps=5":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "replies": [
                            {
                                "member": {"uname": "路人甲"},
                                "content": {"message": "42秒向红烧肉屈服那段演我本人"},
                                "like": 1314,
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        enriched = await enrich_qq_fragment_with_bilibili_video(
            fragment,
            http_client=client,
            bili_sessdata="test_sess",
        )

    assert enriched.text is not None
    assert "【对方分享的B站视频实看：" in enriched.text
    assert "字幕原文实读：[0s]第一天我们在二楼窗口点了水煮鸡胸肉和西兰花" in enriched.text
    assert "[42s]到了第三天中午实在扛不住了" in enriched.text
    assert "时间轴弹幕：[43s]阿姨：看你怪可怜的" in enriched.text
    assert "高赞神评：路人甲：42秒向红烧肉屈服那段演我本人(赞1314)" in enriched.text


def test_bilibili_popular_signal_deduplicates_across_stat_revisions() -> None:
    import sqlite3
    from threading import RLock
    from types import SimpleNamespace
    from companion_daemon.world_v2.external_world_perception.attention import (
        SQLiteShadowAttentionCoordinator,
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE external_signal_revisions (
            signal_revision_ref TEXT PRIMARY KEY,
            signal_id TEXT NOT NULL,
            source_id TEXT NOT NULL,
            observed_at TEXT NOT NULL
        );
        CREATE TABLE external_signal_observation_state (
            signal_id TEXT PRIMARY KEY,
            latest_signal_revision_ref TEXT NOT NULL,
            effective_expires_at TEXT NOT NULL
        );
        """
    )
    runtime = SimpleNamespace(
        world_id="world:test",
        actor_ref="character:shen_zhizhi",
        attention_policy_revision="policy:1",
        deployment_mode_revision="deploy:1",
        model=SimpleNamespace(model_id="deepseek-chat"),
        merge_wait_seconds=10,
        window_ttl_seconds=300,
        lease_seconds=60,
        model_timeout_seconds=30,
        max_candidate_dossiers=6,
        attempt_retention_seconds=3600,
    )
    lock = RLock()
    now = datetime(2026, 10, 25, 13, 0, tzinfo=UTC)
    coord = SQLiteShadowAttentionCoordinator(
        connection=conn,
        lock=lock,
        database_write_lock=lock,
        runtime=runtime,  # type: ignore[arg-type]
        exposable_source_ids=("cn.social.bilibili.popular.v1",),
        wall_clock=lambda: now,
    )
    conn.execute(
        "INSERT INTO external_signal_revisions VALUES ('rev:bili:1', 'sig:bili:BV1w2Hw6KE1j', 'cn.social.bilibili.popular.v1', '2026-10-25T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO external_signal_revisions VALUES ('rev:bili:2', 'sig:bili:BV1w2Hw6KE1j', 'cn.social.bilibili.popular.v1', '2026-10-25T13:09:00Z')"
    )
    conn.execute(
        "INSERT INTO external_signal_observation_state VALUES ('sig:bili:BV1w2Hw6KE1j', 'rev:bili:2', '2026-10-25T19:09:00Z')"
    )
    assert [r["signal_revision_ref"] for r in coord._eligible_signal_rows(observed_at=now)] == ["rev:bili:2"]

    conn.execute(
        "INSERT INTO external_perception_attention_exposures VALUES ('rev:bili:1', 'policy:1', 'deploy:1', 'attempt:1', 'selected', '2026-10-25T09:01:00Z')"
    )
    assert coord._eligible_signal_rows(observed_at=now) == ()


def test_external_attention_rejects_copied_prior_perception_summary() -> None:
    from types import SimpleNamespace
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
        StructuredRoleResultError,
    )

    manifest = SimpleNamespace(
        payload={
            "deployment_mode": "live",
            "candidates": [
                {
                    "candidate_ref": "cand:new:1",
                    "candidate_token": "cand:new:1",
                    "exact_signal_revisions": ["rev:new:1"],
                    "accessible_channels": [
                        {
                            "channel_ref": "chan:bili",
                            "accessible_source_ids": ["cn.social.bilibili.popular.v1"],
                            "evidence_refs": ["cap:bili"],
                        }
                    ],
                    "model_visible_material": [
                        {
                            "signal_revision_ref": "rev:new:1",
                            "source_id": "cn.social.bilibili.popular.v1",
                        }
                    ],
                }
            ],
            "durable_snapshots": [
                {
                    "signal_revision_ref": "rev:new:1",
                    "may_quote": True,
                    "headline": "【日常】另一个视频",
                    "licensed_summary": "另一个视频的摘要",
                }
            ],
        }
    )
    request = SimpleNamespace(
        capability_manifest=manifest,
        snapshot=SimpleNamespace(
            source_refs=("cap:bili",),
            materials_json=json.dumps(
                {
                    "perception": [
                        {
                            "subjective_summary": "帝国时代4这种长局解说正好陪我站着耗时间，金朝那套铁浮屠加弓床弩的偏门打法听着就有意思。",
                            "epistemic_notes": "旧备注",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
        ),
    )
    payload = {
        "selections": [
            {
                "candidate_ref": "cand:new:1",
                "exact_signal_revision_refs": ["rev:new:1"],
                "selected_channel_ref": "chan:bili",
                "subjective_summary": "帝国时代4这种长局解说正好陪我站着耗时间，金朝那套铁浮屠加弓床弩的偏门打法听着就有意思。",
                "epistemic_notes": "这条只有标题和简介，没看到实看画面。",
                "attended_context_refs": [],
                "privacy_class": "public",
            }
        ]
    }
    with pytest.raises(StructuredRoleResultError) as exc_info:
        StructuredCharacterRoleFaculty._validate_external_attention_payload(
            payload,
            decision_source_refs=frozenset({"cap:bili"}),
            request=request,  # type: ignore[arg-type]
            response_hash="0" * 64,
        )
    assert "copied an earlier perception" in (exc_info.value.detail or "")


def test_storyboard_contact_sheet_sharpness_and_residue_recency() -> None:
    import base64
    import io
    from PIL import Image, ImageDraw
    from companion_daemon.world_v2.character_interior.contracts import _walking_in_residue
    from companion_daemon.world_v2.external_world_perception.bilibili import (
        _CroppedStoryboardFrame,
        _build_storyboard_cell_manifest,
        _compose_storyboard_contact_sheet,
        _tile_sharpness,
    )
    from companion_daemon.world_v2.model_context_reading import present_context_evidence

    # 1. Black frame vs sharp checkerboard frame sharpness
    black_im = Image.new("RGB", (160, 90), (2, 2, 2))
    b_buf = io.BytesIO()
    black_im.save(b_buf, format="JPEG")

    sharp_im = Image.new("RGB", (160, 90), (20, 20, 20))
    draw = ImageDraw.Draw(sharp_im)
    for x in range(0, 160, 16):
        draw.rectangle((x, 10, x + 8, 80), fill=(240, 240, 240))
    s_buf = io.BytesIO()
    sharp_im.save(s_buf, format="JPEG")
    assert _tile_sharpness(s_buf.getvalue()) > _tile_sharpness(b_buf.getvalue()) * 10

    # 2. Contact sheet composition & cell-aligned manifest
    raw_b64 = "data:image/jpeg;base64," + base64.b64encode(s_buf.getvalue()).decode("ascii")
    frames = tuple(
        _CroppedStoryboardFrame(want_sec=float(i * 15), got_sec=float(i * 15), data_url=raw_b64, kb=4.0)
        for i in range(1, 5)
    )
    sheet_url = _compose_storyboard_contact_sheet(frames, cols=2, tile_w=160, tile_h=90)
    assert sheet_url is not None and sheet_url.startswith("data:image/jpeg;base64,")
    manifest = _build_storyboard_cell_manifest(
        frames,
        "[12s]老板你看这个蓝瓶子 [46s]合法合规童叟无欺",
        ("[14s]哈哈哈神tm合法合规", "[45s]王老菊良心当铺"),
    )
    assert "#1[00:15]" in manifest
    assert "字幕:老板你看这个蓝瓶子" in manifest
    assert "弹幕:哈哈哈神tm合法合规" in manifest

    # 3. _walking_in_residue picks newest appraisal and ignores >6h stale overnight residue
    now = datetime(2026, 10, 29, 12, 5, tzinfo=UTC)
    appraisals = [
        {
            "source_ref": "appraisal:compiled:028d606e",
            "accepted_at": "2026-10-28T17:34:08Z",
            "stimulus_excerpts": ["求求吱吱啦"],
            "hypotheses": [{"meaning": "快一点半了，说好要睡的人还赖着"}],
        },
        {
            "source_ref": "appraisal:compiled:ff0b9999",
            "accepted_at": "2026-10-29T12:02:00Z",
            "stimulus_excerpts": ["什么呀"],
            "hypotheses": [{"meaning": "他在问刚聊到的那个当铺老板视频"}],
        },
    ]
    residue = _walking_in_residue(appraisals, now)
    assert residue is not None
    assert "当铺老板视频" in residue
    assert "快一点半了" not in residue

    # 4. present_context_evidence strips period-separated 还挂着 / 心里还搁着 / 今天已经过的
    packet = {
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "materials": {
                "appraisals": {"columns": ["ref"], "stable_rows": []},
                "lived_moment": "刚经历：站在吧台后。还挂着（3分钟前）：什么呀 → 他在问当铺视频。心里还搁着：等他回复。今天已经过的：整理桌椅。",
            },
        }
    }
    presented = present_context_evidence(packet)
    lived_nav = presented["inner_life_snapshot"]["materials"]["lived_moment"]
    assert lived_nav["current_moment"] == "刚经历：站在吧台后"


def test_perception_results_slice_retains_bilibili_external_perceptions_alongside_user_media() -> None:
    from companion_daemon.world_v2.context_capsule import (
        RESOLUTION_POLICY_DIGEST,
        ContextCapsuleBudgetPolicy,
        ResolvedItemMetadata,
        ResolvedSlice,
        ResolvedSourceBinding,
        ResolverProof,
        _compile_slice,
        authority_refs_digest,
        canonical_value_hash,
        resolved_result_set_hash,
        source_bindings_hash,
    )
    from companion_daemon.world_v2.external_perception_events import (
        ExternalPerceptionChannelProof,
        ExternalPerceptionLifeInfluenceView,
    )
    from companion_daemon.world_v2.perception_result_context import (
        PerceptionResultContextItem,
        PerceptionResultContextSource,
    )

    now = datetime(2026, 10, 31, 14, 0, tzinfo=UTC)
    media_items = [
        PerceptionResultContextItem(
            result_id=f"perception-result:{idx}",
            request_id=f"perception-request:{idx}",
            analysis_kind="vision",
            content_privacy_class="private",
            accepted_at=now - timedelta(hours=idx),
            result_ref=f"provider:vision:{idx}",
            result_hash="sha256:" + f"{idx + 5}" * 64,
            text="他发来一张猫咪表情包，画面里是一只歪头看镜头的橘猫，配文是问号。" * 4,
            truncated=False,
            source=PerceptionResultContextSource(
                result_event_ref=f"event:perception-result:{idx}",
                result_world_revision=110 + idx,
                result_payload_hash=f"{idx + 3}" * 64,
                receipt_event_ref=f"event:perception-receipt:{idx}",
                receipt_world_revision=100 + idx,
                receipt_payload_hash=f"{idx}" * 64,
            ),
        )
        for idx in (1, 2)
    ]
    ext_items = [
        ExternalPerceptionLifeInfluenceView(
            influence_id=f"life-influence:external-perception:bili:{idx}",
            source_event_ref=f"event:external-perception:bili:{idx}",
            source_event_payload_hash=f"{idx}" * 64,
            source_world_revision=200 + idx,
            perception_id=f"external-perception:bili:{idx}",
            signal_revision_ref=f"signal-revision:bili:{idx}",
            source_id="cn.social.bilibili.popular.v1",
            headline=f"【科学科普】【漫士】这可能是人类提出最深刻的数学/计算机问题 #{idx}（UP主：漫士沉思录）",
            licensed_summary=(
                "分区：科学科普；时长：18分20秒；播放：86.4万；弹幕：4320；"
                "视频画面与声音实看：开头用扫雷游戏演示验证一个解容易而找出解困难，"
                "中段用天平称重对比多项式时间与指数爆炸，高赞神评都在讨论软件工程算法课被支配的恐惧。"
            )
            * 2,
            canonical_url=f"https://www.bilibili.com/video/BV1Ntxr6xE7{idx}",
            may_quote=True,
            source_uncertainty="从B站热门信息流刷到并点开实看，非亲历现场。",
            correction_lineage_refs=(),
            channel=ExternalPerceptionChannelProof(
                channel_ref="channel:public_information_read:bili",
                channel_kind="public_information_feed",
                proof_refs=("event:cap:bili",),
                proof_hash="7" * 64,
                access_summary="public Bilibili popular feed",
            ),
            subjective_summary=(
                "P vs NP，扫雷和天平那套视觉隐喻听着挺对我胃口，"
                "软件工程的课上也碰过复杂度，看着会顺手想到他平时写代码。"
            )
            * 2,
            attended_context_refs=("character-core:1",),
        )
        for idx in (1, 2)
    ]
    all_items = (*media_items, *ext_items)
    metadata = []
    for i, item in enumerate(all_items):
        ref = (
            item.source.result_event_ref
            if isinstance(item, PerceptionResultContextItem)
            else item.source_event_ref
        )
        item_id = (
            item.result_id
            if isinstance(item, PerceptionResultContextItem)
            else item.influence_id
        )
        score = 9_950 - i * 10 if isinstance(item, PerceptionResultContextItem) else 9_900 - i
        bindings = (
            ResolvedSourceBinding(
                source_kind="committed_event",
                authority_type=(
                    "PerceptionResultRecorded"
                    if isinstance(item, PerceptionResultContextItem)
                    else "ExternalPerceptionRecorded"
                ),
                ref=ref,
                source_world_revision=200 + i,
                immutable_hash=f"{i + 1}" * 64,
            ),
        )
        metadata.append(
            ResolvedItemMetadata(
                item_ref=item_id,
                rank_score_bp=score,
                privacy_class="private",
                source_bindings=bindings,
                source_hash=source_bindings_hash(bindings),
                value_hash=canonical_value_hash(item),
            )
        )
    refs = tuple(sorted({b.ref for m in metadata for b in m.source_bindings}))
    bound = ResolvedSlice(
        world_id="world:test",
        snapshot_id="projection:" + "a" * 64,
        snapshot_hash="b" * 64,
        pinned_world_revision=205,
        value=all_items,
        resolver_proof=ResolverProof(
            resolver_id="context-capsule-resolver",
            resolver_version="context-capsule-resolver.1",
            policy_digest=RESOLUTION_POLICY_DIGEST,
            world_id="world:test",
            snapshot_id="projection:" + "a" * 64,
            snapshot_hash="b" * 64,
            pinned_world_revision=205,
            slice_name="perception_results",
            query_ref="event:trigger:test",
            window_ref="cursor:205:1:205:scope:1234",
            policy_version="context-capsule-resolution-policy.1",
            completeness="complete",
            privacy_floor="private",
            explicit_authority_refs=refs,
            authority_refs_digest=authority_refs_digest(refs),
            result_set_hash=resolved_result_set_hash("perception_results", tuple(metadata)),
        ),
        item_metadata=tuple(metadata),
    )
    policy = ContextCapsuleBudgetPolicy()
    compiled, log = _compile_slice(
        slice_name="perception_results",
        bound=bound,
        limit=policy.perception_results,
    )
    retained_refs = [item.item_ref for item in compiled.items]
    assert not log
    assert "perception-result:1" in retained_refs
    assert "life-influence:external-perception:bili:1" in retained_refs
    assert "life-influence:external-perception:bili:2" in retained_refs
    assert retained_refs[:2] == [
        "perception-result:1",
        "life-influence:external-perception:bili:1",
    ]


@pytest.mark.asyncio
async def test_bilibili_two_pass_funnel_skips_news_slots_and_enforces_persistent_daily_cap(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    from PIL import Image

    def _jpeg_bytes(color: tuple[int, int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (480, 270), color=color).save(buf, format="JPEG")
        return buf.getvalue()

    sheet_jpeg = _jpeg_bytes((120, 180, 220))
    # Video 1 & 2: Science/News talk with >120 char clear subtitles -> must NOT consume vision slots!
    # Video 3 & 4: Abstract/Comedy clips with zero subtitles -> MUST receive both vision slots + danmaku/comments!
    popular_payload = {
        "code": 0,
        "data": {
            "list": [
                {
                    "bvid": "BV1FunnelNews1",
                    "aid": 1001,
                    "cid": 2001,
                    "duration": 200,
                    "tname": "社科·法律·心理",
                    "title": "深度解析本周热点法案变化",
                    "pubdate": 1761350400,
                    "owner": {"name": "法律科普君"},
                    "stat": {"view": 900000, "like": 50000, "danmaku": 1200},
                },
                {
                    "bvid": "BV1FunnelNews2",
                    "aid": 1002,
                    "cid": 2002,
                    "duration": 180,
                    "tname": "科学科普",
                    "title": "十分钟听懂量子纠缠实验",
                    "pubdate": 1761350401,
                    "owner": {"name": "物理课代表"},
                    "stat": {"view": 800000, "like": 40000, "danmaku": 900},
                },
                {
                    "bvid": "BV1FunnelMeme3",
                    "aid": 1003,
                    "cid": 2003,
                    "duration": 45,
                    "tname": "搞笑",
                    "title": "精神状态极其超前的猫",
                    "pubdate": 1761350402,
                    "owner": {"name": "整活日常"},
                    "stat": {"view": 300000, "like": 35000, "danmaku": 4500},
                },
                {
                    "bvid": "BV1FunnelMeme4",
                    "aid": 1004,
                    "cid": 2004,
                    "duration": 60,
                    "tname": "动物圈",
                    "title": "谁教你这么走路的",
                    "pubdate": 1761350403,
                    "owner": {"name": "小狗日记"},
                    "stat": {"view": 250000, "like": 30000, "danmaku": 3800},
                },
            ]
        },
    }

    long_sub_body = {
        "body": [
            {"from": 1.0, "content": "大家好今天我们按时间线逐条拆解本周新规背后的法律逻辑与条款细节问题"},
            {"from": 6.0, "content": "第一部分重点梳理消费者权益保护和平台审核责任认定边界方面的规定"},
            {"from": 12.0, "content": "第二部分我们结合去年同类典型案件总结法院公开裁判中的核心审查要点"},
            {"from": 18.0, "content": "第三部分给出普通人在遇到类似合同纠纷时保留证据的具体法律建议流程"},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "popular?" in url:
            return httpx.Response(200, json=popular_payload)
        if "player/wbi/v2" in url:
            cid_val = "2001" if "cid=2001" in url else ("2002" if "cid=2002" in url else "2003")
            if cid_val in {"2001", "2002"}:
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"subtitle": {"subtitles": [{"subtitle_url": f"//sub.example/{cid_val}.json"}]}}},
                )
            return httpx.Response(200, json={"code": 0, "data": {"subtitle": {"subtitles": []}}})
        if "sub.example/" in url:
            return httpx.Response(200, json=long_sub_body)
        if "comment.bilibili.com" in url:
            return httpx.Response(200, content=b'<i ><d p="12.0,1,25,16777215,1,0,0,1">\xe7\xb2\xbe\xe7\xa5\x9e\xe7\x8a\xb6\xe6\x80\x81\xe8\x89\xaf\xe5\xa5\xbd</d></i>')
        if "x/v2/reply" in url:
            return httpx.Response(
                200,
                json={"code": 0, "data": {"replies": [{"like": 888, "content": {"message": "最后一秒给我看笑了"}}]}},
            )
        if "videoshot" in url:
            return httpx.Response(
                200,
                json={"code": 0, "data": {"img_x_len": 1, "img_y_len": 1, "img_x_size": 480, "img_y_size": 270, "image": ["https://img.example/sheet.jpg"], "index": [5]}},
            )
        if "img.example/sheet.jpg" in url:
            return httpx.Response(200, content=sheet_jpeg, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    vision_calls: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    async def fake_vl(self, **kwargs):  # type: ignore[no-untyped-def]
        vision_calls.append((kwargs["title"], kwargs["danmaku_highlights"], kwargs["top_comments"]))
        return "一只戴墨镜的猫端坐在钢琴前突然抬头瞪镜头"

    monkeypatch.setattr(BilibiliPopularAdapter, "_analyze_video_with_vision", fake_vl)

    cache_db = tmp_path / "bili_vision.sqlite"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter1 = BilibiliPopularAdapter(
            http_client=client,
            vision_api_key="test-key",
            max_deep_inspect_per_fetch=2,
            daily_vision_limit=2,
            cache_db_path=cache_db,
        )
        now = datetime(2026, 11, 15, 9, 0, tzinfo=UTC)
        page1 = await adapter1.fetch(after=None, observed_at=now, deadline_at=now + timedelta(seconds=14), limit=10)
        assert len(page1.items) == 4
        # Vision slots went exclusively to Meme3 & Meme4 (news skipped completely!).
        inspected_titles = {t for t, _, _ in vision_calls}
        assert inspected_titles == {"精神状态极其超前的猫", "谁教你这么走路的"}
        # Danmaku & top comments reached the vision analyzer!
        assert all(any("[12s]精神状态良好" in item for item in dm) for _, dm, _ in vision_calls)
        assert all(any("最后一秒给我看笑了" in item for item in tc) for _, _, tc in vision_calls)

        # Simulate process restart with brand-new adapter + new uncached meme #5 ->
        # persistent daily_limit=2 prevents spending >2 daily calls!
        popular_payload["data"]["list"].append(
            {
                "bvid": "BV1FunnelMeme5",
                "aid": 1005,
                "cid": 2005,
                "duration": 30,
                "tname": "搞笑",
                "title": "新刷到的第5个抽象视频",
                "pubdate": 1761350405,
                "owner": {"name": "新UP"},
                "stat": {"view": 100000, "like": 10000, "danmaku": 1200},
            }
        )
        from companion_daemon.world_v2.external_world_perception import bilibili as bili_mod
        for key in ("BV1FunnelNews1", "BV1FunnelNews2", "BV1FunnelMeme3", "BV1FunnelMeme4", "BV1FunnelMeme5"):
            bili_mod._VIDEO_ENRICHMENT_CACHE.pop(key, None)
            bili_mod._VIDEO_ENRICHMENT_DONE_CACHE.pop(key, None)

        adapter2 = BilibiliPopularAdapter(
            http_client=client,
            vision_api_key="test-key",
            max_deep_inspect_per_fetch=2,
            daily_vision_limit=2,
            cache_db_path=cache_db,
        )
        page2 = await adapter2.fetch(after=None, observed_at=now + timedelta(minutes=15), deadline_at=now + timedelta(minutes=15, seconds=14), limit=10)
        assert len(page2.items) == 5
        # Daily limit already hit 2 in adapter1 -> adapter2 invoked 0 additional vision calls!
        assert len(vision_calls) == 2
        # Persisted SQLite cache still retained Meme3's visual summary after restart!
        meme3_item = next(it for it in page2.items if it.upstream_item_id == "bvid:BV1FunnelMeme3")
        assert "戴墨镜的猫端坐在钢琴前" in meme3_item.licensed_summary

        # Verify shared Qwen Omni path also forwards danmaku highlights & top comments for meme decoding!
        captured_prompts: list[str] = []

        class _FakeStreamResp:
            status_code = 200
            headers = {"content-type": "application/json"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aread(self) -> bytes:
                import json as _json

                return _json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "画面里原本正经科普的旁白突然切到小猫抢走键盘胡乱按，与热评呼应。"
                                }
                            }
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8")

        class _FakeOmniClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str, **kwargs):
                msg_content = kwargs["json"]["messages"][0]["content"]
                text_block = next(part["text"] for part in msg_content if part["type"] == "text")
                captured_prompts.append(text_block)
                return _FakeStreamResp()

        import companion_daemon.world_v2.video_understanding as vu_mod

        monkeypatch.setattr(vu_mod.httpx, "AsyncClient", lambda **kwargs: _FakeOmniClient())
        omni_out = await adapter1._analyze_video_with_omni(
            title="一本正经的猫",
            owner_name="抽象UP",
            desc="纯乐子",
            video_data_url="data:video/mp4;base64,AAAA",
            subtitle_excerpt="[1s] 请看这个教学",
            danmaku_highlights=("[4s] 精神状态良好",),
            top_comments=("笑死在键盘上",),
        )
        assert "小猫抢走键盘" in omni_out
        assert "[4s] 精神状态良好" in captured_prompts[0]
        assert "笑死在键盘上" in captured_prompts[0]
        assert "核心梗点" in captured_prompts[0]







