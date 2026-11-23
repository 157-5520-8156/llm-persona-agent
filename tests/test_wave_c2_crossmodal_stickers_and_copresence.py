from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image
import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_author import (
    _InboundCharacterAuthor,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
    extract_shared_copresence_anchor,
    resolve_inbound_friend_recall_context,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
    expand_atomic_slim_payload,
    extract_collect_sticker_requests_from_raw_tool_args,
    parse_collect_sticker_requests,
)
from companion_daemon.world_v2.character_interior.qq_attachment_perception import (
    collectable_inbound_image_refs,
)
from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
    build_pass1_user_content,
    build_pass2_user_content,
)
from companion_daemon.world_v2.deliberation import ModelInput, ModelRoute, TriggerMessage
from companion_daemon.world_v2.proposal_envelope import ProposalEvidenceRef
from companion_daemon.world_v2.expression_draft import (
    ExpressionDraftCapabilities,
    ExpressionOption,
)
from companion_daemon.world_v2.platform_action_executor import PlatformDispatchRequest
from companion_daemon.world_v2.plugins.voice_doubao import (
    VOICE_DOUBAO_SPEC,
    normalize_spoken_pauses_for_doubao,
    prepare_doubao_spoken_payload,
)
from companion_daemon.world_v2.qq_attachment_archive import QQAttachmentArchive
from companion_daemon.world_v2.qq_c2c_transport import QQC2CPlatformTransport
from companion_daemon.world_v2.qq_ingress_policy import (
    MemoryQQIngressStore,
    QQIngressFragment,
    QQIngressPolicyCatalog,
)
from companion_daemon.world_v2.qq_voice import extract_voice_tag_and_clean_text
from companion_daemon.world_v2.schemas import EvidenceRef
from companion_daemon.world_v2.visible_independent_review_configuration import (
    GroundedVisibleReviewer,
)
from companion_daemon.world_v2.sticker_vault import (
    StickerVaultEntry,
    collect_sticker_from_attachment,
    ensure_sticker_vault_ready,
    format_sticker_palette_entry,
    harvest_inbound_meme_from_data_url,
    record_sticker_usage,
    resolve_sticker_vault_image_path,
    select_bounded_sticker_palette,
)


def _make_png_bytes(color: tuple[int, int, int] = (230, 120, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_gif_bytes() -> bytes:
    buf = io.BytesIO()
    frames = [
        Image.new("RGB", (32, 32), (240, 200, 100)),
        Image.new("RGB", (32, 32), (100, 200, 240)),
    ]
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=120, loop=0)
    return buf.getvalue()


def _slim_envelope(inner: dict[str, object]) -> dict[str, object]:
    return {
        "result_kind": "decision",
        "payload_json": json.dumps(inner, ensure_ascii=False, separators=(",", ":")),
    }


def _base_slim_inner(messages: list[object], **extra: object) -> dict[str, object]:
    return {
        "my_state": "心里觉得有点好笑",
        "my_stance": "顺着接一句",
        "messages": messages,
        "world_claims": [],
        **extra,
    }


# ---------------------------------------------------------------------------
# B05: Cross-Modal Wire Ergonomics, Voice Pause Normalization & Transport
# ---------------------------------------------------------------------------


def test_b05_slim_wire_canonicalizes_structured_crossmodal_wrappers() -> None:
    expanded = expand_atomic_slim_payload(
        _slim_envelope(
            _base_slim_inner(
                [
                    {"modality": "reaction", "reaction_id": "haha"},
                    {"reply_to_message_id": "445506", "text": "你认真的？"},
                    {"reply_to": 445507, "voice": "（轻笑）等一下"},
                    {"voice": "[CQ:reply,id=445508] （小声）别闹"},
                    {"modality": "voice", "text": "（拖长音）行吧"},
                    {"modality": "sticker", "sticker_id": "meme:cat_smug"},
                    {"modality": "poke"},
                    {"modality": "recall", "recall_message_id": 998877},
                    json.dumps({"recall_message_id": "qq-message:998878"}),
                ]
            )
        ),
        recall_allowed=False,
        allow_nontext=True,
    )
    beats = expanded["expression_draft"]["beats"]
    assert beats[0] == {"modality": "reaction", "reaction_id": "haha"}
    assert beats[1] == {"modality": "text", "text": "[CQ:reply,id=445506] 你认真的？"}
    assert beats[2] == {"modality": "text", "text": "[CQ:reply,id=445507] [CQ:voice]（轻笑）等一下"}
    assert beats[3] == {"modality": "text", "text": "[CQ:reply,id=445508] [CQ:voice]（小声）别闹"}
    assert beats[4] == {"modality": "text", "text": "[CQ:voice]（拖长音）行吧"}
    assert beats[5] == {"modality": "sticker", "sticker_id": "meme:cat_smug"}
    assert beats[6] == {"modality": "text", "text": "[CQ:poke]"}
    assert beats[7] == {"modality": "text", "text": "[CQ:recall,id=998877]"}
    assert beats[8] == {"modality": "text", "text": "[CQ:recall,id=998878]"}

    # Verify quoted voice tag parses cleanly through qq_voice without dropping [CQ:reply]
    is_voice, clean_spoken = extract_voice_tag_and_clean_text(beats[2]["text"])
    assert is_voice is True
    assert clean_spoken == "（轻笑）等一下"


def test_b05_slim_wire_preserves_capability_and_id_boundaries() -> None:
    # allow_nontext=False still rejects structured sticker modality wrapper
    with pytest.raises(ValueError):
        expand_atomic_slim_payload(
            _slim_envelope(
                _base_slim_inner([{"modality": "sticker", "sticker_id": "meme:cat_smug"}])
            ),
            recall_allowed=False,
            allow_nontext=False,
        )

    # Invalid reply_to_message_id rejected cleanly (never guessed)
    with pytest.raises(ValueError, match="reply_to_message_id"):
        expand_atomic_slim_payload(
            _slim_envelope(
                _base_slim_inner([{"reply_to_message_id": "bad id with space", "text": "哈"}])
            ),
            recall_allowed=False,
            allow_nontext=True,
        )


def test_b05_doubao_natural_spoken_pause_normalization_and_plugin_export() -> None:
    assert "natural_spoken_pause_normalization" in VOICE_DOUBAO_SPEC.capabilities

    raw = "[CQ:voice]（轻笑）等一下...你刚刚说的那个——`Bug` 真的假的。。"
    payload = prepare_doubao_spoken_payload(raw, is_cloned_speaker=True)
    assert payload["acting_cue"] == "轻笑"
    assert payload["effective_text"] == "等一下……你刚刚说的那个……Bug 真的假的……"
    assert payload["has_inline_cot"] is False
    assert "轻笑" in str(payload["context_instruction"])

    # Inline <cot> attributes preserved verbatim while inner prose pauses are normalized
    cot_raw = "<cot text=压低声音偷笑>喂...你听见没——</cot>快看手机..."
    cot_norm = normalize_spoken_pauses_for_doubao(cot_raw)
    assert cot_norm == "<cot text=压低声音偷笑>喂……你听见没……</cot>快看手机……"
    cot_payload = prepare_doubao_spoken_payload(cot_raw, is_cloned_speaker=True)
    assert cot_payload["has_inline_cot"] is True
    assert cot_payload["use_tag_parser"] is True
    assert cot_payload["context_instruction"] == ""


@pytest.mark.asyncio
async def test_b05_transport_accepts_prefixed_recall_and_records_sticker_usage(
    tmp_path: Path,
) -> None:
    now_dt = datetime(2026, 11, 21, 14, 0, 0, tzinfo=UTC)
    deleted: list[str] = []
    sent_stickers: list[str] = []

    class _FakeDelivery:
        async def send_text(self, recipient_id: str, text: str) -> dict[str, object]:
            return {"retcode": 0, "status": "ok", "data": {"message_id": 998877}}

        async def delete_message(self, recipient_id: str, *, message_id: str) -> dict[str, object]:
            deleted.append(message_id)
            return {"retcode": 0, "status": "ok", "data": {}}

        async def send_sticker(self, recipient_id: str, *, sticker_id: str) -> dict[str, object]:
            sent_stickers.append(sticker_id)
            return {"retcode": 0, "status": "ok", "data": {"message_id": 998899}}

        async def send_reaction(self, recipient_id: str, *, message_id: str, reaction_id: str) -> dict[str, object]:
            return {"retcode": 0, "status": "ok", "data": {}}

        async def send_typing(self, recipient_id: str, *, state: str) -> dict[str, object]:
            return {"retcode": 0, "status": "ok", "data": {}}

        async def send_image_message(self, recipient_id: str, *, image_path: Path) -> dict[str, object]:
            return {"retcode": 0, "status": "ok", "data": {"message_id": 998900}}

    vault_dir = tmp_path / "vault"
    ensure_sticker_vault_ready(vault_dir)

    transport = QQC2CPlatformTransport(
        delivery=_FakeDelivery(),
        recipients_by_target={"chat:user": "10001"},
        now=lambda: now_dt,
        sticker_vault_dir=vault_dir,
    )

    # 1. Send own message so transport records 998877 within 2-minute recall window
    send_req = PlatformDispatchRequest(
        action_id="act-send-1",
        idempotency_key="k-send-1",
        target="chat:user",
        kind="reply",
        payload_ref="payload:send-1",
        payload_hash="sha256:" + "1" * 64,
        content_type="text/plain",
        body="打错字了",
    )
    receipt = await transport.send(send_req)
    assert receipt.status == "provider_accepted"

    # 2. Recall using qq-message: prefix succeeds cleanly
    recall_req = PlatformDispatchRequest(
        action_id="act-recall-1",
        idempotency_key="k-recall-1",
        target="chat:user",
        kind="reply",
        payload_ref="payload:recall-1",
        payload_hash="sha256:" + "2" * 64,
        content_type="text/plain",
        body="[CQ:recall,id=qq-message:998877]",
    )
    recall_receipt = await transport.send(recall_req)
    assert recall_receipt.status == "provider_accepted"
    assert deleted == ["998877"]

    # 3. Sticker dispatch records usage in sticker_vault
    sticker_req = PlatformDispatchRequest(
        action_id="act-sticker-1",
        idempotency_key="k-sticker-1",
        target="chat:user",
        kind="sticker",
        payload_ref="payload:sticker-1",
        payload_hash="sha256:" + "3" * 64,
        content_type="application/vnd.world-v2.sticker+json",
        body=json.dumps({"sticker_id": "meme:cat_smug", "version": "expression-sticker.1"}),
    )
    sticker_receipt = await transport.send(sticker_req)
    assert sticker_receipt.status == "provider_accepted"
    assert sent_stickers == ["meme:cat_smug"]
    entries = {e.option_id: e for e in ensure_sticker_vault_ready(vault_dir)}
    assert entries["meme:cat_smug"].use_count == 1
    assert entries["meme:cat_smug"].last_used_at != ""


def test_b05_ingress_policy_avoids_synthetic_reaction_target_and_marks_friend_recall() -> None:
    t0 = datetime(2026, 11, 21, 14, 0, 0, tzinfo=UTC)
    store = MemoryQQIngressStore(catalog=QQIngressPolicyCatalog())
    # Mixed batch: real message + friend_recall notice
    store.submit(
        QQIngressFragment(
            source_event_id="445510",
            recipient_id="10001",
            observed_at=t0,
            content_shape="text",
            text="刚才发错了",
        ),
        received_at=t0,
    )
    store.submit(
        QQIngressFragment(
            source_event_id="qq-friend-recall:445509",
            recipient_id="10001",
            observed_at=t0 + timedelta(seconds=1),
            content_shape="text",
            text="[对方撤回了刚才发的一条消息]",
            reply_ref="qq-message:445509",
        ),
        received_at=t0 + timedelta(seconds=1),
    )
    batch = store.claim_due(now=t0 + timedelta(seconds=30))
    assert batch is not None
    assert batch.metadata["reaction_target_message_id"] == "445510"
    assert "reaction_target_is_synthetic" not in batch.metadata
    assert batch.metadata["friend_recall_message_ids"] == ["445509"]

    # Pure unread friend_recall batch
    store2 = MemoryQQIngressStore(catalog=QQIngressPolicyCatalog())
    store2.submit(
        QQIngressFragment(
            source_event_id="qq-friend-recall:445520",
            recipient_id="10001",
            observed_at=t0,
            content_shape="text",
            text="[对方撤回了一条消息（撤回前未读）]",
            reply_ref=None,
        ),
        received_at=t0,
    )
    batch2 = store2.claim_due(now=t0 + timedelta(seconds=30))
    assert batch2 is not None
    assert batch2.metadata["reaction_target_is_synthetic"] is True
    assert batch2.metadata["friend_recall_message_ids"] == ["445520"]
    assert batch2.metadata["friend_recall_unread"] is True


def test_b05_palette_surfaces_zh_labels_single_turn_reply_rich_recall_and_inbound_recall_closure() -> None:
    caps = {
        "modalities": ["text", "reaction", "sticker", "typing"],
        "reaction_options": [
            {"option_id": "heart", "label": "heart"},
            {"option_id": "haha", "label": "haha"},
        ],
        "sticker_options": [
            {"option_id": "meme:cat_smug", "label": "猫猫偷笑[画面:小猫捂嘴弯眼偷笑]"},
            {"option_id": "qq-face:5", "label": "pout"},
            {"option_id": "qq-face:6", "label": "bashful"},
            {"option_id": "qq-face:13", "label": "snicker"},
            {"option_id": "qq-face:14", "label": "smile"},
            {"option_id": "qq-face:21", "label": "cute"},
            {"option_id": "qq-face:32", "label": "question"},
            {"option_id": "qq-face:66", "label": "heart"},
            {"option_id": "qq-face:76", "label": "thumbs_up"},
            {"option_id": "qq-face:179", "label": "doge"},
        ],
    }

    # 1. Normal single-bubble turn: single-turn & recent reply IDs, Chinese labels, qq-face:179(狗头), rich outbound recall
    pkt = {
        "expression_capabilities": caps,
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T14:10:00+08:00"},
            "materials": {
                "lived_moment": "当下环境：在宿舍书桌前休息。",
                "recent_dialogue": [
                    {
                        "speaker": "counterpart",
                        "text": "中午去吃冒菜不",
                        "occurred_at": "2026-11-21T14:08:00+08:00",
                        "reply_message_id": "445501",
                    },
                    {
                        "speaker": "companion",
                        "text": "刚吃完回来啦",
                        "occurred_at": "2026-11-21T14:09:00+08:00",
                    },
                ],
                "recallable_own_messages": [
                    {"message_id": "998877", "text": "打错字了刚才", "sent_ago_seconds": 35}
                ],
            },
        },
        "current_trigger_message": {
            "text": "那晚上一起吃火锅",
            "reaction_target_message_id": "445502",
        },
    }
    bounded = bounded_inbound_context(pkt)
    pal = bounded["current_trigger_message"]["qq_expressive_palette"]
    assert "heart(比心)" in pal
    assert "haha(笑哭)" in pal
    assert "qq-face:66(爱心)" in pal
    assert "qq-face:76(赞)" in pal
    assert "qq-face:179(狗头)" in pal
    assert "[CQ:reply,id=<ID>]" in pal
    assert "445502:那晚上一起吃火锅" in pal
    assert "445501:中午去吃冒菜不" in pal
    assert "998877“打错字了刚才”(35秒前)" in pal

    # 2. Inbound friend_recall (seen before recall): matches exact observed text & suppresses reaction on pure recall notice
    seen_recall_pkt = {
        **pkt,
        "current_trigger_message": {
            "text": "[对方撤回了刚才发的一条消息]",
            "platform_message_id": "qq-friend-recall:445501",
            "reply_refs": ["qq-message:445501"],
        },
    }
    b_seen = bounded_inbound_context(seen_recall_pkt)
    rec_ctx = b_seen["current_trigger_message"]["recalled_counterpart_message"]
    assert rec_ctx["status"] == "seen_before_recall"
    assert rec_ctx["recalled_message_id"] == "445501"
    assert rec_ctx["observed_text"] == "中午去吃冒菜不"
    assert '贴表情{"reaction_id"' not in b_seen["current_trigger_message"]["qq_expressive_palette"]
    assert "445501:中午去吃冒菜不" not in b_seen["current_trigger_message"]["qq_expressive_palette"]

    # 3. Inbound friend_recall (unread before recall): strict non-fabrication boundary
    unread_ctx = resolve_inbound_friend_recall_context(
        current_trigger_message={
            "text": "[对方撤回了一条消息（撤回前未读）]",
            "platform_message_id": "qq-friend-recall:445599",
        },
        dialogue_rows=pkt["inner_life_snapshot"]["materials"]["recent_dialogue"],
    )
    assert unread_ctx is not None
    assert unread_ctx["status"] == "unread_before_recall"
    assert "observed_text" not in unread_ctx
    assert "不要编造" in str(unread_ctx["epistemic_note"])


# ---------------------------------------------------------------------------
# N07: Dynamic User Sticker Collection (`collect_sticker`) & Bounded Palette
# ---------------------------------------------------------------------------


def test_n07_collect_sticker_vault_lifecycle_upgrade_and_bounded_palette(
    tmp_path: Path,
) -> None:
    archive = QQAttachmentArchive(tmp_path / "attachments")
    vault_dir = tmp_path / "sticker_vault"
    png_bytes = _make_png_bytes((220, 90, 90))
    gif_bytes = _make_gif_bytes()
    ref_png = "qq-attachment:image:sha256:" + "a" * 64
    ref_gif = "qq-attachment:image:sha256:" + "b" * 64
    ref_bad = "qq-attachment:image:sha256:" + "c" * 64

    archive.store(ref_png, png_bytes)
    archive.store(ref_gif, gif_bytes)
    archive.store(ref_bad, b"not-an-image-at-all")
    assert archive.read_image_data_url(ref_png) is not None
    assert archive.read_image_data_url(ref_bad) is None

    # Auto-harvest ref_png first, then character deliberately collects & upgrades it with her own note!
    data_url_png = archive.read_image_data_url(ref_png)
    assert data_url_png is not None
    import hashlib
    input_hash = "sha256:" + hashlib.sha256(data_url_png.encode("utf-8")).hexdigest()
    harvested_id = harvest_inbound_meme_from_data_url(
        data_url=data_url_png,
        input_hash=input_hash,
        vl_description="表情包：一只小狗斜眼看人",
        vault_dir=vault_dir,
    )
    assert harvested_id is not None

    upgraded = collect_sticker_from_attachment(
        source_image_ref=ref_png,
        sticker_note="看他嘴硬时甩这张",
        mood_tag="斜眼吐槽",
        vl_description="一只小狗斜眼看人",
        archive=archive,
        vault_dir=vault_dir,
        collected_at="2026-11-21T14:00:00Z",
    )
    assert upgraded is not None
    assert upgraded.option_id == harvested_id
    assert upgraded.source == "collected_by_character"
    assert upgraded.sticker_note == "看他嘴硬时甩这张"
    assert upgraded.mood_tag == "斜眼吐槽"
    assert resolve_sticker_vault_image_path(upgraded.option_id, vault_dir=vault_dir) is not None

    # GIF preserved verbatim with .gif extension
    gif_entry = collect_sticker_from_attachment(
        source_image_ref=ref_gif,
        sticker_note="笑到打滚用",
        mood_tag="大笑",
        archive=archive,
        vault_dir=vault_dir,
        collected_at="2026-11-21T14:05:00Z",
    )
    assert gif_entry is not None
    assert gif_entry.filename.endswith(".gif")
    gif_path = resolve_sticker_vault_image_path(gif_entry.option_id, vault_dir=vault_dir)
    assert gif_path is not None and gif_path.read_bytes().startswith(b"GIF8")

    # Invalid / non-image / empty note rejected cleanly
    assert (
        collect_sticker_from_attachment(
            source_image_ref=ref_bad,
            sticker_note="不能存",
            archive=archive,
            vault_dir=vault_dir,
        )
        is None
    )
    assert (
        collect_sticker_from_attachment(
            source_image_ref=ref_png,
            sticker_note="   ",
            archive=archive,
            vault_dir=vault_dir,
        )
        is None
    )

    # Audit log recorded both collections
    audit_lines = (vault_dir / "collection_audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(audit_lines) == 2
    assert json.loads(audit_lines[0])["upgraded_existing"] is True
    assert json.loads(audit_lines[1])["upgraded_existing"] is False

    # Usage tracking + bounded palette composition (collected + frequent + deterministic exploration)
    assert record_sticker_usage("meme:cat_bonk", vault_dir=vault_dir, used_at="2026-11-21T14:06:00Z")
    assert record_sticker_usage("meme:cat_bonk", vault_dir=vault_dir, used_at="2026-11-21T14:07:00Z")

    pal_a1 = select_bounded_sticker_palette(vault_dir=vault_dir, rotation_seed="turn-A", max_total=6)
    pal_a2 = select_bounded_sticker_palette(vault_dir=vault_dir, rotation_seed="turn-A", max_total=6)
    assert pal_a1 == pal_a2  # 100% deterministic for Pass 1 / Pass 2 cache stability
    assert len(pal_a1) == 6
    ids_a = [e.option_id for e in pal_a1]
    assert gif_entry.option_id in ids_a[:2]
    assert upgraded.option_id in ids_a[:2]
    assert "meme:cat_bonk" in ids_a
    assert format_sticker_palette_entry(upgraded) == f"{upgraded.option_id}(斜眼吐槽·看他嘴硬时甩这张)"

    # Rotation seed shifts exploration slice on a larger pool
    big_pool = [
        *[
            StickerVaultEntry(option_id=f"meme:extra_{i}", label=f"表情{i}", filename=f"e{i}.png")
            for i in range(18)
        ],
        upgraded,
        gif_entry,
    ]
    rot1 = [e.option_id for e in select_bounded_sticker_palette(big_pool, rotation_seed="day-1", max_total=8)]
    rot2 = [e.option_id for e in select_bounded_sticker_palette(big_pool, rotation_seed="day-2", max_total=8)]
    assert rot1 != rot2
    assert gif_entry.option_id in rot1 and gif_entry.option_id in rot2


def test_n07_collect_sticker_contract_validation_and_perception_helper() -> None:
    ref_img = "qq-attachment:image:sha256:" + "d" * 64
    reqs = parse_collect_sticker_requests(
        {
            "collect_sticker": {
                "attachment_ref": ref_img,
                "sticker_note": "嘴硬时候发",
                "mood_tag": "无语",
            }
        }
    )
    assert len(reqs) == 1
    assert reqs[0].attachment_ref == ref_img
    assert reqs[0].sticker_note == "嘴硬时候发"

    # Raw tool args extraction works cleanly alongside expand_atomic_slim_payload
    env = _slim_envelope(
        _base_slim_inner(
            ["哈哈哈这张我存了"],
            collect_sticker={
                "attachment_ref": ref_img,
                "sticker_note": "嘴硬时候发",
                "mood_tag": "无语",
            },
        )
    )
    extracted = extract_collect_sticker_requests_from_raw_tool_args(json.dumps(env, ensure_ascii=False))
    assert extracted == reqs
    expanded = expand_atomic_slim_payload(env, recall_allowed=False, allow_nontext=True)
    assert expanded["result_kind"] == "decision"
    assert expanded["expression_draft"]["beats"][0]["text"] == "哈哈哈这张我存了"

    # Malformed collect_sticker fails cleanly with explicit message
    with pytest.raises(ValueError, match="attachment_ref"):
        parse_collect_sticker_requests(
            {"collect_sticker": {"attachment_ref": "not-an-image-ref", "sticker_note": "好笑"}}
        )

    # collectable_inbound_image_refs matches recent dialogue + vision perception summary
    collectable = collectable_inbound_image_refs(
        recent_dialogue=[
            {
                "speaker": "counterpart",
                "text": "给你看这张图",
                "attachment_refs": [ref_img],
                "occurred_at": "2026-11-21T14:00:00+08:00",
            }
        ],
        perception_items=[
            {
                "analysis_kind": "vision",
                "accepted_at": "2026-11-21T14:00:05+08:00",
                "text": "一只橘猫眯眼斜睨镜头，配字“就这？”",
            }
        ],
    )
    assert len(collectable) == 1
    assert collectable[0]["attachment_ref"] == ref_img
    assert "橘猫" in collectable[0]["summary"]


@pytest.mark.asyncio
async def test_n07_inbound_author_collects_observed_sticker_and_rejects_fabricated_ref(
    tmp_path: Path,
) -> None:
    archive = QQAttachmentArchive(tmp_path / "attachments")
    vault_dir = tmp_path / "vault"
    ref_img = "qq-attachment:image:sha256:" + "e" * 64
    archive.store(ref_img, _make_png_bytes((90, 150, 230)))
    fake_ref = "qq-attachment:image:sha256:" + "f" * 64

    class _StubReviewModel:
        model = "stub-reviewer"

        async def complete_json_with_usage(self, *args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            return json.dumps({"verdict": "pass", "reasons": []}), {}

    class _StubAuthorModel:
        supports_required_tool_choice = True

        def __init__(self, target_ref: str) -> None:
            self.model = "stub-author"
            self._target_ref = target_ref

        async def complete_json_with_usage(
            self, messages: list[dict[str, Any]], **kwargs: Any
        ) -> tuple[str, dict[str, Any]]:
            import hashlib

            material = {
                "usage_contract": "model-usage.1",
                "route_class": "chat",
                "input_tokens": 120,
                "output_tokens": 45,
                "thinking_tokens": 0,
                "token_provenance": "provider_reported",
                "transport": "provider_api",
                "provider": "fake-provider",
                "provider_usage_ref": "usage:wave-c2:1",
            }
            digest = hashlib.sha256(
                json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            payload = {
                "result_kind": "decision",
                "payload_json": json.dumps(
                    {
                        "my_state": "这张图太有意思了",
                        "my_stance": "接一句顺手收了",
                        "messages": ["哈哈哈这张图太绝了"],
                        "world_claims": [],
                        "collect_sticker": {
                            "attachment_ref": self._target_ref,
                            "sticker_note": "敷衍他时专用",
                            "mood_tag": "敷衍",
                        },
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
            return json.dumps(payload, ensure_ascii=False), {
                **material,
                "provider_usage_hash": digest,
            }

    def _make_request() -> ModelInput:
        ctx = {
            "world_id": "world:test",
            "actor_ref": "agent:companion",
            "logical_time": "2026-11-21T06:00:00Z",
            "inner_life_snapshot": {
                "world_id": "world:test",
                "cursor": {
                    "world_revision": 10,
                    "deliberation_revision": 2,
                    "ledger_sequence": 20,
                    "logical_time": "2026-11-21T06:00:00Z",
                },
                "materials": {
                    "lived_moment": "当下环境：在宿舍书桌前休息。",
                    "recent_dialogue": [
                        {
                            "dialogue_id": "dialogue:observation:obs-1",
                            "speaker": "counterpart",
                            "text": "给你看这个",
                            "occurred_at": "2026-11-21T05:59:50Z",
                            "attachment_refs": [ref_img],
                        }
                    ],
                    "perception": [
                        {
                            "analysis_kind": "vision",
                            "accepted_at": "2026-11-21T05:59:55Z",
                            "text": "静态表情包：小猫敷衍竖大拇指",
                        }
                    ],
                },
            },
            "current_trigger_message": {
                "text": "给你看这个",
                "attachment_refs": [ref_img],
            },
        }
        return ModelInput(
            capsule_id="a" * 64,
            attempt_id="att-1",
            call_id="call-1",
            route=ModelRoute(tier="flash", reason_code="test", router_version="1"),
            trigger_ref="event:obs-1",
            evaluated_world_revision=10,
            evaluated_deliberation_revision=2,
            evaluated_ledger_sequence=20,
            trigger_evidence=(
                ProposalEvidenceRef(
                    ref_id="event:obs-1",
                    evidence_kind="observed_message",
                    source_world_revision=10,
                    immutable_hash="sha256:" + "1" * 64,
                ),
            ),
            trigger_message=TriggerMessage(
                event_ref="event:obs-1",
                event_payload_hash="sha256:" + "1" * 64,
                observation_ref="obs-1",
                source_world_revision=10,
                actor="user:geoff",
                channel="qq",
                reply_target="chat:user",
                text="给你看这个",
                attachment_refs=(ref_img,),
                attachment_media_types=("image",),
            ),
            model_content_json=json.dumps(ctx, ensure_ascii=False),
        )

    caps = ExpressionDraftCapabilities(
        profile_id="qq:test",
        modalities=("text", "sticker", "reaction", "typing"),
        sticker_options=(ExpressionOption(option_id="meme:cat_smug", label="猫猫偷笑"),),
        reaction_options=(ExpressionOption(option_id="haha", label="haha"),),
    )

    # 0. Verify reference_wire aliases shared_copresence_focus.attachment_ref to @r:N & expands collect_sticker back!
    from companion_daemon.world_v2.reference_wire import (
        expand_inbound_arguments,
        prepare_reference_view,
    )

    view, bindings = prepare_reference_view(
        {
            "inner_life_snapshot": {
                "source_refs": [f"fact:{hex(i)[2:] * 64}"[:69] for i in range(1, 8)],
            },
            "current_trigger_message": {
                "text": "给你看这个",
                "attachment_refs": [ref_img],
                "shared_copresence_focus": {
                    "kind": "inbound_image",
                    "shared_by": "counterpart",
                    "turn_age": 0,
                    "attachment_ref": ref_img,
                    "focus": "小猫敷衍竖大拇指",
                },
            },
        }
    )
    aliased_ref = view["current_trigger_message"]["shared_copresence_focus"]["attachment_ref"]
    assert aliased_ref.startswith("@r:")
    raw_with_alias = json.dumps(
        _slim_envelope(
            _base_slim_inner(
                ["哈哈哈收了"],
                collect_sticker={
                    "attachment_ref": aliased_ref,
                    "sticker_note": "敷衍他时专用",
                    "mood_tag": "敷衍",
                },
            )
        ),
        ensure_ascii=False,
    )
    expanded_args = expand_inbound_arguments(raw_with_alias, bindings)
    extracted_after_expand = extract_collect_sticker_requests_from_raw_tool_args(expanded_args)
    assert len(extracted_after_expand) == 1
    assert extracted_after_expand[0].attachment_ref == ref_img

    # 1. Valid observed attachment_ref -> succeeds & persists collected sticker to vault!
    stub_ok = _StubAuthorModel(ref_img)
    author_ok = _InboundCharacterAuthor(
        flash_model=stub_ok,
        visible_source_review_model=GroundedVisibleReviewer(source_model=_StubReviewModel()),
        whole_candidate_mode=True,
        atomic_tool_envelope_version="slim4",
        visible_source_review_version="25",
        inbound_context_window=True,
        expression_capabilities=caps,
        sticker_vault_dir=vault_dir,
        attachment_archive=archive,
    )
    out = await author_ok._propose_appraisal(_make_request())
    assert out is not None
    vault_entries = ensure_sticker_vault_ready(vault_dir)
    collected = [e for e in vault_entries if e.source == "collected_by_character"]
    assert len(collected) == 1
    assert collected[0].sticker_note == "敷衍他时专用"
    assert collected[0].mood_tag == "敷衍"
    assert collected[0].source_attachment_ref == ref_img

    # 2. Fabricated unobserved attachment_ref -> rejected cleanly & nothing saved!
    vault_dir_bad = tmp_path / "vault_bad"
    author_bad = _InboundCharacterAuthor(
        flash_model=_StubAuthorModel(fake_ref),
        visible_source_review_model=GroundedVisibleReviewer(source_model=_StubReviewModel()),
        whole_candidate_mode=True,
        atomic_tool_envelope_version="slim4",
        visible_source_review_version="25",
        inbound_context_window=True,
        expression_capabilities=caps,
        sticker_vault_dir=vault_dir_bad,
        attachment_archive=archive,
    )
    author_bad._character_interior_recall_delegate = True
    with pytest.raises(Exception) as exc_info:
        await author_bad._propose_appraisal(_make_request())
    assert "reselection" in str(exc_info.value) or "attachment_ref" in str(exc_info.value)
    assert not (vault_dir_bad / "collection_audit.jsonl").exists()


# ---------------------------------------------------------------------------
# N15: Direction 7 Core — Shared Co-Presence Multi-Turn Focus Anchor
# ---------------------------------------------------------------------------


def test_n15_shared_copresence_anchor_persists_3_to_6_turns_and_ages_out_cleanly() -> None:
    t0 = datetime(2026, 11, 21, 14, 0, 0, tzinfo=UTC)
    ref_img = "qq-attachment:image:sha256:" + "9" * 64
    perception_items = [
        {
            "analysis_kind": "vision",
            "accepted_at": (t0 + timedelta(seconds=5)).isoformat(),
            "text": "一只橘猫卡在纸箱里露出大肚子，配字“卡住了”",
        }
    ]

    # Turn 0: user sends image
    rows_t0 = [
        {
            "speaker": "counterpart",
            "text": "快看我小区这只橘猫",
            "attachment_refs": [ref_img],
            "occurred_at": t0.isoformat(),
        }
    ]
    a0 = extract_shared_copresence_anchor(
        dialogue_rows=rows_t0,
        perception_items=perception_items,
        logical_time=t0 + timedelta(seconds=10),
    )
    assert a0 is not None
    assert a0["kind"] == "inbound_image"
    assert a0["turn_age"] == 0
    assert a0["attachment_ref"] == ref_img
    assert "橘猫卡在纸箱" in str(a0["focus"])

    # Turn 3: 3 short banter turns later -> still alive automatically (no 1-turn visual amnesia!)
    rows_t3 = [
        *rows_t0,
        {"speaker": "companion", "text": "哈哈哈哈救命", "occurred_at": (t0 + timedelta(minutes=1)).isoformat()},
        {"speaker": "counterpart", "text": "绝了吧", "occurred_at": (t0 + timedelta(minutes=2)).isoformat()},
        {"speaker": "companion", "text": "笑死我了", "occurred_at": (t0 + timedelta(minutes=3)).isoformat()},
    ]
    a3 = extract_shared_copresence_anchor(
        dialogue_rows=rows_t3,
        perception_items=perception_items,
        logical_time=t0 + timedelta(minutes=4),
    )
    assert a3 is not None
    assert a3["turn_age"] == 3
    assert a3["attachment_ref"] == ref_img

    # Turn 4 with continuity cue ("纸箱" / "那只") -> stays alive!
    rows_t4_cont = [
        *rows_t3,
        {"speaker": "counterpart", "text": "它后来自己从纸箱里钻出来了", "occurred_at": (t0 + timedelta(minutes=5)).isoformat()},
    ]
    a4_cont = extract_shared_copresence_anchor(
        dialogue_rows=rows_t4_cont,
        perception_items=perception_items,
        logical_time=t0 + timedelta(minutes=5),
    )
    assert a4_cont is not None
    assert a4_cont["turn_age"] == 4

    # Turn 4 after topic shifts completely -> cleanly ages out!
    rows_t4_drift = [
        *rows_t3[:-1],
        {"speaker": "companion", "text": "对了你明早有早八吗", "occurred_at": (t0 + timedelta(minutes=4)).isoformat()},
        {"speaker": "counterpart", "text": "有两节高数课头疼", "occurred_at": (t0 + timedelta(minutes=5)).isoformat()},
    ]
    a4_drift = extract_shared_copresence_anchor(
        dialogue_rows=rows_t4_drift,
        perception_items=perception_items,
        logical_time=t0 + timedelta(minutes=5),
    )
    assert a4_drift is None

    # Turn 7 (> max_turn_age=6) -> always ages out even with overlap
    rows_t7 = [
        *rows_t4_cont,
        {"speaker": "companion", "text": "纸箱还在吗", "occurred_at": (t0 + timedelta(minutes=6)).isoformat()},
        {"speaker": "counterpart", "text": "纸箱被收走了", "occurred_at": (t0 + timedelta(minutes=7)).isoformat()},
        {"speaker": "companion", "text": "橘猫呢", "occurred_at": (t0 + timedelta(minutes=8)).isoformat()},
    ]
    assert (
        extract_shared_copresence_anchor(
            dialogue_rows=rows_t7,
            perception_items=perception_items,
            logical_time=t0 + timedelta(minutes=9),
        )
        is None
    )

    # Gap > 60 minutes -> ages out cleanly
    assert (
        extract_shared_copresence_anchor(
            dialogue_rows=rows_t0,
            perception_items=perception_items,
            logical_time=t0 + timedelta(hours=2),
        )
        is None
    )


def test_n15_shared_copresence_detects_bilibili_link_and_outbound_photo() -> None:
    t0 = datetime(2026, 11, 21, 15, 0, 0, tzinfo=UTC)
    bili_rows = [
        {
            "speaker": "counterpart",
            "text": "你看这个 https://www.bilibili.com/video/BV1xx411c7mD 太离谱了",
            "occurred_at": t0.isoformat(),
        },
        {
            "speaker": "companion",
            "text": "点开看看",
            "occurred_at": (t0 + timedelta(seconds=30)).isoformat(),
        },
    ]
    bili_anchor = extract_shared_copresence_anchor(
        dialogue_rows=bili_rows,
        perception_items=[
            {
                "canonical_url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "headline": "成都深夜冒菜探店翻车现场",
                "subjective_summary": "老板手抖放了三勺小米辣把博主辣哭",
            }
        ],
        logical_time=t0 + timedelta(minutes=1),
    )
    assert bili_anchor is not None
    assert bili_anchor["kind"] == "shared_video"
    assert bili_anchor["turn_age"] == 1
    assert "成都深夜冒菜" in str(bili_anchor["focus"])
    assert "BV1xx411c7mD" in str(bili_anchor["url"])

    # Outbound photo shared by companion
    photo_rows = [
        {
            "speaker": "companion",
            "text": "[一张照片：窗台夕阳洒在摊开的笔记上]",
            "occurred_at": t0.isoformat(),
        },
        {
            "speaker": "counterpart",
            "text": "光线好好看",
            "occurred_at": (t0 + timedelta(seconds=40)).isoformat(),
        },
    ]
    photo_anchor = extract_shared_copresence_anchor(
        dialogue_rows=photo_rows,
        logical_time=t0 + timedelta(minutes=1),
    )
    assert photo_anchor is not None
    assert photo_anchor["kind"] == "outbound_photo"
    assert photo_anchor["shared_by"] == "companion"
    assert "窗台夕阳" in str(photo_anchor["focus"])


# ---------------------------------------------------------------------------
# Slim4 Context Health & Pass 1 / Pass 2 + Cross-Turn KV Cache Stability
# ---------------------------------------------------------------------------


def test_wave_c2_slim4_context_health_zero_violations_and_kv_prefix_stability() -> None:
    ref_img = "qq-attachment:image:sha256:" + "7" * 64

    def _build_packet(trigger_text: str, *, include_image: bool) -> dict[str, object]:
        return {
            "expression_capabilities": {
                "modalities": ["text", "reaction", "sticker", "typing"],
                "reaction_options": [{"option_id": "haha", "label": "haha"}],
                "sticker_options": [
                    {"option_id": "meme:cat_smug", "label": "猫猫偷笑[画面:小猫偷笑]"},
                    {
                        "option_id": "meme:user_abc1234567",
                        "label": "自存[吐槽·嘴硬专用]",
                        "sticker_note": "嘴硬专用",
                        "mood_tag": "吐槽",
                        "source": "collected_by_character",
                    },
                    {"option_id": "qq-face:179", "label": "doge"},
                ],
            },
            "inner_life_snapshot": {
                "cursor": {"logical_time": "2026-11-21T15:10:00+08:00"},
                "materials": {
                    "lived_moment": "当下环境：在宿舍书桌前休息。",
                    "relevant_facts": [
                        {
                            "subject_ref": "user:geoff",
                            "occurred_at": "2026-11-18T10:00:00+08:00",
                            "source_excerpt": "在成都读书",
                        }
                    ],
                    "recent_dialogue": [
                        {
                            "speaker": "counterpart",
                            "text": "快看这张图",
                            "occurred_at": "2026-11-21T15:08:00+08:00",
                            "reply_message_id": "550001",
                            **({"attachment_refs": [ref_img]} if include_image else {}),
                        }
                    ],
                    "perception": [
                        {
                            "analysis_kind": "vision",
                            "accepted_at": "2026-11-21T15:08:05+08:00",
                            "text": "静态表情包：小猫抱着奶茶一脸无辜",
                        }
                    ],
                    "recallable_own_messages": [
                        {"message_id": "889900", "text": "刚才那句", "sent_ago_seconds": 20}
                    ],
                },
            },
            "current_trigger_message": {
                "text": trigger_text,
                "reaction_target_message_id": "550002",
                **({"attachment_refs": [ref_img]} if include_image else {}),
            },
        }

    pkt1 = compact_slim4_inbound_wire(bounded_inbound_context(_build_packet("笑死像不像你", include_image=True)))
    pkt2 = compact_slim4_inbound_wire(bounded_inbound_context(_build_packet("晚上吃啥", include_image=False)))

    # 1. Zero slim4 context health violations (no corner brackets, bounded inner_moment, <=1 self prose region)
    assert audit_slim4_context_health(pkt1).violations == ()
    assert audit_slim4_context_health(pkt2).violations == ()

    # Co-presence anchor and collect_sticker affordance live strictly in volatile tail
    assert "shared_copresence_focus" in pkt1["current_trigger_message"]
    assert "collect_sticker" in pkt1["current_trigger_message"]["qq_expressive_palette"]
    assert "meme:user_abc1234567(吐槽·嘴硬专用)" in pkt1["current_trigger_message"]["qq_expressive_palette"]
    assert "shared_copresence_focus" not in pkt2["current_trigger_message"]
    assert "collect_sticker" not in pkt2["current_trigger_message"]["qq_expressive_palette"]

    # 2. Static materials prefix (relevant_facts) stays byte-identical across volatile tail shifts
    assert (
        json.dumps(pkt1["inner_life_snapshot"]["materials"]["relevant_facts"], ensure_ascii=False, sort_keys=True)
        == json.dumps(pkt2["inner_life_snapshot"]["materials"]["relevant_facts"], ensure_ascii=False, sort_keys=True)
    )

    # 3. Pass 1 / Pass 2 shared KV prefix is 100% byte-identical (appends inside outer JSON object)
    base_user_content = json.dumps(pkt1, ensure_ascii=False, separators=(",", ":"))
    shared_prefix = base_user_content[:-1]
    p1 = build_pass1_user_content(base_user_content)
    p2 = build_pass2_user_content(base_user_content, "哈哈哈好可爱，收了这张图")
    assert p1.startswith(shared_prefix)
    assert p2.startswith(shared_prefix)
    assert p1[: len(shared_prefix)] == p2[: len(shared_prefix)]

    # 4. System prompt mentions collect_sticker & reply_to_message_id cleanly without dialogue scripts
    sys_prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="我是沈知栀。",
        recall_available=False,
    )
    assert "collect_sticker" in sys_prompt
    assert "reply_to_message_id" in sys_prompt
    assert "shared_copresence_focus" in sys_prompt
    assert "recalled_counterpart_message" in sys_prompt


def test_builtin_curated_sticker_pack_materializes_bundled_assets_verbatim(
    tmp_path: Path,
) -> None:
    from companion_daemon.world_v2.sticker_vault import (
        BUILTIN_MEME_ENTRIES,
        _BUILTIN_ASSET_DIR,
        format_sticker_palette_entry,
    )

    assert len(BUILTIN_MEME_ENTRIES) == 24
    option_ids = [item.option_id for item in BUILTIN_MEME_ENTRIES]
    filenames = [item.filename for item in BUILTIN_MEME_ENTRIES]
    assert len(option_ids) == len(set(option_ids))
    assert len(filenames) == len(set(filenames))

    vault_dir = tmp_path / "sticker_vault"
    entries = ensure_sticker_vault_ready(vault_dir)
    assert len(entries) == len(BUILTIN_MEME_ENTRIES)

    for entry in BUILTIN_MEME_ENTRIES:
        assert len(entry.label) <= 120
        assert format_sticker_palette_entry(entry).startswith(f"{entry.option_id}(")
        bundled = _BUILTIN_ASSET_DIR / entry.filename
        assert bundled.is_file() and bundled.stat().st_size > 0
        materialized = resolve_sticker_vault_image_path(entry.option_id, vault_dir=vault_dir)
        assert materialized is not None
        assert materialized.read_bytes() == bundled.read_bytes()
        header = materialized.read_bytes()[:8]
        if entry.filename.endswith(".gif"):
            assert header.startswith((b"GIF87a", b"GIF89a"))
        else:
            assert header.startswith(b"\x89PNG\r\n\x1a\n")

