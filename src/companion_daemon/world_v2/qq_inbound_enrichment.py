"""Unified inbound private QQ enrichment for voice, forwards, videos, files, and Bilibili links.

Both the live OneBot webhook ingress (`qq_c2c_onebot_app.py`) and startup
history backfill (`qq_history_backfill.py`) call `enrich_inbound_qq_fragment`
so all private-chat interaction modalities are expanded deterministically before
debounced batching, without duplicating code or fabricating unread content.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import hashlib
import io
import json
import logging
from pathlib import Path
import re
from typing import Any, Awaitable, Callable, Mapping
import xml.etree.ElementTree as ET
import zipfile

import httpx

from companion_daemon.config import Settings, get_settings
from companion_daemon.onebot_adapter import get_onebot_file, get_onebot_forward_msg

from .external_world_perception.bilibili import enrich_qq_fragment_with_bilibili_video
from .qq_ingress_policy import format_onebot_segments_summary, onebot_attachment_ref
from .qq_voice import enrich_qq_fragment_with_voice_message
from .video_understanding import (
    analyze_video_clip_with_omni,
    analyze_visual_data_urls_with_vision,
    extract_video_storyboard_sync,
    remux_or_transcode_video_clip_sync,
)

_LOG = logging.getLogger(__name__)

_FORWARD_MAX_DEPTH = 2
_FORWARD_MAX_MESSAGES = 18
_FORWARD_MAX_CHARS = 1200
_VIDEO_DOWNLOAD_MAX_BYTES = 24 * 1024 * 1024
_FILE_DOWNLOAD_MAX_BYTES = 8 * 1024 * 1024
_TEXT_FILE_EXTENSIONS = frozenset(
    {
        ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".tsx", ".jsx",
        ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".toml", ".ini",
        ".cfg", ".conf", ".log", ".sh", ".zsh", ".sql", ".html", ".htm",
        ".xml", ".css", ".java", ".c", ".cpp", ".h", ".hpp", ".go", ".rs",
        ".rb", ".php", ".env",
    }
)
_IMAGE_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}
_INBOUND_VIDEO_CACHE_DIR = Path("data/attachments/qq-inbound-video")
_INBOUND_FILE_CACHE_DIR = Path("data/attachments/qq-inbound-file")


def _extract_segments_by_type(
    raw_event: Mapping[str, Any] | None, target_type: str
) -> list[dict[str, Any]]:
    if not isinstance(raw_event, Mapping):
        return []
    segments = raw_event.get("message")
    if not isinstance(segments, list):
        return []
    found: list[dict[str, Any]] = []
    for seg in segments:
        if isinstance(seg, Mapping) and str(seg.get("type") or "") == target_type:
            data = seg.get("data")
            found.append(dict(data) if isinstance(data, Mapping) else {})
    return found


def _append_fragment_text(fragment: Any, addition: str) -> Any:
    clean_add = addition.strip()
    if not clean_add:
        return fragment
    existing = getattr(fragment, "text", None)
    if isinstance(existing, str) and existing.strip():
        combined = f"{existing}\n{clean_add}"[:12_000]
    else:
        combined = clean_add[:12_000]
    shape = getattr(fragment, "content_shape", "text")
    new_shape = "mixed" if shape == "attachment" else shape
    return replace(fragment, text=combined, content_shape=new_shape)


def _format_size_human(size_bytes: int | None) -> str:
    if size_bytes is None or size_bytes <= 0:
        return "大小未知"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _parse_int_size(value: object) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _cq_string_to_readable(raw_text: str) -> str:
    # Strip verbose CQ parameter tails inside nested string forward nodes cleanly.
    def _replace_cq(match: re.Match[str]) -> str:
        cq_type = match.group(1).lower()
        mapping = {
            "image": "[图片]",
            "record": "[语音]",
            "video": "[短视频]",
            "file": "[文件]",
            "face": "[表情]",
            "mface": "[表情包]",
            "forward": "[合并转发]",
        }
        return mapping.get(cq_type, f"[{cq_type}]")

    return re.sub(r"\[CQ:([a-zA-Z0-9_]+)(?:,[^\]]*)?\]", _replace_cq, raw_text).strip()


async def _expand_forward_bundle(
    *,
    forward_id: str,
    api_url: str,
    access_token: str | None,
    forward_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None,
    depth: int = 0,
) -> list[str]:
    if not forward_id or depth > _FORWARD_MAX_DEPTH:
        return []
    fetcher = forward_fetcher
    data: dict[str, Any]
    if fetcher is not None:
        data = await fetcher(forward_id)
    else:
        if not api_url:
            return []
        data = await get_onebot_forward_msg(
            api_url, message_id=forward_id, access_token=access_token
        )
    raw_nodes = data.get("messages") or data.get("message") or []
    if not isinstance(raw_nodes, list) or not raw_nodes:
        return []

    lines: list[str] = []
    for node in raw_nodes[:_FORWARD_MAX_MESSAGES]:
        if not isinstance(node, Mapping):
            continue
        payload = node.get("data") if isinstance(node.get("data"), Mapping) else node
        sender = payload.get("sender") if isinstance(payload.get("sender"), Mapping) else {}
        sender_name = str(
            sender.get("card")
            or sender.get("nickname")
            or payload.get("nickname")
            or payload.get("name")
            or sender.get("user_id")
            or payload.get("user_id")
            or "成员"
        ).strip()[:28]

        body_obj = payload.get("content")
        if body_obj is None:
            body_obj = payload.get("message")
        body_text = ""
        nested_ids: list[str] = []
        if isinstance(body_obj, list):
            for sub_seg in body_obj:
                if (
                    isinstance(sub_seg, Mapping)
                    and str(sub_seg.get("type") or "") == "forward"
                    and isinstance(sub_seg.get("data"), Mapping)
                ):
                    sub_id = str(
                        sub_seg["data"].get("id") or sub_seg["data"].get("resid") or ""
                    ).strip()
                    if sub_id:
                        nested_ids.append(sub_id)
            body_text = format_onebot_segments_summary(body_obj)
        elif isinstance(body_obj, Mapping):
            body_text = format_onebot_segments_summary([body_obj])
        elif isinstance(body_obj, str):
            body_text = _cq_string_to_readable(body_obj)

        if body_text:
            indent = "  " * depth
            lines.append(f"{indent}- {sender_name}：{body_text[:240]}")

        for sub_id in nested_ids[:2]:
            nested_lines = await _expand_forward_bundle(
                forward_id=sub_id,
                api_url=api_url,
                access_token=access_token,
                forward_fetcher=forward_fetcher,
                depth=depth + 1,
            )
            lines.extend(nested_lines[:6])
    return lines


def _extract_forward_ids_from_event(raw_event: Mapping[str, Any] | None) -> list[str]:
    ids: list[str] = []
    for seg in _extract_segments_by_type(raw_event, "forward"):
        fid = str(seg.get("id") or seg.get("resid") or seg.get("file_name") or "").strip()
        if fid and fid not in ids:
            ids.append(fid)
    # Also inspect multimsg JSON cards carrying resid when NapCat wraps forwards as JSON.
    for seg in _extract_segments_by_type(raw_event, "json"):
        raw = seg.get("data")
        parsed: dict[str, Any] | None = None
        if isinstance(raw, dict):
            parsed = raw
        elif isinstance(raw, str) and "resid" in raw:
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    parsed = loaded
            except json.JSONDecodeError:
                parsed = None
        if parsed and "multimsg" in str(parsed.get("app") or "").lower():
            meta = parsed.get("meta") if isinstance(parsed.get("meta"), dict) else {}
            detail = meta.get("detail") if isinstance(meta.get("detail"), dict) else {}
            resid = str(detail.get("resid") or "").strip()
            if resid and resid not in ids:
                ids.append(resid)
    return ids[:3]


async def _enrich_forward_messages(
    fragment: Any,
    *,
    raw_event: Mapping[str, Any] | None,
    api_url: str,
    access_token: str | None,
    forward_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None,
) -> Any:
    text = getattr(fragment, "text", None) or ""
    if "【合并转发聊天记录：" in text:
        return fragment
    forward_ids = _extract_forward_ids_from_event(raw_event)
    if not forward_ids:
        return fragment
    blocks: list[str] = []
    for fid in forward_ids:
        try:
            lines = await _expand_forward_bundle(
                forward_id=fid,
                api_url=api_url,
                access_token=access_token,
                forward_fetcher=forward_fetcher,
            )
        except Exception:
            _LOG.debug("Failed to resolve QQ forward bundle %s", fid, exc_info=True)
            lines = []
        if not lines:
            continue
        rendered = "\n".join(lines)[:_FORWARD_MAX_CHARS]
        blocks.append(f"【合并转发聊天记录：\n{rendered}】")
    if not blocks:
        return fragment
    expanded = "\n".join(blocks)
    updated_text = text
    for fid in forward_ids:
        placeholder = f"[QQ合并转发聊天记录(id={re.sub(r'[^A-Za-z0-9_.:/-]+', '', fid)[:120]})]"
        if placeholder in updated_text:
            updated_text = updated_text.replace(placeholder, expanded, 1)
            return replace(fragment, text=updated_text[:12_000])
    if "[QQ合并转发聊天记录]" in updated_text:
        updated_text = updated_text.replace("[QQ合并转发聊天记录]", expanded, 1)
        return replace(fragment, text=updated_text[:12_000])
    return _append_fragment_text(fragment, expanded)


async def _resolve_onebot_media_bytes(
    *,
    seg_data: Mapping[str, Any],
    api_url: str,
    access_token: str | None,
    http_client: httpx.AsyncClient,
    file_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None,
    max_bytes: int,
) -> tuple[bytes | None, Path | None, str]:
    """Resolve raw bytes or local path from OneBot file/video segment data."""

    raw_file = str(seg_data.get("file") or "").strip()
    file_id = str(seg_data.get("file_id") or "").strip()
    url = str(seg_data.get("url") or "").strip()
    display_name = str(
        seg_data.get("name") or seg_data.get("file_name") or (Path(raw_file).name if raw_file else "")
    ).strip()

    # 1. Existing direct local file path on host.
    if raw_file:
        local_candidate = Path(raw_file)
        try:
            if local_candidate.is_file() and 0 < local_candidate.stat().st_size <= max_bytes:
                return local_candidate.read_bytes(), local_candidate, display_name or local_candidate.name
        except OSError:
            pass

    # 2. OneBot get_file endpoint (NapCat resolves local cache path, base64, or temp URL).
    resolved: dict[str, Any] = {}
    if file_fetcher is not None:
        try:
            resolved = await file_fetcher(file_id=file_id, file=raw_file)
        except Exception:
            resolved = {}
    elif api_url and (file_id or raw_file):
        try:
            resolved = await get_onebot_file(
                api_url,
                file_id=file_id,
                file=raw_file,
                access_token=access_token,
            )
        except Exception:
            resolved = {}

    if isinstance(resolved, Mapping):
        display_name = display_name or str(resolved.get("file_name") or "").strip()
        resolved_b64 = str(resolved.get("base64") or "").strip()
        if resolved_b64:
            try:
                decoded = base64.b64decode(resolved_b64)
                if 0 < len(decoded) <= max_bytes:
                    return decoded, None, display_name
            except Exception:
                pass
        resolved_file = str(resolved.get("file") or "").strip()
        if resolved_file:
            p = Path(resolved_file)
            try:
                if p.is_file() and 0 < p.stat().st_size <= max_bytes:
                    return p.read_bytes(), p, display_name or p.name
            except OSError:
                pass
        resolved_url = str(resolved.get("url") or "").strip()
        if resolved_url.startswith(("http://", "https://")):
            url = resolved_url

    # 3. Direct HTTP(S) download with strict size cap.
    if url.startswith(("http://", "https://")):
        try:
            async with http_client.stream("GET", url, timeout=20.0, follow_redirects=True) as resp:
                if resp.status_code == 200:
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            return None, None, display_name
                    if buf:
                        return bytes(buf), None, display_name
        except Exception:
            _LOG.debug("Failed downloading QQ attachment URL", exc_info=True)

    return None, None, display_name


def _read_disk_summary_cache(cache_dir: Path, key: str) -> str | None:
    safe_key = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    path = cache_dir / f"{safe_key}.txt"
    try:
        if path.is_file():
            txt = path.read_text(encoding="utf-8").strip()
            return txt or None
    except Exception:
        pass
    return None


def _write_disk_summary_cache(cache_dir: Path, key: str, summary: str) -> None:
    if not summary.strip():
        return
    safe_key = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{safe_key}.txt").write_text(summary.strip(), encoding="utf-8")
    except Exception:
        pass


async def _enrich_inbound_videos(
    fragment: Any,
    *,
    raw_event: Mapping[str, Any] | None,
    api_url: str,
    access_token: str | None,
    qwen_api_key: str,
    http_client: httpx.AsyncClient,
    file_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None,
) -> Any:
    existing_text = getattr(fragment, "text", None) or ""
    if "【对方发来一段QQ短视频：" in existing_text:
        return fragment
    videos = _extract_segments_by_type(raw_event, "video")
    if not videos:
        return fragment

    summaries: list[str] = []
    for seg_data in videos[:2]:
        cache_key = onebot_attachment_ref("video", seg_data)
        cached = _read_disk_summary_cache(_INBOUND_VIDEO_CACHE_DIR, cache_key)
        if cached:
            summaries.append(f"【对方发来一段QQ短视频：{cached}】")
            continue

        raw_bytes, local_path, display_name = await _resolve_onebot_media_bytes(
            seg_data=seg_data,
            api_url=api_url,
            access_token=access_token,
            http_client=http_client,
            file_fetcher=file_fetcher,
            max_bytes=_VIDEO_DOWNLOAD_MAX_BYTES,
        )
        content_sha = (
            hashlib.sha256(raw_bytes).hexdigest()[:32] if raw_bytes is not None else cache_key
        )
        if raw_bytes is not None:
            cached_by_hash = _read_disk_summary_cache(_INBOUND_VIDEO_CACHE_DIR, content_sha)
            if cached_by_hash:
                summaries.append(f"【对方发来一段QQ短视频：{cached_by_hash}】")
                continue

        video_summary: str | None = None
        if raw_bytes is not None and qwen_api_key:
            media_input: bytes | Path = local_path if local_path is not None else raw_bytes
            clipped = await asyncio.to_thread(
                remux_or_transcode_video_clip_sync,
                media_input,
                max_seconds=35,
                max_output_bytes=4_200_000,
            )
            if clipped:
                video_data_url = "data:video/mp4;base64," + base64.b64encode(clipped).decode("ascii")
                video_summary = await analyze_video_clip_with_omni(
                    api_key=qwen_api_key,
                    video_data_url=video_data_url,
                    title=display_name or "",
                    channel_label="QQ私聊短视频",
                    http_client=http_client if not isinstance(getattr(http_client, "_transport", None), httpx.MockTransport) else None,
                )
            if not video_summary:
                sheet_url = await asyncio.to_thread(
                    extract_video_storyboard_sync, media_input
                )
                if sheet_url:
                    video_summary = await analyze_visual_data_urls_with_vision(
                        api_key=qwen_api_key,
                        image_data_urls=[sheet_url],
                        prompt_text=(
                            "这是对方发来的一段QQ私聊短视频关键帧时间轴拼接图（#1~#N按时间顺序）。"
                            "请用120字以内客观概括视频画面里具体发生了什么、核心人物/物体与氛围。"
                        ),
                    )
        if video_summary:
            _write_disk_summary_cache(_INBOUND_VIDEO_CACHE_DIR, content_sha, video_summary)
            _write_disk_summary_cache(_INBOUND_VIDEO_CACHE_DIR, cache_key, video_summary)
            summaries.append(f"【对方发来一段QQ短视频：{video_summary}】")
        else:
            name_part = f"（{display_name[:60]}）" if display_name else ""
            summaries.append(
                f"【对方发来一段QQ短视频{name_part}；未能获取到可播放画面内容】"
            )

    if not summaries:
        return fragment
    return _append_fragment_text(fragment, "\n".join(summaries))


def _decode_text_bytes(raw_bytes: bytes) -> str | None:
    if len(raw_bytes) > 512 * 1024:
        raw_bytes = raw_bytes[: 512 * 1024]
    nul_ratio = raw_bytes.count(0) / max(1, len(raw_bytes))
    if nul_ratio > 0.02:
        return None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            cleaned = "\n".join(line.rstrip() for line in text.splitlines()).strip()
            return cleaned[:1200] if cleaned else ""
        except UnicodeDecodeError:
            continue
    return None


def _extract_docx_text_sync(raw_bytes: bytes) -> str | None:
    if len(raw_bytes) > 6 * 1024 * 1024:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "word/document.xml" not in zf.namelist():
                return None
            info = zf.getinfo("word/document.xml")
            if info.file_size > 5 * 1024 * 1024:
                return None
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        paragraphs: list[str] = []
        for elem in root.iter():
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag == "p":
                runs = [
                    sub.text
                    for sub in elem.iter()
                    if sub.tag.rsplit("}", 1)[-1] == "t" and sub.text
                ]
                line = "".join(runs).strip()
                if line:
                    paragraphs.append(line)
                    if sum(len(p) for p in paragraphs) >= 1200:
                        break
        joined = "\n".join(paragraphs).strip()
        return joined[:1200] if joined else None
    except Exception:
        return None


def _extract_zip_manifest_sync(raw_bytes: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = [name for name in zf.namelist()[:15] if not name.endswith("/")]
        if not names:
            return None
        return ", ".join(names[:10])[:400]
    except Exception:
        return None


async def _enrich_inbound_files(
    fragment: Any,
    *,
    raw_event: Mapping[str, Any] | None,
    api_url: str,
    access_token: str | None,
    qwen_api_key: str,
    http_client: httpx.AsyncClient,
    file_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None,
) -> Any:
    existing_text = getattr(fragment, "text", None) or ""
    if "【对方发来文件" in existing_text or "【对方发来图片文件" in existing_text:
        return fragment
    files = _extract_segments_by_type(raw_event, "file")
    if not files:
        return fragment

    summaries: list[str] = []
    for seg_data in files[:2]:
        raw_bytes, _local_path, display_name = await _resolve_onebot_media_bytes(
            seg_data=seg_data,
            api_url=api_url,
            access_token=access_token,
            http_client=http_client,
            file_fetcher=file_fetcher,
            max_bytes=_FILE_DOWNLOAD_MAX_BYTES,
        )
        fname = (
            display_name
            or str(seg_data.get("name") or seg_data.get("file") or "未命名文件").strip()
        )[:100]
        size_val = _parse_int_size(seg_data.get("file_size") or seg_data.get("size"))
        if size_val is None and raw_bytes is not None:
            size_val = len(raw_bytes)
        size_label = _format_size_human(size_val)
        ext = Path(fname).suffix.lower()

        if raw_bytes is None:
            summaries.append(
                f"【对方发来文件《{fname}》（{size_label}）；当前仅收到文件元数据，未能拉取文件内容】"
            )
            continue

        if ext in _IMAGE_MIME_BY_EXT and qwen_api_key and len(raw_bytes) <= 4 * 1024 * 1024:
            mime = _IMAGE_MIME_BY_EXT[ext]
            data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
            img_cache_key = "img:" + hashlib.sha256(raw_bytes).hexdigest()[:32]
            cached_img = _read_disk_summary_cache(_INBOUND_FILE_CACHE_DIR, img_cache_key)
            if cached_img is None:
                cached_img = await analyze_visual_data_urls_with_vision(
                    api_key=qwen_api_key,
                    image_data_urls=[data_url],
                    prompt_text=f"这是对方以文件形式发来的图片《{fname}》，请用120字以内客观概括图片内容和画面文字。",
                )
                if cached_img:
                    _write_disk_summary_cache(_INBOUND_FILE_CACHE_DIR, img_cache_key, cached_img)
            if cached_img:
                summaries.append(
                    f"【对方发来图片文件《{fname}》（{size_label}），画面内容：{cached_img}】"
                )
                continue

        if ext == ".docx":
            docx_text = await asyncio.to_thread(_extract_docx_text_sync, raw_bytes)
            if docx_text:
                summaries.append(
                    f"【对方发来文件《{fname}》（{size_label}），正文摘录：\n{docx_text}】"
                )
                continue

        if ext == ".zip":
            listing = await asyncio.to_thread(_extract_zip_manifest_sync, raw_bytes)
            if listing:
                summaries.append(
                    f"【对方发来压缩包《{fname}》（{size_label}），内含文件：{listing}】"
                )
                continue

        if ext in _TEXT_FILE_EXTENSIONS or (not ext and len(raw_bytes) <= 256 * 1024):
            decoded_txt = _decode_text_bytes(raw_bytes)
            if decoded_txt:
                summaries.append(
                    f"【对方发来文件《{fname}》（{size_label}），内容摘录：\n{decoded_txt}】"
                )
                continue
            if decoded_txt == "":
                summaries.append(f"【对方发来空文件《{fname}》（0 B）】")
                continue

        ext_label = ext or "二进制"
        summaries.append(
            f"【对方发来文件《{fname}》（{size_label}，{ext_label}格式）；已收到文件，当前未直接解析该格式正文】"
        )

    if not summaries:
        return fragment
    return _append_fragment_text(fragment, "\n".join(summaries))


async def enrich_inbound_qq_fragment(
    fragment: Any,
    *,
    raw_event: Mapping[str, Any] | None = None,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
    forward_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    file_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> Any:
    """Enrich one private-chat QQIngressFragment across voice, forwards, video, file, and Bilibili."""

    cfg = settings or get_settings()
    api_url = str(getattr(cfg, "napcat_api_url", "") or "").strip()
    access_token = getattr(cfg, "napcat_access_token", None)
    qwen_api_key = str(getattr(cfg, "qwen_api_key", "") or "").strip()

    # 1. Voice message transcription + prosody hint.
    fragment = await enrich_qq_fragment_with_voice_message(
        fragment,
        raw_event=raw_event,
        settings=cfg,
        http_client=http_client,
    )

    async def _run_enrichments(client: httpx.AsyncClient) -> Any:
        current = fragment
        current = await _enrich_forward_messages(
            current,
            raw_event=raw_event,
            api_url=api_url,
            access_token=access_token,
            forward_fetcher=forward_fetcher,
        )
        current = await _enrich_inbound_videos(
            current,
            raw_event=raw_event,
            api_url=api_url,
            access_token=access_token,
            qwen_api_key=qwen_api_key,
            http_client=client,
            file_fetcher=file_fetcher,
        )
        current = await _enrich_inbound_files(
            current,
            raw_event=raw_event,
            api_url=api_url,
            access_token=access_token,
            qwen_api_key=qwen_api_key,
            http_client=client,
            file_fetcher=file_fetcher,
        )
        current = await enrich_qq_fragment_with_bilibili_video(
            current,
            http_client=client,
            vision_api_key=qwen_api_key or None,
        )
        return current

    if http_client is not None:
        return await _run_enrichments(http_client)
    async with httpx.AsyncClient(trust_env=False) as client:
        return await _run_enrichments(client)


__all__ = [
    "enrich_inbound_qq_fragment",
]
