"""Mind v3 — Ring 3 QQ Embodiment / Channel Plugin.

Cleanly separates OneBot/NapCat QQ transport & sensory rendering from the Mind Core:
- Parses private C2C messages, images, voice records, Bilibili links, pokes, and friend recalls.
- Renders lossless CST sensory feed with natural gap markers, Fuzzy-Trace old own-bubble
  folding, and honest recall visibility (ZERO bossy `*_gap_note` / `*_rhythm_note` scripts!).
- Delivers QQ-native affordances with human thumb-typing inter-bubble pacing.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import inspect
import json
import logging
import re
from typing import Any
from uuid import uuid4

from companion_daemon.emotion_reactions import qq_emoji_id
from companion_daemon.onebot_adapter import OneBotReplyTarget
from companion_daemon.world_v2.beat_composition_pacing import burst_composition_schedule

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .media_plugin import MediaPlugin
from .models import (
    SHANGHAI_TZ,
    ChatMessage,
    EmbodiedState,
    MindAction,
    ScheduledWake,
    to_shanghai,
)
from .store import MindV3Store

logger = logging.getLogger(__name__)

_QQ_RECALL_WINDOW_SECONDS = 120.0
_BILIBILI_BV_RE = re.compile(r"(?<![A-Za-z0-9])(BV1[A-Za-z0-9]{9})(?![A-Za-z0-9])")
_BILIBILI_SHORT_RE = re.compile(r"https?://b23\.tv/[0-9A-Za-z_-]{4,24}")

_QQ_FACE_ID_TO_NAME: dict[str, str] = {
    "5": "撇嘴",
    "6": "害羞",
    "13": "偷笑",
    "14": "微笑",
    "21": "可爱",
    "32": "疑问",
    "66": "爱心",
    "76": "赞",
    "179": "doge",
}

_REACTION_NAME_TO_EMOJI_ID: dict[str, str] = {
    "赞": "128077",
    "点赞": "128077",
    "👍": "128077",
    "like": "128077",
    "爱心": "10084",
    "红心": "10084",
    "比心": "10084",
    "❤": "10084",
    "❤️": "10084",
    "heart": "10084",
    "笑哭": "128514",
    "哈哈": "128514",
    "😂": "128514",
    "haha": "128514",
    "惊讶": "128558",
    "哇": "128558",
    "😮": "128558",
    "wow": "128558",
    "流泪": "128546",
    "哭": "128546",
    "😢": "128546",
    "sad": "128546",
    "火": "128293",
    "🔥": "128293",
    "fire": "128293",
    "星星": "11088",
    "⭐": "11088",
    "star": "11088",
    "闪电": "9889",
    "⚡": "9889",
    "bolt": "9889",
}


def _resolve_reaction_emoji_id(raw_reaction: str | None) -> str | None:
    if not raw_reaction:
        return None
    cleaned = str(raw_reaction).strip()
    if not cleaned:
        return None
    if cleaned.isdigit():
        return cleaned
    mapped = qq_emoji_id(cleaned.lower()) or _REACTION_NAME_TO_EMOJI_ID.get(cleaned) or _REACTION_NAME_TO_EMOJI_ID.get(cleaned.lower())
    if mapped:
        return mapped
    for key, val in _REACTION_NAME_TO_EMOJI_ID.items():
        if key in cleaned:
            return val
    return None


def _onebot_resp_ok(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return False
    status = str(resp.get("status") or "").strip().lower()
    retcode = resp.get("retcode")
    if status == "failed":
        return False
    if retcode is not None:
        try:
            return int(str(retcode)) == 0
        except ValueError:
            return status == "ok"
    return status == "ok" or not status


def _extract_platform_msg_id(resp: Any) -> str:
    if not isinstance(resp, dict):
        return ""
    data = resp.get("data")
    if isinstance(data, dict) and data.get("message_id") is not None:
        return str(data["message_id"]).strip()
    if resp.get("message_id") is not None:
        return str(resp["message_id"]).strip()
    return ""


def _parse_event_timestamp(payload: dict[str, Any], *, clock: Clock | None = None) -> datetime:
    raw_ts = payload.get("time")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return datetime.fromtimestamp(float(raw_ts), tz=SHANGHAI_TZ)
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            val = float(raw_ts.strip())
            if val > 0:
                return datetime.fromtimestamp(val, tz=SHANGHAI_TZ)
        except ValueError:
            pass
    return resolve_clock(clock).now()


def _extract_json_card_summary(raw_data: Any) -> str:
    if isinstance(raw_data, dict):
        raw_str = raw_data.get("data")
        if isinstance(raw_str, str):
            raw_data = raw_str
        else:
            raw_data = json.dumps(raw_data, ensure_ascii=False)
    if not isinstance(raw_data, str) or not raw_data.strip():
        return ""
    try:
        card = json.loads(raw_data)
    except Exception:
        return ""
    if not isinstance(card, dict):
        return ""
    bits: list[str] = []
    prompt_text = str(card.get("prompt") or "").strip()
    if prompt_text:
        bits.append(prompt_text)
    meta = card.get("meta")
    if isinstance(meta, dict):
        for val in meta.values():
            if not isinstance(val, dict):
                continue
            for key in ("title", "desc", "qqdocurl", "jumpUrl", "preview"):
                field_val = str(val.get(key) or "").strip()
                if field_val and field_val not in bits:
                    bits.append(field_val)
    return " ".join(bits)[:320]


def _classify_bubble_cadence(bubbles: list[str]) -> str:
    """Classify natural typing cadence strictly from the bubbles the character already authored."""
    n = len(bubbles)
    if n <= 1:
        return "conversational"
    avg_len = sum(len(b) for b in bubbles) / max(1, n)
    urgent_hits = sum(1 for b in bubbles if any(ch in b for ch in ("!", "！", "?", "？")))
    if n >= 4 and avg_len <= 22.0:
        return "rapid"
    if n >= 3 and urgent_hits >= 2 and avg_len <= 26.0:
        return "escalating"
    if n <= 3 and any(("……" in b or "..." in b) for b in bubbles):
        return "hesitant"
    return "conversational"


def _compute_bubble_cadence_delays(
    bubbles: list[str],
    *,
    plan_id: str,
    energy_level: float = 0.78,
) -> tuple[str, list[float]]:
    """Compute realistic thumb-typing inter-bubble delays matching authored tempo & physical energy."""
    n = len(bubbles)
    if n <= 1:
        return "conversational", [0.0] * n
    profile = _classify_bubble_cadence(bubbles)
    raw = burst_composition_schedule([len(b) for b in bubbles], plan_id=plan_id)
    if profile == "rapid":
        # High-energy / rapid-fire burst ("无限火力" snap): 0.35s - 0.85s per short bubble
        delays = [0.0, *(round(min(0.85, max(0.35, d * 0.42)), 3) for d in raw[1:])]
    elif profile == "escalating":
        # Starts fast and punches rhythmically: 0.40s - 1.05s
        delays = [0.0]
        for idx, d in enumerate(raw[1:], start=1):
            frac = (idx - 1) / max(1, n - 2)
            base = 0.40 + 0.35 * frac
            delays.append(round(min(1.05, max(0.40, base + (d - 1.0) * 0.18)), 3))
    elif profile == "hesitant":
        # Pause-and-think pacing for trailing ellipsis / delicate replies: 1.5s - 2.9s
        delays = [0.0, *(round(min(2.9, max(1.5, d * 1.15)), 3) for d in raw[1:])]
    else:
        # Everyday conversational thumb-typing: 0.70s - 1.75s
        delays = [0.0, *(round(min(1.75, max(0.70, d * 0.85)), 3) for d in raw[1:])]
    # Pure physical motor-speed scaling from physiological energy (smooth ramp, ZERO mood bias!)
    e_val = max(0.05, min(1.0, float(energy_level)))
    if e_val < 0.45:
        fatigue_scale = 1.0 + 0.42 * (((0.45 - e_val) / 0.40) ** 1.25)
        delays = [0.0, *(round(min(3.4, d * fatigue_scale), 3) for d in delays[1:])]
    return profile, delays


class QQChannelPlugin:
    """Affordance + Sensory Feed plugin for QQ private C2C chat."""

    last_bubble_cadence: str = "conversational"

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store,
        media: MediaPlugin,
        *,
        reply_target_factory: Callable[..., Any] | None = None,
        pacing_enabled: bool = True,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.media = media
        self._reply_target_factory = reply_target_factory
        self.pacing_enabled = pacing_enabled
        self._clock: Clock = resolve_clock(clock)

    def set_shared_copresence(self, description: str, *, at: datetime | None = None) -> None:
        clean = str(description or "").strip()
        ts = (to_shanghai(at) or self._clock.now()).astimezone(SHANGHAI_TZ)
        if not clean:
            self.store.save_kv("shared_copresence", "", at=ts)
            return
        self.store.save_kv("shared_copresence", {"text": clean, "at": ts.isoformat()}, at=ts)

    def active_shared_copresence(self, now: datetime, *, ttl_minutes: float = 30.0) -> str:
        raw = self.store.load_kv("shared_copresence", "")
        if isinstance(raw, dict):
            text = str(raw.get("text") or "").strip()
            ts = to_shanghai(raw.get("at"))
            if not text:
                return ""
            if ts is not None and (now.astimezone(SHANGHAI_TZ) - ts).total_seconds() > ttl_minutes * 60.0:
                self.store.save_kv("shared_copresence", "", at=now)
                return ""
            return text
        return str(raw or "").strip()

    def _build_reply_target(self) -> Any:
        uid = int(self.config.target_user_id) if self.config.target_user_id.isdigit() else None
        if self._reply_target_factory is not None:
            sig = inspect.signature(self._reply_target_factory)
            params = sig.parameters
            if not params:
                return self._reply_target_factory()
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kwargs: dict[str, Any] = {}
            all_args = {
                "api_url": self.config.onebot_api_url,
                "user_id": uid,
                "access_token": self.config.onebot_access_token,
            }
            for k, v in all_args.items():
                if has_var_kw or k in params:
                    kwargs[k] = v
            return self._reply_target_factory(**kwargs)
        return OneBotReplyTarget(
            api_url=self.config.onebot_api_url,
            user_id=uid,
            access_token=self.config.onebot_access_token,
        )

    # -------------------- OneBot 11 Ingress Parsing --------------------
    def parse_onebot_event(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Parse OneBot 11 private C2C message / recall / poke events; ignore groups & heartbeats."""
        if not isinstance(payload, dict):
            return None

        post_type = str(payload.get("post_type") or "").strip()
        if post_type == "meta_event":
            return None
        if payload.get("group_id") not in (None, "", 0, "0"):
            return None

        self_id = str(payload.get("self_id") or "").strip()
        target_uid = (self.config.target_user_id or "").strip()
        observed_at = _parse_event_timestamp(payload, clock=self._clock)

        # ---- Private Message ----
        if post_type == "message":
            if str(payload.get("message_type") or "").strip() != "private":
                return None
            user_id = str(payload.get("user_id") or "").strip()
            if not user_id or (self_id and user_id == self_id):
                return None
            if target_uid and user_id != target_uid:
                return None

            platform_msg_id = str(payload.get("message_id") or "").strip()
            raw_segments = payload.get("message")
            text_parts: list[str] = []
            attachments: list[dict[str, Any]] = []
            reply_to_msg_id = ""
            has_sticker_image = False

            if isinstance(raw_segments, list):
                for seg in raw_segments:
                    if not isinstance(seg, dict):
                        continue
                    seg_type = str(seg.get("type") or "").strip()
                    data = seg.get("data")
                    data = data if isinstance(data, dict) else {}

                    if seg_type == "text":
                        chunk = str(data.get("text") or "")
                        if chunk.strip():
                            text_parts.append(chunk.strip())
                    elif seg_type == "face":
                        fid = str(data.get("id") or "").strip()
                        if fid:
                            face_label = _QQ_FACE_ID_TO_NAME.get(fid)
                            text_parts.append(f"[{face_label}]" if face_label else f"[qq-face:{fid}]")
                    elif seg_type in {"mface", "market_face"}:
                        summary = str(data.get("summary") or "表情包").strip()
                        text_parts.append(f"[表情包:{summary}]")
                        url = str(data.get("url") or "").strip()
                        if url:
                            attachments.append({"kind": "image", "url": url, "file": "", "summary": summary, "is_sticker": True})
                            has_sticker_image = True
                    elif seg_type == "reply":
                        rid = str(data.get("id") or "").strip()
                        if rid:
                            reply_to_msg_id = rid
                    elif seg_type == "image":
                        summary = str(data.get("summary") or "").strip()
                        sub_type = data.get("sub_type")
                        is_meme = str(sub_type) == "1" or "动画表情" in summary or "表情" in summary
                        if is_meme:
                            has_sticker_image = True
                        attachments.append(
                            {
                                "kind": "image",
                                "file": str(data.get("file") or "").strip(),
                                "url": str(data.get("url") or "").strip(),
                                "path": str(data.get("path") or "").strip(),
                                "summary": summary,
                                "is_sticker": is_meme,
                            }
                        )
                    elif seg_type == "record":
                        attachments.append(
                            {
                                "kind": "record",
                                "file": str(data.get("file") or "").strip(),
                                "url": str(data.get("url") or "").strip(),
                                "path": str(data.get("path") or "").strip(),
                            }
                        )
                    elif seg_type == "video":
                        attachments.append(
                            {
                                "kind": "video",
                                "file": str(data.get("file") or "").strip(),
                                "url": str(data.get("url") or "").strip(),
                                "path": str(data.get("path") or "").strip(),
                                "file_id": str(data.get("file_id") or "").strip(),
                                "name": str(data.get("name") or "").strip(),
                            }
                        )
                    elif seg_type == "forward":
                        fid = str(data.get("id") or data.get("resid") or data.get("file_name") or "").strip()
                        if fid:
                            attachments.append({"kind": "forward", "id": fid})
                    elif seg_type == "file":
                        attachments.append(
                            {
                                "kind": "file",
                                "file": str(data.get("file") or "").strip(),
                                "url": str(data.get("url") or "").strip(),
                                "path": str(data.get("path") or "").strip(),
                                "file_id": str(data.get("file_id") or "").strip(),
                                "name": str(data.get("name") or data.get("file_name") or data.get("file") or "").strip(),
                                "file_size": data.get("file_size") or data.get("size"),
                            }
                        )
                    elif seg_type == "json":
                        card_text = _extract_json_card_summary(data)
                        if card_text:
                            text_parts.append(card_text)
                        raw_json_str = data.get("data") if isinstance(data.get("data"), str) else ""
                        if raw_json_str and "multimsg" in raw_json_str.lower() and "resid" in raw_json_str:
                            try:
                                parsed_card = json.loads(raw_json_str)
                                detail = (
                                    (parsed_card.get("meta") or {}).get("detail")
                                    if isinstance(parsed_card, dict)
                                    else None
                                )
                                resid = str((detail or {}).get("resid") or "").strip() if isinstance(detail, dict) else ""
                                if resid:
                                    attachments.append({"kind": "forward", "id": resid})
                            except Exception:
                                pass
            elif isinstance(raw_segments, str) and raw_segments.strip():
                text_parts.append(raw_segments.strip())
            elif isinstance(payload.get("raw_message"), str) and str(payload["raw_message"]).strip():
                text_parts.append(str(payload["raw_message"]).strip())

            combined_text = " ".join(text_parts).strip()
            bvids = list(dict.fromkeys(_BILIBILI_BV_RE.findall(combined_text)))

            has_images = any(a.get("kind") == "image" for a in attachments)
            has_records = any(a.get("kind") == "record" for a in attachments)
            has_videos = any(a.get("kind") == "video" for a in attachments)
            has_forwards = any(a.get("kind") == "forward" for a in attachments)
            has_files = any(a.get("kind") == "file" for a in attachments)

            if combined_text:
                modality = "text"
            elif has_images:
                modality = "sticker" if has_sticker_image else "image"
                combined_text = "[发来一个表情包]" if has_sticker_image else "[发来一张图片]"
            elif has_records:
                modality = "voice"
                combined_text = "[发来一条语音]"
            elif has_videos:
                modality = "video"
                combined_text = "[发来一段短视频]"
            elif has_forwards:
                modality = "forward"
                combined_text = "[发来一条合并转发聊天记录]"
            elif has_files:
                modality = "file"
                first_name = next((str(a.get("name") or "").strip() for a in attachments if a.get("kind") == "file"), "")
                combined_text = f"[发来一个文件：{first_name}]" if first_name else "[发来一个文件]"
            else:
                return None

            chat_msg = ChatMessage(
                id=None,
                speaker="user",
                text=combined_text,
                at=observed_at,
                modality=modality,
                platform_msg_id=platform_msg_id,
                recalled=False,
                seen_before_recall=True,
                attachments=attachments,
                reply_to_msg_id=reply_to_msg_id,
            )
            return {
                "kind": "message",
                "user_id": user_id,
                "message": chat_msg,
                "reply_to_msg_id": reply_to_msg_id,
                "attachments": attachments,
                "bilibili_bvids": bvids,
                "at": observed_at,
            }

        # ---- Notices (friend_recall & private poke) ----
        if post_type == "notice":
            notice_type = str(payload.get("notice_type") or "").strip()
            sub_type = str(payload.get("sub_type") or "").strip()

            if notice_type == "friend_recall":
                user_id = str(payload.get("user_id") or "").strip()
                operator_id = str(payload.get("operator_id") or "").strip()
                if not user_id or (self_id and user_id == self_id):
                    return None
                if self_id and operator_id and operator_id == self_id:
                    return None
                if target_uid and user_id != target_uid:
                    return None
                recalled_msg_id = str(payload.get("message_id") or "").strip()
                if not recalled_msg_id:
                    return None

                seen_before_recall = self._was_message_seen_before_recall(recalled_msg_id)
                marked = self.store.mark_message_recalled(
                    recalled_msg_id,
                    seen_before_recall=seen_before_recall,
                )
                return {
                    "kind": "friend_recall",
                    "user_id": user_id,
                    "platform_msg_id": recalled_msg_id,
                    "seen_before_recall": seen_before_recall,
                    "marked": marked,
                    "at": observed_at,
                }

            if (notice_type == "notify" and sub_type == "poke") or sub_type == "poke" or notice_type == "poke":
                user_id = str(payload.get("user_id") or payload.get("sender_id") or "").strip()
                target_id = str(payload.get("target_id") or "").strip()
                if not user_id or (self_id and user_id == self_id):
                    return None
                if self_id and target_id and target_id != self_id:
                    return None
                if target_uid and user_id != target_uid:
                    return None

                suffix = ""
                raw_info = payload.get("raw_info")
                if isinstance(raw_info, list):
                    txt_chunks = [
                        str(item.get("txt") or item.get("tx") or "").strip()
                        for item in raw_info
                        if isinstance(item, dict)
                    ]
                    joined = "".join(c for c in txt_chunks if c).strip()
                    if joined and joined not in {"戳了戳", "戳了戳你"} and len(joined) <= 48:
                        suffix = f"（{joined}）"

                raw_id = str(payload.get("message_id") or payload.get("notice_id") or "").strip()
                poke_id = f"poke:{user_id}:{raw_id}" if raw_id else f"poke:{user_id}:{int(observed_at.timestamp())}"
                poke_msg = ChatMessage(
                    id=None,
                    speaker="user",
                    text=f"[在QQ戳了戳你]{suffix}",
                    at=observed_at,
                    modality="poke",
                    platform_msg_id=poke_id,
                )
                return {
                    "kind": "poke",
                    "user_id": user_id,
                    "message": poke_msg,
                    "at": observed_at,
                }

        return None

    def _was_message_seen_before_recall(self, platform_msg_id: str) -> bool:
        """Honestly determine whether we had already processed a turn after this message.

        Hard anti-telepathy invariant: a message still sitting unseen in `pending_sensory_inbox`
        was NEVER seen before recall, even if an intervening proactive check-in sent a `self` row!
        """
        recent = self.store.recent_messages(limit=60)
        target_msg = next((m for m in reversed(recent) if m.platform_msg_id == platform_msg_id), None)
        if target_msg is None or target_msg.id is None:
            return False
        raw_deferred = self.store.load_kv("pending_sensory_inbox")
        if isinstance(raw_deferred, list):
            for it in raw_deferred:
                if not isinstance(it, dict):
                    continue
                if it.get("id") == target_msg.id or str(it.get("platform_msg_id") or "") == platform_msg_id:
                    return False
        last_processed = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
        if target_msg.id <= last_processed:
            return True
        return any(m.speaker == "self" and (m.id or 0) > target_msg.id for m in recent)

    # -------------------- Objective QQ Chat Cadence Observation --------------------
    def observe_chat_cadence(self, now: datetime | None = None) -> dict[str, Any]:
        """Pure timestamp-based chat heat observation reusing `conversation_cadence.py`.

        Returns both current heat (`hot`/`warm`/`cold`) and whether the conversation WAS
        in an active back-and-forth `hot` streak right before the current silence began.
        """
        from companion_daemon.conversation_cadence import derive_conversation_cadence

        now_local = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        recent = [
            m
            for m in self.store.recent_messages(limit=20)
            if not (m.recalled and not m.seen_before_recall)
        ]
        if not recent:
            return {
                "heat": "cold",
                "alternating_turns": 0,
                "hot_streak_turns": 0,
                "was_hot_before_silence": False,
                "gap_seconds": None,
                "last_speaker": "",
                "last_msg_id": 0,
                "summary": "",
            }

        uid = self.config.target_user_id or "counterpart"
        raw_state = {
            "recent_messages": [
                {
                    "user_id": uid,
                    "direction": "in" if m.speaker == "user" else "out",
                    "observed_at": m.at.astimezone(SHANGHAI_TZ).isoformat(),
                }
                for m in recent
            ]
        }
        cadence = derive_conversation_cadence(raw_state, user_id=uid, observed_at=now_local)

        # Collapse consecutive bubbles from the same speaker within 2m into conversational turns
        turns: list[tuple[str, datetime, datetime]] = []
        for m in recent:
            mt = m.at.astimezone(SHANGHAI_TZ)
            if turns and turns[-1][0] == m.speaker and (mt - turns[-1][2]).total_seconds() <= 120.0:
                turns[-1] = (m.speaker, turns[-1][1], mt)
            else:
                turns.append((m.speaker, mt, mt))

        # Count trailing alternating turns with inter-turn gaps <= 120s (genuine back-and-forth heat)
        hot_streak_turns = 1
        inter_gaps: list[float] = []
        for idx in range(len(turns) - 1, 0, -1):
            cur_spk, cur_start, _ = turns[idx]
            prev_spk, _, prev_end = turns[idx - 1]
            if cur_spk == prev_spk:
                break
            gap_s = max(0.0, (cur_start - prev_end).total_seconds())
            if gap_s > 120.0:
                break
            hot_streak_turns += 1
            inter_gaps.append(gap_s)

        last_msg = recent[-1]
        silence_s = max(0.0, (now_local - last_msg.at.astimezone(SHANGHAI_TZ)).total_seconds())
        # Detect mutually settled natural partings/goodbyes in the final 3 messages so a scheduled
        # "going to eat / study / sleep / talk tomorrow" farewell isn't misread as sudden drop-off.
        tail_txt = " ".join(str(m.text or "") for m in recent[-3:])
        ended_with_parting = bool(
            re.search(
                r"(?:晚安|先睡|去睡|早点睡|明天见|明儿见|回见|明晚聊|明天聊|明天再聊|改天聊|下回聊|回聊|回头聊|晚点聊|"
                r"先去了|先去忙|先去吃|先去预习|先去洗|去洗澡|去吃饭|去干饭|先炫|"
                r"先撤|拜拜|溜了|不打扰你|先忙你的|放过你)",
                tail_txt,
            )
        )
        was_hot_before_silence = (hot_streak_turns >= 3) and not ended_with_parting
        avg_reply_s = round(sum(inter_gaps) / len(inter_gaps), 1) if inter_gaps else None

        if cadence.heat == "hot" or (was_hot_before_silence and silence_s <= 1800.0):
            avg_txt = f"，刚才平均回复间隔约 {int(round(avg_reply_s))} 秒" if avg_reply_s is not None else ""
            summary = f"热聊节奏（刚连续交替互动 {hot_streak_turns} 轮{avg_txt}）"
        elif cadence.heat == "warm":
            summary = f"温聊节奏（距上一条消息约 {max(1, int(round(silence_s / 60.0)))} 分钟）"
        else:
            mins = int(round(silence_s / 60.0))
            span = f"{mins / 60.0:.1f} 小时" if mins >= 90 else f"{mins} 分钟"
            summary = f"安静/间隔状态（距上一条消息约 {span}）"

        return {
            "heat": cadence.heat,
            "alternating_turns": cadence.alternating_turns,
            "hot_streak_turns": hot_streak_turns,
            "was_hot_before_silence": was_hot_before_silence,
            "gap_seconds": round(silence_s, 1),
            "avg_reply_seconds": avg_reply_s,
            "last_speaker": last_msg.speaker,
            "last_msg_id": int(last_msg.id or 0),
            "summary": summary,
        }

    # -------------------- Sensory Feed Rendering --------------------
    @staticmethod
    def _format_gap(prev_dt: datetime, cur_dt: datetime) -> str | None:
        delta_s = (cur_dt - prev_dt).total_seconds()
        if delta_s < 1800:  # < 30 min: continuous flow
            return None
        if delta_s < 3600:
            return f"—— 间隔约 {int(round(delta_s / 60))} 分钟 ——"
        hours = delta_s / 3600.0
        if hours < 24.0:
            return f"—— 间隔约 {hours:.0f} 小时 ——"
        days = hours / 24.0
        return f"—— 间隔约 {days:.1f} 天 ——"

    def render_sensory_feed(self, now: datetime, *, is_inbound: bool) -> str:
        """Render exact CST chat timeline with natural gap markers, Fuzzy-Trace folding & honest recall."""
        recent = self.store.recent_messages(24)
        if not is_inbound:
            raw_deferred = self.store.load_kv("pending_sensory_inbox")
            if isinstance(raw_deferred, list) and raw_deferred:
                deferred_ids = {
                    int(it["id"])
                    for it in raw_deferred
                    if isinstance(it, dict) and it.get("id") is not None
                }
                recent = [m for m in recent if m.id is None or m.id not in deferred_ids]
        now_local = now.astimezone(SHANGHAI_TZ)
        cp = self.config.counterpart_name
        if not recent:
            base = f"与{cp}的 QQ 私聊窗口：暂无历史记录（此处发出的 messages 仅发送给手机另一头的{cp}）。"
        else:
            from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
                detect_opener_and_phrase_lockin,
                leading_clean_segment,
            )

            # Segment own messages into distinct own turns (reset on user reply or >3m gap)
            turn_id_by_idx: dict[int, int] = {}
            turn_text_indices: dict[int, list[int]] = {}
            turn_openers: list[str] = []
            own_nonrecalled_texts: list[str] = []
            cur_turn = -1
            last_self_at: datetime | None = None
            for idx, m in enumerate(recent):
                if m.speaker != "self":
                    last_self_at = None
                    continue
                if last_self_at is None or (m.at - last_self_at).total_seconds() > 180.0:
                    cur_turn += 1
                    turn_text_indices[cur_turn] = []
                last_self_at = m.at
                turn_id_by_idx[idx] = cur_turn
                if m.modality == "text" and not m.recalled and m.text.strip():
                    turn_text_indices[cur_turn].append(idx)
                    own_nonrecalled_texts.append(m.text.strip())
            for tid in sorted(turn_text_indices):
                for midx in turn_text_indices[tid]:
                    if len(leading_clean_segment(recent[midx].text)) >= 2:
                        turn_openers.append(recent[midx].text)
                        break

            echo_report = detect_opener_and_phrase_lockin(turn_openers, own_nonrecalled_texts)
            text_turn_ids = [tid for tid in sorted(turn_text_indices) if turn_text_indices[tid]]
            keep_verbatim_turn_ids = (
                set(text_turn_ids[-echo_report.keep_verbatim_turns :])
                if echo_report.lockin_active
                else set(text_turn_ids)
            )
            # Precompute which older turns have at least one non-echoing text bubble
            turn_has_non_echo_text: dict[int, bool] = {}
            if echo_report.locked_opener:
                for tid, idxs in turn_text_indices.items():
                    turn_has_non_echo_text[tid] = any(
                        not leading_clean_segment(recent[i].text).startswith(echo_report.locked_opener)
                        for i in idxs
                    )

            lines: list[str] = [f"与{cp}的 QQ 私聊近期真实记录（北京时间，此处发出的 messages 仅发送给{cp}）："]
            prev_dt: datetime | None = None
            prev_speaker: str | None = None
            prev_self_norm_text: str = ""
            prev_self_text_at: datetime | None = None
            prev_line_was_old_self_recall: bool = False
            folded_echo_turns_emitted: set[int] = set()
            total = len(recent)
            msg_by_pid = {m.platform_msg_id: m for m in recent if m.platform_msg_id}
            for idx, m in enumerate(recent):
                local = m.at.astimezone(SHANGHAI_TZ)
                if m.speaker != "self":
                    prev_self_norm_text = ""
                    prev_self_text_at = None
                    prev_line_was_old_self_recall = False
                else:
                    tid = turn_id_by_idx.get(idx, -1)
                    # Collapse stale trailing own sticker lines outside the newest 6 messages
                    # when the same turn already has text (prevents sticker-spam few-shot pull).
                    if (
                        m.modality == "sticker"
                        and not m.recalled
                        and (total - idx) > 6
                        and bool(turn_text_indices.get(tid))
                    ):
                        continue
                    # Collapse exact consecutive duplicate own text bubbles within 3 min
                    if m.modality == "text" and not m.recalled:
                        norm_txt = m.text.strip().rstrip("。！？!?…~～ ")
                        if (
                            norm_txt
                            and norm_txt == prev_self_norm_text
                            and prev_self_text_at is not None
                            and (local - prev_self_text_at).total_seconds() <= 180.0
                        ):
                            continue

                who = "我" if m.speaker == "self" else self.config.counterpart_name
                body = m.text
                is_old_self_recall = False

                if m.recalled:
                    if m.speaker == "self":
                        is_echo_recall = bool(
                            echo_report.locked_opener
                            and leading_clean_segment(m.text).startswith(echo_report.locked_opener)
                        )
                        if (total - idx) <= 3 and m.modality == "text" and not is_echo_recall:
                            body = f"[撤回了自己刚发的一条消息：“{m.text}”]"
                        else:
                            if prev_line_was_old_self_recall:
                                continue
                            body = "[撤回了自己的一条旧消息]"
                            is_old_self_recall = True
                    else:
                        body = (
                            f"[撤回了一条消息，撤回前我刚瞥见是：“{m.text}”]"
                            if m.seen_before_recall
                            else "[撤回了一条消息，我没来得及看清内容]"
                        )
                elif m.speaker == "self" and m.modality == "photo":
                    # Fold own sent photos to a brief memory trace so lush photography prose in history
                    # doesn't act as an autoregressive few-shot magnet for consecutive `[拍照]` turns.
                    if (total - idx) > 6:
                        body = "（之前发过一张照片）"
                    else:
                        raw_p = re.sub(r"^\[发(?:来|了)一张(?:随手拍|照片)[：:]\s*|\]$", "", m.text or "").strip()
                        gist = (raw_p[:16] + "…") if len(raw_p) > 16 else raw_p
                        body = f"（发了张照片：{gist}）" if gist else "（发了张照片）"
                elif m.speaker == "self" and m.modality == "text":
                    tid = turn_id_by_idx.get(idx, -1)
                    # Physical Fuzzy-Trace working-memory attenuation when statistical self-echo
                    # lock-in is active: starve induction heads of older repeated openers while
                    # keeping 100% of user messages & non-echoing substantive replies intact.
                    if (
                        echo_report.locked_opener
                        and tid not in keep_verbatim_turn_ids
                        and leading_clean_segment(body).startswith(echo_report.locked_opener)
                    ):
                        if turn_has_non_echo_text.get(tid, False):
                            continue
                        if tid in folded_echo_turns_emitted:
                            continue
                        folded_echo_turns_emitted.add(tid)
                        body = "[此前已回复过一句（起手句式重复，原句已折叠）]"
                    elif (
                        echo_report.repetition.attenuation_active
                        and tid not in keep_verbatim_turn_ids
                        and len(body) > 32
                    ):
                        body = body[:28] + "…"
                    elif (total - idx) > 10 and len(body) > 48:
                        body = body[:44] + "…"

                if prev_dt is not None:
                    gap = self._format_gap(prev_dt, local)
                    if gap:
                        gap_hours = (local - prev_dt).total_seconds() / 3600.0
                        if gap_hours >= 2.0 and prev_speaker is not None:
                            if prev_speaker == "self" and m.speaker == "user":
                                gap = f"{gap}（上一句是我发的，此后{cp}新发消息）"
                            elif prev_speaker == "user" and m.speaker == "self":
                                gap = f"{gap}（上一句是{cp}发的，此后我新发消息）"
                            elif prev_speaker == "self" and m.speaker == "self":
                                gap = f"{gap}（上一句是我发的，期间无新消息，我又发了一条）"
                            elif prev_speaker == "user" and m.speaker == "user":
                                gap = f"{gap}（上一句是{cp}发的，期间无新消息，{cp}又发了一条）"
                        lines.append(gap)
                prev_dt = local
                prev_speaker = m.speaker
                prev_line_was_old_self_recall = is_old_self_recall
                if m.speaker == "self" and m.modality == "text" and not m.recalled:
                    prev_self_norm_text = m.text.strip().rstrip("。！？!?…~～ ")
                    prev_self_text_at = local
                stamp = local.strftime("%m-%d %H:%M")
                reply_hint = ""
                if m.reply_to_msg_id and not m.recalled:
                    ref = msg_by_pid.get(m.reply_to_msg_id)
                    if ref is not None and (not ref.recalled or ref.seen_before_recall):
                        snippet = ref.text[:28] + ("…" if len(ref.text) > 28 else "")
                        reply_hint = f"(回复「{snippet}」) "
                    else:
                        reply_hint = f"(回复#{m.reply_to_msg_id}) "
                lines.append(f"[{stamp}] {who}：{reply_hint}{body}")

            last_msg = recent[-1]
            tail_gap = self._format_gap(last_msg.at.astimezone(SHANGHAI_TZ), now_local)
            if tail_gap and not is_inbound:
                if last_msg.speaker == "self":
                    # Count distinct trailing unanswered self rounds (bubbles within 20m = 1 round)
                    last_user_dt: datetime | None = None
                    unanswered_rounds = 0
                    round_anchor: datetime | None = None
                    for m in reversed(recent):
                        if m.speaker == "user":
                            last_user_dt = m.at.astimezone(SHANGHAI_TZ)
                            break
                        m_at = m.at.astimezone(SHANGHAI_TZ)
                        if round_anchor is None or (round_anchor - m_at).total_seconds() > 1200.0:
                            unanswered_rounds += 1
                            round_anchor = m_at
                    if unanswered_rounds >= 2:
                        since_txt = ""
                        if last_user_dt is not None:
                            since_h = max(0.0, (now_local - last_user_dt).total_seconds() / 3600.0)
                            since_span = f"{since_h / 24.0:.1f} 天" if since_h >= 24.0 else f"{since_h:.0f} 小时"
                            since_txt = f"自{cp}上次回复已过去约 {since_span}，"
                        lines.append(
                            f"{tail_gap}（截至此刻 {now_local.strftime('%H:%M')}，{since_txt}"
                            f"期间我已连续发了 {unanswered_rounds} 轮消息，{cp}尚未回复）"
                        )
                    else:
                        lines.append(
                            f"{tail_gap}（截至此刻 {now_local.strftime('%H:%M')}，上一条是我发的，之后无新消息）"
                        )
                else:
                    lines.append(
                        f"{tail_gap}（截至此刻 {now_local.strftime('%H:%M')}，上一条是{cp}发的，之后无新消息）"
                    )
            base = "\n".join(lines)

        extras: list[str] = []
        copresence = self.active_shared_copresence(now_local)
        if copresence:
            extras.append(f"当前共同看着的内容：{copresence}")

        pending_cb = [w for w in self.store.pending_wakes() if w.kind == "come_back"]
        if pending_cb:
            cb_parts = [
                f"{w.due_at.astimezone(SHANGHAI_TZ).strftime('%H:%M')}（{w.note}）"
                for w in pending_cb[:3]
            ]
            extras.append("此前记着待会儿补聊的念头：" + "；".join(cb_parts))

        if extras:
            return base + "\n\n" + "\n".join(extras)
        return base

    # -------------------- Action Delivery --------------------
    def _resolve_reply_target_platform_id(self, snippet: str | None) -> str:
        """Resolve a quoted text snippet against recent visible numeric OneBot message IDs."""
        raw = str(snippet or "").strip().strip("「」『』“”\"' ")
        norm_q = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", raw)
        if len(norm_q) < 2:
            return ""
        recent = self.store.recent_messages(limit=24)
        candidates = [
            m
            for m in reversed(recent)
            if m.platform_msg_id
            and bool(re.fullmatch(r"-?\d+", str(m.platform_msg_id).strip()))
            and m.modality != "poke"
            and not m.recalled
            and (m.text or "").strip()
        ]
        if not candidates:
            return ""
        # Prefer counterpart messages first, then own messages
        ordered = [m for m in candidates if m.speaker == "user"] + [
            m for m in candidates if m.speaker != "user"
        ]
        # Pass 1: exact normalized match first (prevents short `"哈哈"` mis-matching `"哈哈镜"`!)
        for m in ordered:
            norm_m = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", m.text or "")
            if norm_q == norm_m:
                return str(m.platform_msg_id)
        # Pass 2: clean substring match
        for m in ordered:
            m_txt = (m.text or "").strip()
            norm_m = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", m_txt)
            if raw in m_txt or norm_q in norm_m:
                return str(m.platform_msg_id)
        # Pass 3: symmetric Dice bigram similarity (prevents tiny 3-char messages hijacking long targets!)
        q_bi = {norm_q[i : i + 2] for i in range(len(norm_q) - 1)}
        best_pid = ""
        best_score = 0.0
        for m in ordered:
            norm_m = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", m.text or "")
            if len(norm_m) < 2:
                continue
            m_bi = {norm_m[i : i + 2] for i in range(len(norm_m) - 1)}
            shared = len(q_bi & m_bi)
            dice = (2.0 * shared) / max(1, len(q_bi) + len(m_bi))
            if shared >= 2 and dice >= 0.45 and dice > best_score:
                best_score = dice
                best_pid = str(m.platform_msg_id)
        return best_pid

    async def deliver_action(
        self,
        action: MindAction,
        *,
        now: datetime,
        reply_to_platform_id: str = "",
        latest_user_attachment: str = "",
        embodied: EmbodiedState | None = None,
        should_preempt: Callable[[], bool] | None = None,
        energy_level_override: float | None = None,
    ) -> list[str]:
        """Deliver a MindAction via OneBot/NapCat, persisting outbound state cleanly."""
        delivered: list[str] = []
        now_local = now.astimezone(SHANGHAI_TZ)
        target = self._build_reply_target()
        preempted = False

        def _is_preempted() -> bool:
            return bool(should_preempt is not None and should_preempt())

        if _is_preempted():
            return delivered

        # 1. Collect user sticker if she chose to save it
        if action.collect_sticker_note and action.collect_sticker_note.strip() and latest_user_attachment:
            try:
                entry = self.media.collect_user_sticker(
                    source_ref=latest_user_attachment,
                    note=action.collect_sticker_note.strip(),
                    data_url=latest_user_attachment if latest_user_attachment.startswith("data:image/") else None,
                    now=now_local,
                )
                if entry is not None:
                    delivered.append(f"collect_sticker:{entry.option_id}")
            except Exception as exc:
                logger.warning("Failed collecting user sticker: %s", exc)

        # 2. Emoji reaction (non-blocking; retcode==0 / status=="ok" counts as delivered)
        delivered_react_emoji = ""
        if action.react_emoji and reply_to_platform_id:
            emoji_id = _resolve_reaction_emoji_id(action.react_emoji)
            if emoji_id:
                try:
                    resp = await target.react_with_emoji(reply_to_platform_id, emoji_id)
                    if _onebot_resp_ok(resp):
                        delivered.append(f"react:{emoji_id}")
                        delivered_react_emoji = str(action.react_emoji).strip()
                except Exception as exc:
                    logger.warning("Emoji reaction failed (non-blocking): %s", exc)

        # 3. Recall own last message (strictly honoring QQ's real physical 120s platform window)
        if action.recall_own_last:
            own_recent = self.store.recent_own_messages(3)
            candidate = next(
                (m for m in reversed(own_recent) if not m.recalled and m.platform_msg_id),
                None,
            )
            if candidate is not None:
                elapsed = (now_local - candidate.at.astimezone(SHANGHAI_TZ)).total_seconds()
                if 0.0 <= elapsed <= _QQ_RECALL_WINDOW_SECONDS:
                    try:
                        resp = await target.delete_msg(candidate.platform_msg_id)
                        if _onebot_resp_ok(resp):
                            self.store.mark_message_recalled(
                                candidate.platform_msg_id,
                                seen_before_recall=True,
                            )
                            delivered.append(f"recall:{candidate.platform_msg_id}")
                    except Exception as exc:
                        logger.warning("Recall own last message failed: %s", exc)
                else:
                    logger.info(
                        "Skipping recall_own_last for msg %s: elapsed %.1fs exceeds QQ 120s window",
                        candidate.platform_msg_id,
                        elapsed,
                    )

        # 4. Private poke
        if action.poke:
            try:
                resp = await target.send_poke()
                if _onebot_resp_ok(resp):
                    self.store.add_message(
                        ChatMessage(
                            id=None,
                            speaker="self",
                            text="[戳了戳对方]",
                            at=now_local,
                            modality="poke",
                        )
                    )
                    delivered.append("poke")
            except Exception as exc:
                logger.warning("send_poke failed: %s", exc)

        # 5. Text bubbles with factual BV-URL grounding guard, realistic pacing, & 90s exact-duplicate guard
        # Only anchor emit_at to live clock when `now_local` is within 120s of the active clock
        # (prevents simulated/backfilled clocks from time-traveling outbound timestamps into the future!).
        live_now = self._clock.now()
        is_live_clock = self.pacing_enabled and abs((live_now - now_local).total_seconds()) <= 120.0
        emit_at = max(now_local, live_now) if is_live_clock else now_local
        raw_clean = [str(m).strip() for m in (action.messages or []) if str(m).strip()]
        # Factual transport guard: prevent sending fabricated placeholder Bilibili BV URLs
        # (e.g. classic LLM hallucination BV1xx411c7mR) that never appeared in any grounded source.
        if any(_BILIBILI_BV_RE.search(b) for b in raw_clean):
            grounded_bvids: set[str] = set()
            feed_raw = self.store.load_kv("passive_feed")
            if isinstance(feed_raw, list):
                for item in feed_raw:
                    grounded_bvids.update(_BILIBILI_BV_RE.findall(str(item)))
            for ev in self.store.recent_world_events(limit=24):
                grounded_bvids.update(_BILIBILI_BV_RE.findall(ev.summary or ""))
            for msg in self.store.recent_messages(limit=30):
                grounded_bvids.update(_BILIBILI_BV_RE.findall(msg.text or ""))
            sanitized_clean: list[str] = []
            for bubble in raw_clean:
                found_bvs = _BILIBILI_BV_RE.findall(bubble)
                if found_bvs and any(bv not in grounded_bvids for bv in found_bvs):
                    cleaned_b = bubble
                    for bv in found_bvs:
                        if bv not in grounded_bvids:
                            logger.warning("Stripped ungrounded/fabricated Bilibili BV link: %s", bv)
                            cleaned_b = re.sub(
                                rf"https?://(?:www\.|m\.)?bilibili\.com/video/{re.escape(bv)}[^\s]*|{re.escape(bv)}",
                                "",
                                cleaned_b,
                                flags=re.I,
                            )
                    cleaned_b = cleaned_b.strip()
                    if cleaned_b:
                        sanitized_clean.append(cleaned_b)
                else:
                    sanitized_clean.append(bubble)
            clean_messages = sanitized_clean
        else:
            clean_messages = raw_clean
        if clean_messages and not action.recall_own_last:
            recent_own = self.store.recent_own_messages(6)
            recent_norm = {
                re.sub(r"[。！？!?~～…\.,\s]+$", "", m.text.strip())
                for m in recent_own
                if not m.recalled
                and m.modality == "text"
                and abs((emit_at - m.at.astimezone(SHANGHAI_TZ)).total_seconds()) <= 90.0
            }
            recent_norm.discard("")
            if recent_norm:
                deduped_msgs: list[str] = []
                for bubble in clean_messages:
                    norm_b = re.sub(r"[。！？!?~～…\.,\s]+$", "", bubble)
                    if norm_b and norm_b in recent_norm:
                        logger.info("Suppressed duplicate bubble within 90s window: %r", bubble[:40])
                        continue
                    deduped_msgs.append(bubble)
                clean_messages = deduped_msgs

        self.last_bubble_cadence = "conversational"
        quote_pid = self._resolve_reply_target_platform_id(getattr(action, "reply_to_snippet", None))
        quote_idx = max(
            0,
            min(
                max(0, len(clean_messages) - 1),
                int(getattr(action, "reply_to_bubble_index", 0) or 0),
            ),
        )
        outbound_row_persisted = False
        try:
            if clean_messages:
                if len(clean_messages) > 1:
                    eff_energy = (
                        float(energy_level_override)
                        if energy_level_override is not None
                        else (float(getattr(embodied, "energy_level", 0.78)) if embodied is not None else 0.78)
                    )
                    cadence_profile, raw_delays = _compute_bubble_cadence_delays(
                        clean_messages,
                        plan_id=f"{now_local.isoformat()}:{len(clean_messages)}",
                        energy_level=eff_energy,
                    )
                    self.last_bubble_cadence = cadence_profile
                    delays = raw_delays if self.pacing_enabled else [0.0] * len(clean_messages)
                else:
                    delays = [0.0] * len(clean_messages)

                for idx, bubble in enumerate(clean_messages):
                    if _is_preempted():
                        preempted = True
                        logger.info("Mid-burst preemption before bubble #%d; stopping stale bubbles", idx)
                        break
                    delay = delays[idx]
                    if delay > 0:
                        await asyncio.sleep(delay)
                        emit_at = (
                            max(emit_at + timedelta(seconds=delay), self._clock.now())
                            if is_live_clock
                            else emit_at + timedelta(seconds=delay)
                        )
                        if _is_preempted():
                            preempted = True
                            logger.info("Mid-burst preemption after pacing wait before bubble #%d", idx)
                            break
                    elif idx > 0:
                        emit_at = emit_at + timedelta(milliseconds=100)
                    try:
                        use_quote = quote_pid if (idx == quote_idx and quote_pid) else ""
                        if use_quote:
                            try:
                                resp = await target.reply(content=bubble, reply_to_msg_id=use_quote)
                                if isinstance(resp, dict) and resp and not _onebot_resp_ok(resp):
                                    logger.warning("Quoted reply rejected for %s; falling back to plain reply", use_quote)
                                    use_quote = ""
                                    resp = await target.reply(content=bubble)
                            except TypeError:
                                use_quote = ""
                                resp = await target.reply(content=bubble)
                        else:
                            resp = await target.reply(content=bubble)
                        platform_id = _extract_platform_msg_id(resp)
                        if is_live_clock:
                            emit_at = max(emit_at, self._clock.now())
                        self.store.add_message(
                            ChatMessage(
                                id=None,
                                speaker="self",
                                text=bubble,
                                at=emit_at,
                                modality="text",
                                platform_msg_id=platform_id,
                                reply_to_msg_id=use_quote,
                            )
                        )
                        outbound_row_persisted = True
                        delivered.append(f"message:{platform_id or idx}:{bubble[:32]}")
                    except Exception as exc:
                        logger.warning("Failed sending QQ bubble #%d: %s", idx, exc)

            if preempted or _is_preempted():
                # Counterpart interjected mid-delivery: drop trailing sticker/voice/photo/followups cleanly
                return delivered

            # 6. Sticker (meme vault image or qq-face:N; monotonic timestamp strictly AFTER text bubbles)
            if action.sticker and str(action.sticker).strip():
                if clean_messages:
                    if self.pacing_enabled:
                        await asyncio.sleep(0.55)
                        if _is_preempted():
                            return delivered
                        emit_at = (
                            max(emit_at + timedelta(milliseconds=550), self._clock.now())
                            if is_live_clock
                            else emit_at + timedelta(milliseconds=550)
                        )
                    else:
                        emit_at = emit_at + timedelta(milliseconds=500)
                raw_sticker = str(action.sticker).strip()
                if raw_sticker.lower().startswith("qq-face:"):
                    face_id = raw_sticker.split(":", 1)[1].strip()
                    if face_id.isdigit():
                        try:
                            resp = await target.send_face(face_id)
                            if _onebot_resp_ok(resp):
                                platform_id = _extract_platform_msg_id(resp)
                                self.store.add_message(
                                    ChatMessage(
                                        id=None,
                                        speaker="self",
                                        text=f"[QQ表情:qq-face:{face_id}]",
                                        at=emit_at,
                                        modality="sticker",
                                        platform_msg_id=platform_id,
                                    )
                                )
                                outbound_row_persisted = True
                                delivered.append(f"sticker:qq-face:{face_id}")
                        except Exception as exc:
                            logger.warning("send_face failed for %s: %s", raw_sticker, exc)
                else:
                    resolved = self.media.resolve_sticker_entry(raw_sticker)
                    if resolved is not None:
                        option_id, sticker_path = resolved
                        try:
                            resp = await target.send_image(sticker_path)
                            if _onebot_resp_ok(resp):
                                self.media.mark_sticker_used(option_id)
                                platform_id = _extract_platform_msg_id(resp)
                                self.store.add_message(
                                    ChatMessage(
                                        id=None,
                                        speaker="self",
                                        text=f"[表情包:{option_id}]",
                                        at=emit_at,
                                        modality="sticker",
                                        platform_msg_id=platform_id,
                                    )
                                )
                                outbound_row_persisted = True
                                delivered.append(f"sticker:{option_id}")
                        except Exception as exc:
                            logger.warning("send_image failed for sticker %s: %s", option_id, exc)
                    else:
                        logger.warning("Sticker %r could not be resolved in sticker vault", raw_sticker)

            # 7. Voice note (Doubao Seed-ICL 2.0 via MediaPlugin; never silent corruption)
            if action.voice_text and str(action.voice_text).strip():
                spoken = str(action.voice_text).strip()
                audio_bytes = await self.media.synthesize_voice(spoken)
                if audio_bytes:
                    try:
                        resp = await target.send_voice(audio_bytes)
                        if _onebot_resp_ok(resp):
                            platform_id = _extract_platform_msg_id(resp)
                            emit_at = (
                                max(emit_at + timedelta(milliseconds=200), self._clock.now())
                                if is_live_clock
                                else emit_at + timedelta(milliseconds=200)
                            )
                            self.store.add_message(
                                ChatMessage(
                                    id=None,
                                    speaker="self",
                                    text=f"[语音] {spoken}",
                                    at=emit_at,
                                    modality="voice",
                                    platform_msg_id=platform_id,
                                )
                            )
                            outbound_row_persisted = True
                            delivered.append(f"voice:{platform_id or 'ok'}")
                        else:
                            logger.warning("OneBot send_voice returned failure: %s", resp)
                    except Exception as exc:
                        logger.warning("OneBot send_voice raised error: %s", exc)
                else:
                    logger.warning("Voice delivery skipped cleanly because Doubao TTS failed for %r", spoken[:40])

            # 8. Living photo rendering -> send_image
            if action.photo_scene and str(action.photo_scene).strip():
                scene = str(action.photo_scene).strip()
                emb = embodied
                if emb is None:
                    raw_emb = self.store.load_kv("embodied_state")
                    emb = EmbodiedState.from_dict(raw_emb) if isinstance(raw_emb, dict) else EmbodiedState()
                photo_path = await self.media.render_living_photo(
                    scene,
                    appearance=emb.appearance,
                    weather=emb.weather,
                    co_presence=emb.co_presence,
                    now=emit_at,
                )
                if photo_path is not None and photo_path.is_file():
                    try:
                        resp = await target.send_image(photo_path)
                        if _onebot_resp_ok(resp):
                            platform_id = _extract_platform_msg_id(resp)
                            emit_at = (
                                max(emit_at + timedelta(milliseconds=200), self._clock.now())
                                if is_live_clock
                                else emit_at + timedelta(milliseconds=200)
                            )
                            self.store.add_message(
                                ChatMessage(
                                    id=None,
                                    speaker="self",
                                    text=f"[发了一张照片：{scene[:60]}]",
                                    at=emit_at,
                                    modality="photo",
                                    platform_msg_id=platform_id,
                                    attachments=[{"kind": "photo", "path": str(photo_path)}],
                                )
                            )
                            outbound_row_persisted = True
                            delivered.append(f"photo:{photo_path.name}")
                    except Exception as exc:
                        logger.warning("OneBot send_image failed for living photo %s: %s", photo_path, exc)
        finally:
            if delivered_react_emoji and not outbound_row_persisted:
                self.store.add_message(
                    ChatMessage(
                        id=None,
                        speaker="self",
                        text=f"[贴表情:{delivered_react_emoji}]",
                        at=now_local,
                        modality="react",
                        reply_to_msg_id=reply_to_platform_id,
                    )
                )

        # 9. Deferred come_back wake
        if action.come_back_minutes is not None:
            try:
                mins = int(action.come_back_minutes)
            except (TypeError, ValueError):
                mins = 0
            if mins > 0:
                clamped_mins = max(1, min(1440, mins))
                note = (action.come_back_note or action.inner_thought[:120] or "待会儿回来接着聊").strip()
                wake = ScheduledWake(
                    wake_id=f"cb-{uuid4().hex[:10]}",
                    kind="come_back",
                    due_at=now_local + timedelta(minutes=clamped_mins),
                    note=note,
                    messages=[],
                    created_after_msg_id=self.store.latest_message_id(),
                    status="pending",
                )
                self.store.schedule_wake(wake)
                delivered.append(f"come_back:{clamped_mins}m")

        # 10. Short 10-45s micro_followup wake
        if action.micro_followup and str(action.micro_followup).strip():
            followup_text = str(action.micro_followup).strip()
            raw_secs = action.micro_followup_seconds if action.micro_followup_seconds is not None else 22
            try:
                clamped_secs = max(10, min(45, int(raw_secs)))
            except (TypeError, ValueError):
                clamped_secs = 22
            wake = ScheduledWake(
                wake_id=f"mf-{uuid4().hex[:10]}",
                kind="micro_followup",
                due_at=now_local + timedelta(seconds=clamped_secs),
                note="micro_followup",
                messages=[followup_text],
                created_after_msg_id=self.store.latest_message_id(),
                status="pending",
            )
            self.store.schedule_wake(wake)
            delivered.append(f"micro_followup:{clamped_secs}s")

        # 11. Optional 25-110s post-send self-expression aftermath (strictly inside QQ 120s recall window)
        if action.aftermath_seconds is not None and any(
            item.startswith(("message:", "voice:", "photo:")) for item in delivered
        ):
            try:
                clamped_aft = max(25, min(110, int(action.aftermath_seconds)))
            except (TypeError, ValueError):
                clamped_aft = 55
            last_text = clean_messages[-1] if clean_messages else (action.voice_text or action.photo_scene or "")
            wake = ScheduledWake(
                wake_id=f"aft-{uuid4().hex[:10]}",
                kind="aftermath",
                due_at=now_local + timedelta(seconds=clamped_aft),
                note=str(last_text).strip()[:80],
                messages=[],
                created_after_msg_id=self.store.latest_message_id(),
                status="pending",
            )
            self.store.schedule_wake(wake)
            delivered.append(f"aftermath:{clamped_aft}s")

        # 12. Short-horizon consciousness continuation (`short_continue`, 8-30s real 2nd KV-cached wake!)
        # Transport anti-flood invariant: never queue an automated continuation wakeup right behind an
        # already-multi-bubble (>=3) reply burst!
        cont_secs = getattr(action, "continue_seconds", None)
        if (
            cont_secs is not None
            and len(clean_messages) <= 2
            and any(
                item.startswith(("message:", "sticker:", "voice:", "photo:", "react:", "poke"))
                for item in delivered
            )
        ):
            try:
                clamped_cont = max(8, min(30, int(cont_secs)))
            except (TypeError, ValueError):
                clamped_cont = 12
            cont_note = str(
                getattr(action, "continue_note", None)
                or (clean_messages[-1] if clean_messages else "")
                or action.inner_thought[:80]
                or "顺着刚才那句接着说"
            ).strip()[:100]
            cont_base_at = emit_at if emit_at >= now_local else now_local
            wake = ScheduledWake(
                wake_id=f"cont-{uuid4().hex[:10]}",
                kind="short_continue",
                due_at=cont_base_at + timedelta(seconds=clamped_cont),
                note=cont_note,
                messages=[],
                created_after_msg_id=self.store.latest_message_id(),
                status="pending",
            )
            self.store.schedule_wake(wake)
            delivered.append(f"short_continue:{clamped_cont}s")

        return delivered
