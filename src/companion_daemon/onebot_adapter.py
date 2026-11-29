from __future__ import annotations
import base64
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import httpx
from companion_daemon.models import IncomingMessage, MessageAttachment
logger = logging.getLogger(__name__)
_BILIBILI_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?bilibili\.com/video/(BV1[A-Za-z0-9]{9})(?:[/?#][^\s\u4e00-\u9fff，。！？；：”’）\]》]*)?",
    re.IGNORECASE,
)
_STANDALONE_BV_RE = re.compile(r"(?<![A-Za-z0-9])(BV1[A-Za-z0-9]{9})(?![A-Za-z0-9])")
_BILIBILI_META_CACHE: dict[str, tuple[str, str, str]] = {}
_RECENT_MINIAPP_SENT: dict[tuple[str, str], float] = {}
def _extract_bilibili_bvid_and_clean_text(text: str) -> tuple[str | None, str]:
    if not text:
        return None, text
    url_match = _BILIBILI_URL_RE.search(text)
    if url_match is not None:
        bvid = url_match.group(1)
        cleaned = _BILIBILI_URL_RE.sub("", text)
        cleaned = re.sub(
            rf"[（(]?\s*{re.escape(bvid)}\s*[)）]?",
            "",
            cleaned,
        )
        cleaned = re.sub(r"(?:链接|网址|地址|指路)\s*[：:]\s*$", "", cleaned.strip())
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" \t\n，,：:；;-—")
        return bvid, cleaned
    bv_match = _STANDALONE_BV_RE.search(text)
    if bv_match is not None:
        bvid = bv_match.group(1)
        cleaned = _STANDALONE_BV_RE.sub("", text)
        cleaned = re.sub(r"[（(]\s*[)）]", "", cleaned)
        cleaned = re.sub(r"(?:BV号|链接|指路)\s*[：:]\s*$", "", cleaned.strip())
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" \t\n，,：:；;-—")
        return bvid, cleaned
    return None, text
async def _fetch_bilibili_card_meta(bvid: str) -> tuple[str, str, str]:
    cached = _BILIBILI_META_CACHE.get(bvid)
    if cached is not None:
        return cached
    default_pic = "https://i0.hdslb.com/bfs/app/8920e6741fc2808cce5b81bc27abdbda291655d3.png"
    try:
        async with httpx.AsyncClient(
            timeout=3.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                "Referer": "https://www.bilibili.com/",
            },
        ) as client:
            resp = await client.get(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bvid},
            )
            data = resp.json().get("data") if resp.status_code == 200 else None
            if isinstance(data, dict):
                title = str(data.get("title") or "").strip() or f"哔哩哔哩视频 {bvid}"
                owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
                owner_name = str(owner.get("name") or "").strip()
                pic = str(data.get("pic") or "").strip() or default_pic
                if pic.startswith("http://"):
                    pic = "https://" + pic.removeprefix("http://")
                result = (title, owner_name, pic)
                _BILIBILI_META_CACHE[bvid] = result
                return result
    except Exception:
        pass
    return (f"哔哩哔哩视频 {bvid}", "", default_pic)
def _ensure_clickable_bilibili_url(text: str, bvid: str) -> str:
    if _BILIBILI_URL_RE.search(text) is not None:
        return text
    canonical_url = f"https://www.bilibili.com/video/{bvid}"
    return _STANDALONE_BV_RE.sub(canonical_url, text, count=1)
_LEADING_CQ_REPLY_RE = re.compile(
    r"^\s*\[CQ:reply,id=(?:qq-message:)?([^\],]+)\]\s*(.+)\Z",
    re.DOTALL,
)
_INLINE_QQ_FACE_NAME_TO_ID: dict[str, str] = {
    "doge": "179",
    "狗头": "179",
    "撇嘴": "5",
    "害羞": "6",
    "偷笑": "13",
    "微笑": "14",
    "可爱": "21",
    "疑问": "32",
    "爱心": "66",
    "赞": "76",
}
_INLINE_QQ_FACE_RE = re.compile(
    r"\[(?:qq-face:(\d{1,4})|CQ:face,id=(\d{1,4})|("
    + "|".join(re.escape(name) for name in _INLINE_QQ_FACE_NAME_TO_ID)
    + r"))\]",
    re.IGNORECASE,
)
def _split_inline_qq_face_segments(text: str) -> list[dict[str, Any]] | None:
    if not text or _INLINE_QQ_FACE_RE.search(text) is None:
        return None
    segments: list[dict[str, Any]] = []
    cursor = 0
    for m in _INLINE_QQ_FACE_RE.finditer(text):
        if m.start() > cursor:
            chunk = text[cursor : m.start()]
            if chunk:
                segments.append({"type": "text", "data": {"text": chunk}})
        face_id = (
            m.group(1)
            if m.group(1) is not None
            else m.group(2)
            if m.group(2) is not None
            else _INLINE_QQ_FACE_NAME_TO_ID.get((m.group(3) or "").lower())
        )
        if face_id is not None:
            segments.append({"type": "face", "data": {"id": face_id}})
        cursor = m.end()
    if cursor < len(text):
        tail = text[cursor:]
        if tail:
            segments.append({"type": "text", "data": {"text": tail}})
    return segments or None
def _normalize_outbound_onebot_message(
    message: str | list[dict[str, Any]],
) -> str | list[dict[str, Any]]:
    if not isinstance(message, str):
        return message
    match = _LEADING_CQ_REPLY_RE.match(message)
    if match is None:
        face_segments = _split_inline_qq_face_segments(message)
        return face_segments if face_segments is not None else message
    reply_id = match.group(1).strip()
    remainder = match.group(2).strip()
    if not reply_id or not remainder:
        return message
    face_segments = _split_inline_qq_face_segments(remainder)
    if face_segments is not None:
        return [{"type": "reply", "data": {"id": reply_id}}, *face_segments]
    return [
        {"type": "reply", "data": {"id": reply_id}},
        {"type": "text", "data": {"text": remainder}},
    ]
def _extract_signed_ark_json(response: dict[str, Any] | None) -> str | None:
    if not isinstance(response, dict):
        return None
    status = str(response.get("status") or "").lower()
    retcode = response.get("retcode")
    if status == "failed" or (retcode is not None and int(str(retcode)) != 0):
        return None
    data = response.get("data")
    raw_ark: str | None = None
    if isinstance(data, str) and data.strip():
        raw_ark = data.strip()
    elif isinstance(data, dict):
        nested = data.get("ark") or data.get("data")
        if isinstance(nested, str) and nested.strip():
            raw_ark = nested.strip()
        elif isinstance(nested, dict):
            raw_ark = json.dumps(nested, ensure_ascii=False)
        elif "app" in data and "meta" in data:
            raw_ark = json.dumps(data, ensure_ascii=False)
    if not raw_ark:
        return None
    try:
        parsed = json.loads(raw_ark)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    config = parsed.get("config")
    token = config.get("token") if isinstance(config, dict) else None
    if not isinstance(token, str) or not token.strip():
        return None
    return raw_ark
@dataclass
class OneBotReplyTarget:
    api_url: str
    user_id: int | None = None
    group_id: int | None = None
    access_token: str | None = None
    async def _request_signed_bilibili_miniapp_ark(self, bvid: str) -> str | None:
        title, owner_name, pic_url = await _fetch_bilibili_card_meta(bvid)
        card_title = f"{title} · UP主：{owner_name}" if owner_name else title
        canonical_url = f"https://www.bilibili.com/video/{bvid}"
        endpoint = f"{self.api_url.rstrip('/')}/get_mini_app_ark"
        resp = await _post(
            endpoint,
            {
                "type": "bili",
                "title": card_title[:120],
                "desc": (owner_name or title)[:120],
                "picUrl": pic_url,
                "jumpUrl": f"pages/video/video?bvid={bvid}",
                "webUrl": canonical_url,
            },
            self.access_token,
        )
        return _extract_signed_ark_json(resp)
    async def reply(self, **kwargs: object) -> dict[str, Any]:
        content = str(kwargs.get("content", ""))
        reply_to_msg_id = str(kwargs.get("reply_to_msg_id") or "").strip()
        if not content:
            return {}
        from companion_daemon.world_v2.qq_voice import (
            clean_spoken_text_for_tts,
            extract_voice_tag_and_clean_text,
            synthesize_companion_voice_note,
        )
        is_voice, voice_cleaned = extract_voice_tag_and_clean_text(content)
        if is_voice and voice_cleaned:
            try:
                synthesized = await synthesize_companion_voice_note(voice_cleaned)
                if synthesized is not None and synthesized.audio_bytes:
                    voice_resp = await self.send_voice(synthesized.audio_bytes)
                    retcode = voice_resp.get("retcode") if isinstance(voice_resp, dict) else None
                    status = (
                        str(voice_resp.get("status") or "").lower()
                        if isinstance(voice_resp, dict)
                        else ""
                    )
                    if status != "failed" and (retcode is None or int(str(retcode)) == 0):
                        return voice_resp
            except Exception:
                logger.warning("voice_note_tts_or_send_failed", exc_info=True)
            content = clean_spoken_text_for_tts(voice_cleaned) or voice_cleaned
        bvid, cleaned_text = _extract_bilibili_bvid_and_clean_text(content)
        if bvid is not None:
            recipient_key = (str(self.user_id or self.group_id or ""), bvid)
            now_mono = time.monotonic()
            last_sent = _RECENT_MINIAPP_SENT.get(recipient_key)
            already_sent_recently = last_sent is not None and (now_mono - last_sent) < 600.0
            card_resp: dict[str, Any] | None = None
            if not already_sent_recently:
                try:
                    ark_json = await self._request_signed_bilibili_miniapp_ark(bvid)
                    if ark_json is not None:
                        card_resp = await self._send_message(
                            [{"type": "json", "data": {"data": ark_json}}]
                        )
                        retcode = card_resp.get("retcode") if isinstance(card_resp, dict) else None
                        status = str(card_resp.get("status") or "").lower() if isinstance(card_resp, dict) else ""
                        if status == "failed" or (retcode is not None and int(str(retcode)) != 0):
                            card_resp = None
                        else:
                            _RECENT_MINIAPP_SENT[recipient_key] = now_mono
                except Exception:
                    card_resp = None
            if card_resp is not None or already_sent_recently:
                if cleaned_text:
                    return await self._send_text_with_optional_reply(cleaned_text, reply_to_msg_id)
                if card_resp is not None:
                    return card_resp
            return await self._send_text_with_optional_reply(
                _ensure_clickable_bilibili_url(content, bvid), reply_to_msg_id
            )
        return await self._send_text_with_optional_reply(content, reply_to_msg_id)

    async def _send_text_with_optional_reply(
        self, text: str, reply_to_msg_id: str = ""
    ) -> dict[str, Any]:
        if reply_to_msg_id:
            face_segs = _split_inline_qq_face_segments(text)
            tail = face_segs if face_segs is not None else [{"type": "text", "data": {"text": text}}]
            return await self._send_message(
                [{"type": "reply", "data": {"id": reply_to_msg_id}}, *tail]
            )
        return await self._send_message(text)
    async def send_image(self, image_path: Path) -> dict[str, Any]:
        b64 = base64.b64encode(image_path.read_bytes()).decode()
        return await self._send_message([
            {"type": "image", "data": {"file": f"base64://{b64}"}}
        ])
    async def send_voice(self, audio_bytes: bytes) -> dict[str, Any]:
        if not audio_bytes:
            raise ValueError("OneBot send_voice requires non-empty audio bytes")
        b64 = base64.b64encode(audio_bytes).decode("ascii")
        return await self._send_message(
            [{"type": "record", "data": {"file": f"base64://{b64}"}}]
        )
    async def react_with_emoji(self, message_id: str, emoji_id: str) -> dict[str, Any]:
        if not message_id or not emoji_id:
            return {}
        endpoint = f"{self.api_url.rstrip('/')}/set_msg_emoji_like"
        payload: dict[str, Any] = {
            "message_id": message_id,
            "emoji_id": emoji_id,
            "set": True,
        }
        return await _post(endpoint, payload, self.access_token)
    async def send_face(self, face_id: str) -> dict[str, Any]:
        if not face_id or not face_id.isdigit():
            raise ValueError("OneBot face id must be numeric")
        return await self._send_message(
            [{"type": "face", "data": {"id": face_id}}]
        )
    async def get_msg(self, message_id: str) -> dict[str, Any]:
        if not message_id:
            raise ValueError("OneBot get_msg requires a message id")
        endpoint = f"{self.api_url.rstrip('/')}/get_msg"
        return await _post(endpoint, {"message_id": message_id}, self.access_token)
    async def delete_msg(self, message_id: str) -> dict[str, Any]:
        clean_id = str(message_id or "").strip()
        if not clean_id:
            raise ValueError("OneBot delete_msg requires a message id")
        endpoint = f"{self.api_url.rstrip('/')}/delete_msg"
        wire_id: int | str = int(clean_id) if clean_id.lstrip("-").isdigit() else clean_id
        return await _post(endpoint, {"message_id": wire_id}, self.access_token)
    async def send_poke(self) -> dict[str, Any]:
        if self.group_id is not None or self.user_id is None:
            raise ValueError("OneBot send_poke is configured only for private C2C recipients")
        base = self.api_url.rstrip("/")
        payload = {"user_id": self.user_id}
        first_http_err: httpx.HTTPStatusError | None = None
        for idx, endpoint in enumerate((f"{base}/friend_poke", f"{base}/send_poke")):
            try:
                resp = await _post(endpoint, payload, self.access_token)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {404, 405, 501} and idx == 0:
                    first_http_err = exc
                    continue
                raise
            status = str(resp.get("status") or "").strip().lower()
            retcode = resp.get("retcode")
            if idx == 0 and (status == "failed" or (retcode is not None and retcode != 0)):
                try:
                    return await _post(f"{base}/send_poke", payload, self.access_token)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in {404, 405, 501}:
                        return resp
                    raise
            return resp
        assert first_http_err is not None
        raise first_http_err
    async def set_input_status(self, *, event_type: int) -> dict[str, Any]:
        if self.user_id is None:
            raise ValueError("input status requires a private OneBot target")
        if event_type not in {0, 1}:
            raise ValueError("input status event type must be 0 or 1")
        endpoint = f"{self.api_url.rstrip('/')}/set_input_status"
        return await _post(
            endpoint,
            {"user_id": str(self.user_id), "event_type": event_type},
            self.access_token,
        )
    async def _send_message(self, message: str | list[dict[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {"message": _normalize_outbound_onebot_message(message)}
        if self.group_id:
            payload["group_id"] = self.group_id
            endpoint = f"{self.api_url.rstrip('/')}/send_group_msg"
        elif self.user_id:
            payload["user_id"] = self.user_id
            endpoint = f"{self.api_url.rstrip('/')}/send_private_msg"
        else:
            return {}
        return await _post(endpoint, payload, self.access_token)
async def get_onebot_friend_msg_history(
    api_url: str,
    *,
    user_id: str,
    count: int = 30,
    access_token: str | None = None,
) -> list[dict[str, Any]]:
    if not user_id:
        raise ValueError("friend message history requires a peer user id")
    if not 1 <= count <= 200:
        raise ValueError("friend message history count must be between 1 and 200")
    endpoint = f"{api_url.rstrip('/')}/get_friend_msg_history"
    response = await _post(
        endpoint,
        {"user_id": user_id, "message_seq": 0, "count": count, "reverseOrder": False},
        access_token,
    )
    data = response.get("data")
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return []
    return [item for item in messages if isinstance(item, dict)]
async def get_onebot_image(
    api_url: str,
    *,
    file: str,
    access_token: str | None = None,
) -> dict[str, Any]:
    if not file:
        raise ValueError("OneBot get_image requires the segment file identifier")
    endpoint = f"{api_url.rstrip('/')}/get_image"
    response = await _post(endpoint, {"file": file}, access_token)
    data = response.get("data")
    return data if isinstance(data, dict) else {}
async def get_onebot_record(
    api_url: str,
    *,
    file: str,
    out_format: str = "wav",
    access_token: str | None = None,
) -> dict[str, Any]:
    if not file:
        raise ValueError("OneBot get_record requires the segment file identifier")
    endpoint = f"{api_url.rstrip('/')}/get_record"
    response = await _post(
        endpoint,
        {"file": file, "out_format": out_format},
        access_token,
    )
    data = response.get("data")
    return data if isinstance(data, dict) else {}
async def get_onebot_forward_msg(
    api_url: str,
    *,
    message_id: str,
    access_token: str | None = None,
) -> dict[str, Any]:
    clean_id = str(message_id or "").strip()
    if not clean_id:
        raise ValueError("OneBot get_forward_msg requires the forward message id")
    endpoint = f"{api_url.rstrip('/')}/get_forward_msg"
    for payload in ({"id": clean_id}, {"message_id": clean_id}):
        try:
            response = await _post(endpoint, payload, access_token)
        except Exception:
            if payload == {"message_id": clean_id}:
                raise
            continue
        data = response.get("data")
        if isinstance(data, dict) and data:
            return data
        if isinstance(data, list) and data:
            return {"messages": data}
    return {}
async def get_onebot_file(
    api_url: str,
    *,
    file_id: str = "",
    file: str = "",
    access_token: str | None = None,
) -> dict[str, Any]:
    clean_file_id = str(file_id or "").strip()
    clean_file = str(file or "").strip()
    if not clean_file_id and not clean_file:
        raise ValueError("OneBot get_file requires file_id or file")
    endpoint = f"{api_url.rstrip('/')}/get_file"
    attempts: list[dict[str, Any]] = []
    if clean_file_id:
        attempts.append({"file_id": clean_file_id})
    if clean_file:
        attempts.append({"file": clean_file})
    for idx, payload in enumerate(attempts):
        try:
            response = await _post(endpoint, payload, access_token)
        except Exception:
            if idx == len(attempts) - 1:
                raise
            continue
        data = response.get("data")
        if isinstance(data, dict) and data:
            return data
    return {}
def event_token_is_valid(
    expected_token: str | None,
    *,
    authorization: str | None,
    x_signature: str | None,
) -> bool:
    if not expected_token:
        return True
    accepted_authorizations = {
        expected_token,
        f"Bearer {expected_token}",
        f"Token {expected_token}",
    }
    return authorization in accepted_authorizations or x_signature == expected_token
async def _post(url: str, payload: dict[str, Any], token: str | None) -> dict[str, Any]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
    return dict(resp.json())
