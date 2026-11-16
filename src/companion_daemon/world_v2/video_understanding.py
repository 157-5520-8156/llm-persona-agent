"""Shared multimodal video, storyboard, and image understanding helpers.

Used by both personal Bilibili feed perception and private QQ inbound
short-video / image-file enrichment so visual/audio decoding, ffmpeg clip
preparation, and contact-sheet composition share one implementation.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

import httpx
from PIL import Image, ImageDraw


_FFMPEG_FALLBACK_PATHS = (
    "/Users/geoff/homebrew/Caskroom/miniconda/base/envs/openface-env/bin/ffmpeg",
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
)
_OMNI_MODEL_DEFAULT = "qwen3.5-omni-flash"
_VL_MODEL_DEFAULT = "qwen3-vl-plus"
_DASHSCOPE_CHAT_COMPLETIONS_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def find_ffmpeg() -> str | None:
    """Locate an ffmpeg binary on PATH or common local Homebrew/conda locations."""

    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in _FFMPEG_FALLBACK_PATHS:
        if Path(candidate).is_file():
            return candidate
    return None


def tile_sharpness(tile_bytes: bytes) -> float:
    """Estimate frame sharpness via 2D discrete Laplacian variance in pure Pillow."""

    try:
        gray = Image.open(io.BytesIO(tile_bytes)).convert("L").resize((64, 36))
    except Exception:
        return 0.0
    w, h = gray.size
    px = gray.tobytes()
    if not px:
        return 0.0
    mean_luma = sum(px) / len(px)
    if mean_luma < 14.0 or mean_luma > 246.0:
        return 0.1
    lap_vals: list[float] = []
    for y in range(1, h - 1):
        row_off = y * w
        for x in range(1, w - 1):
            idx = row_off + x
            lap = (
                px[idx - w]
                + px[idx + w]
                + px[idx - 1]
                + px[idx + 1]
                - 4 * px[idx]
            )
            lap_vals.append(float(lap))
    if not lap_vals:
        return 0.0
    mean_lap = sum(lap_vals) / len(lap_vals)
    variance = sum((v - mean_lap) ** 2 for v in lap_vals) / len(lap_vals)
    return round(variance, 2)


def _format_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    return f"{total // 60:02d}:{total % 60:02d}"


def compose_storyboard_contact_sheet(
    frames: tuple[tuple[float, bytes | str], ...] | list[tuple[float, bytes | str]],
    *,
    cols: int = 3,
    tile_w: int = 320,
    tile_h: int = 180,
    max_image_bytes: int = 1_500_000,
) -> str | None:
    """Compose timestamped JPEG bytes or data URLs into one numbered 3x3 grid sheet."""

    if not frames:
        return None
    decoded_images: list[tuple[int, float, Image.Image]] = []
    for idx, (sec, raw_or_url) in enumerate(frames[:9], start=1):
        try:
            if isinstance(raw_or_url, bytes):
                raw = raw_or_url
            else:
                pos = str(raw_or_url).find("base64,")
                if pos < 0:
                    continue
                raw = base64.b64decode(str(raw_or_url)[pos + len("base64,") :])
            im = Image.open(io.BytesIO(raw)).convert("RGB").resize((tile_w, tile_h))
            decoded_images.append((idx, float(sec), im))
        except Exception:
            continue
    if not decoded_images:
        return None
    actual_cols = max(1, min(cols, len(decoded_images)))
    rows = (len(decoded_images) + actual_cols - 1) // actual_cols
    pad = 2
    sheet_w = actual_cols * tile_w + (actual_cols + 1) * pad
    sheet_h = rows * tile_h + (rows + 1) * pad
    canvas = Image.new("RGB", (sheet_w, sheet_h), (18, 18, 18))
    draw = ImageDraw.Draw(canvas)
    for cell_pos, (cell_no, sec, tile_im) in enumerate(decoded_images):
        c = cell_pos % actual_cols
        r = cell_pos // actual_cols
        x0 = pad + c * (tile_w + pad)
        y0 = pad + r * (tile_h + pad)
        canvas.paste(tile_im, (x0, y0))
        label = f"#{cell_no} {_format_mmss(sec)}"
        badge_w = max(56, len(label) * 7 + 10)
        badge_h = 18
        draw.rectangle((x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + 4 + badge_h), fill=(0, 0, 0))
        draw.text((x0 + 8, y0 + 7), label, fill=(255, 230, 64))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84)
    raw_sheet = buf.getvalue()
    if len(raw_sheet) > max_image_bytes:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(raw_sheet).decode("ascii")


def remux_or_transcode_video_clip_sync(
    source: bytes | Path,
    *,
    ffmpeg_bin: str | None = None,
    max_seconds: int = 35,
    max_output_bytes: int = 4_200_000,
    max_width: int = 480,
) -> bytes | None:
    """Boundedly prepare a playable MP4 clip under ``max_output_bytes`` using ffmpeg."""

    ffmpeg = ffmpeg_bin or find_ffmpeg()
    if not ffmpeg:
        if isinstance(source, bytes) and len(source) <= max_output_bytes:
            return source
        if isinstance(source, Path) and source.is_file() and source.stat().st_size <= max_output_bytes:
            return source.read_bytes()
        return None

    with tempfile.TemporaryDirectory(prefix="ga_clip_") as tmp:
        tmp_dir = Path(tmp)
        if isinstance(source, Path):
            in_path = source
        else:
            in_path = tmp_dir / "in.bin"
            in_path.write_bytes(source)

        out_path = tmp_dir / "out.mp4"
        # Fast copy attempt when container size & clip budget likely already fit.
        try:
            in_size = in_path.stat().st_size
        except OSError:
            return None
        if in_size <= max_output_bytes:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(in_path),
                    "-t",
                    str(max_seconds),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ],
                capture_output=True,
                timeout=15,
            )
            if proc.returncode == 0 and out_path.is_file():
                out_bytes = out_path.read_bytes()
                if 1024 < len(out_bytes) <= max_output_bytes:
                    return out_bytes

        # Re-encode with bounded width/bitrate when large or container needs cleanup.
        for target_sec, width, crf in (
            (max_seconds, max_width, 30),
            (min(max_seconds, 22), min(max_width, 360), 34),
        ):
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(in_path),
                    "-t",
                    str(target_sec),
                    "-vf",
                    f"scale='min({width},iw)':-2",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    str(crf),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "48k",
                    "-ac",
                    "1",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode == 0 and out_path.is_file():
                out_bytes = out_path.read_bytes()
                if 1024 < len(out_bytes) <= max_output_bytes:
                    return out_bytes
    return None


def extract_video_storyboard_sync(
    source: bytes | Path,
    *,
    ffmpeg_bin: str | None = None,
    max_frames: int = 9,
) -> str | None:
    """Sample sparse frames from a local video file or bytes into a numbered contact sheet."""

    ffmpeg = ffmpeg_bin or find_ffmpeg()
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory(prefix="ga_frames_") as tmp:
        tmp_dir = Path(tmp)
        if isinstance(source, Path):
            in_path = source
        else:
            in_path = tmp_dir / "in.mp4"
            in_path.write_bytes(source)
        pattern = str(tmp_dir / "f_%03d.jpg")
        proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(in_path),
                "-vf",
                "fps=1/2,scale=320:-2",
                "-frames:v",
                "18",
                "-q:v",
                "5",
                pattern,
            ],
            capture_output=True,
            timeout=25,
        )
        if proc.returncode != 0:
            return None
        files = sorted(tmp_dir.glob("f_*.jpg"))
        if not files:
            return None
        # Keep evenly spaced sharp frames across the extracted sequence.
        scored: list[tuple[int, float, bytes]] = []
        for idx, path in enumerate(files):
            raw = path.read_bytes()
            scored.append((idx, tile_sharpness(raw), raw))
        step = max(1, len(scored) // max_frames)
        picked: list[tuple[float, bytes]] = []
        for start in range(0, len(scored), step):
            chunk = scored[start : start + step]
            best = max(chunk, key=lambda item: item[1])
            picked.append((float(best[0] * 2), best[2]))
            if len(picked) >= max_frames:
                break
        return compose_storyboard_contact_sheet(picked)


async def analyze_video_clip_with_omni(
    *,
    api_key: str,
    video_data_url: str,
    title: str = "",
    author: str = "",
    desc: str = "",
    subtitle_excerpt: str = "",
    danmaku_highlights: tuple[str, ...] = (),
    top_comments: tuple[str, ...] = (),
    model: str | None = None,
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
    channel_label: str = "短视频",
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 20.0,
) -> str | None:
    """Understand video+audio together (including meme/contrast/danmaku cues) via Qwen Omni SSE."""

    if not api_key or not video_data_url:
        return None
    resolved_model = (
        model
        or os.environ.get("OMNI_MODEL", "").strip()
        or os.environ.get("WORLD_V2_BILIBILI_OMNI_MODEL", "").strip()
        or _OMNI_MODEL_DEFAULT
    )
    text_parts = [f"类型：{channel_label}"]
    if title:
        text_parts.append(f"标题：《{title[:160]}》")
    if author:
        text_parts.append(f"作者/UP主：{author[:60]}")
    if desc:
        text_parts.append(f"简介：{desc[:220]}")
    if subtitle_excerpt:
        text_parts.append(f"已知字幕/台词参考：{subtitle_excerpt[:450]}")
    if danmaku_highlights:
        text_parts.append("观众实时弹幕：" + " / ".join(danmaku_highlights[:8]))
    if top_comments:
        text_parts.append("高赞热评：" + " / ".join(top_comments[:4]))
    text_parts.append(
        "请结合这段视频的真实画面动作、镜头剪辑、画面花字/字卡、人声台词与BGM音效反转，"
        "以及上面提供的弹幕和热评线索，用160字以内凝练说清两件事："
        "（1）画面和声音里实际发生了什么（只说真正看到听到的，不要描播放器界面、鼠标光标或水印，也不要写按秒监控流水账）；"
        "（2）如果这是日常实拍/科普/剧情就交代核心情节与氛围；如果这是抽象整活、玩梗、鬼畜、空耳、P图或反差搞笑片段，"
        "结合弹幕与热评点出让人发笑/离谱的视听反差或核心梗点究竟在哪里。"
    )
    payload: dict[str, Any] = {
        "model": resolved_model,
        "modalities": ["text"],
        "enable_thinking": False,
        "stream": True,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "video_url", "video_url": {"url": video_data_url}},
                    {"type": "text", "text": "\n".join(text_parts)},
                ],
            }
        ],
    }
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    async def _run_stream(client: httpx.AsyncClient) -> str | None:
        async with client.stream(
            "POST",
            endpoint,
            headers=headers,
            json=payload,
            timeout=timeout_seconds,
        ) as resp:
            if resp.status_code != 200:
                return None
            ctype = str(resp.headers.get("content-type") or "").lower()
            if "application/json" in ctype:
                raw_body = await resp.aread()
                data = json.loads(raw_body)
                choices = data.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    msg = choices[0].get("message") or {}
                    txt = msg.get("content")
                    if isinstance(txt, str) and txt.strip():
                        return " ".join(txt.split()).strip()[:450]
                return None
            chunks: list[str] = []
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                payload_str = line[6:].strip()
                if payload_str == "[DONE]":
                    break
                try:
                    obj = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    delta = choices[0].get("delta") or {}
                    text_piece = delta.get("content")
                    if isinstance(text_piece, str) and text_piece:
                        chunks.append(text_piece)
            cleaned = " ".join("".join(chunks).split()).strip()
            return cleaned[:450] if cleaned else None

    try:
        if http_client is not None:
            return await _run_stream(http_client)
        async with httpx.AsyncClient(timeout=timeout_seconds, trust_env=False) as client:
            return await _run_stream(client)
    except Exception:
        return None


async def analyze_visual_data_urls_with_vision(
    *,
    api_key: str,
    image_data_urls: list[str],
    prompt_text: str,
    model: str | None = None,
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
    max_tokens: int = 240,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 18.0,
) -> str | None:
    """Analyze a storyboard contact sheet or still images with Qwen VL."""

    if not api_key or not image_data_urls:
        return None
    resolved_model = (
        model
        or os.environ.get("WORLD_V2_BILIBILI_VISION_MODEL", "").strip()
        or _VL_MODEL_DEFAULT
    )
    content: list[dict[str, Any]] = [
        {"type": "image_url", "image_url": {"url": u}} for u in image_data_urls if u
    ]
    if not content:
        return None
    content.append({"type": "text", "text": prompt_text})
    payload: dict[str, Any] = {
        "model": resolved_model,
        "max_tokens": max_tokens,
        "enable_thinking": False,
        "messages": [{"role": "user", "content": content}],
    }
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    async def _post_request(client: httpx.AsyncClient) -> str | None:
        resp = await client.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=timeout_seconds,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        choices = data.get("choices") or []
        if not isinstance(choices, list) or not choices:
            return None
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        txt = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(txt, str):
            return None
        cleaned = " ".join(txt.split()).strip()
        return cleaned[:450] if cleaned else None

    try:
        if http_client is not None:
            return await _post_request(http_client)
        async with httpx.AsyncClient(timeout=timeout_seconds, trust_env=False) as client:
            return await _post_request(client)
    except Exception:
        return None


__all__ = [
    "analyze_video_clip_with_omni",
    "analyze_visual_data_urls_with_vision",
    "compose_storyboard_contact_sheet",
    "extract_video_storyboard_sync",
    "find_ffmpeg",
    "remux_or_transcode_video_clip_sync",
    "tile_sharpness",
]
