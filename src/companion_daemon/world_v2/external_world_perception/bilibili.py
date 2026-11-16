"""Bilibili popular video feed source adapter.

Video metadata is untrusted external evidence. This adapter parses public feed
transport payloads; it never decides truth, relevance, character attention, or
whether the character shares a video.

Inspired by ``c1overzz/dsh-bili-scroll``, deep content inspection follows a
strict low-cost funnel:
1. Only a bounded number of newly encountered videos per poll are deep-inspected
   (with process-level deduplication cache by ``bvid``); remaining items stay
   lightweight feed cards until a future poll.
2. Subtitle-first: Bilibili AI/CC subtitles + danmaku + top comments are fetched
   first at zero multimodal token cost. When subtitles already explain the
   video clearly, vision is skipped altogether.
3. Cropped storyboard tiles on demand: when vision is needed (no subtitles,
   visual/demo categories, or subtitle references to on-screen action), cover
   images use CDN ``@512w.jpg`` scaling and storyboards are locally cropped via
   Pillow into 3 individual ``480x270`` JPEG tiles (with ``pvdata`` binary
   index fallback and ms/sec unit normalization) instead of sending full
   10x10 sprite sheets.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import io
import json
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageDraw

from ..video_understanding import (
    analyze_video_clip_with_omni as _shared_analyze_video_clip_with_omni,
    analyze_visual_data_urls_with_vision as _shared_analyze_visual_data_urls_with_vision,
    compose_storyboard_contact_sheet as _shared_compose_storyboard_contact_sheet,
    find_ffmpeg as _shared_find_ffmpeg,
    remux_or_transcode_video_clip_sync as _shared_remux_video_clip_sync,
    tile_sharpness as _shared_tile_sharpness,
)
from ._source_http import fetch_source_bytes
from .contracts import (
    ExternalSignalSourceFailure,
    ExternalSignalSourceItem,
    ExternalSignalSourcePage,
    SourceCursor,
)


BILIBILI_POPULAR_URL = "https://api.bilibili.com/x/web-interface/popular?ps=20&pn=1"
_ALLOWED_API_HOSTS = frozenset({"api.bilibili.com"})
_ALLOWED_API_PATHS = frozenset({"/x/web-interface/popular"})
_WEB_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
_DEFAULT_HEADERS = {
    "User-Agent": _WEB_UA,
    "Referer": "https://www.bilibili.com/",
}
_DANMAKU_PATTERN = re.compile(r'<d p="([^"]+)">([^<]+)</d>')
_BILI_EMOJI_PATTERN = re.compile(r"\[([^\]]{1,24}_[^\]]{1,24})\]")
_BILI_SHORT_EMOJI_PATTERN = re.compile(r"\[[^\]]{1,12}\]")
_COVER_WIDTH = 512
_FRAME_MAX = 9
_TILE_W_DEFAULT = 480
_TILE_H_DEFAULT = 270
_CONTACT_SHEET_COLS = 3
_CONTACT_TILE_W = 320
_CONTACT_TILE_H = 180
_TIMED_TOKEN_PATTERN = re.compile(r"\[(\d+)s\]([^\[]+)")
_MAX_IMAGE_BYTES = 1_500_000
_MAX_VIDEO_DIRECT_BYTES = 4_200_000
_MAX_VIDEO_RANGE_BYTES = 2_500_000
_OMNI_MODEL_DEFAULT = "qwen3.5-omni-flash"
_MAX_DEEP_INSPECT_PER_FETCH = 2
_DEFAULT_DAILY_VISION_LIMIT = 20
_STAGE1_CACHE_TTL_SECONDS = 2 * 3600
_COMPLETE_CACHE_TTL_SECONDS = 72 * 3600
_MAX_PERSISTENT_CACHE_ROWS = 1000


def _find_ffmpeg() -> str | None:
    return _shared_find_ffmpeg()


# Categories and subtitle cues where visual frames carry the core content even
# when some text exists (aligned with dsh-bili-scroll's duty.md visual rules
# plus meme/comedy/pet/animation categories where visual contrast carries the gag).
_VISUAL_DEMO_CATEGORIES = frozenset(
    {
        "舞蹈",
        "宅舞",
        "街舞",
        "手工",
        "绘画",
        "美食",
        "美食制作",
        "美食侦探",
        "动物圈",
        "动物综合",
        "喵星人",
        "汪星人",
        "单机游戏",
        "电子竞技",
        "手机游戏",
        "网络游戏",
        "桌游棋牌",
        "GMV",
        "MAD·AMV",
        "短片·手书·配音",
        "搞笑",
        "鬼畜",
        "鬼畜调教",
        "音MAD",
        "人力VOCALOID",
        "整活",
        "小剧场",
        "特摄",
        "极客DIY",
        "装机",
        "摄影",
        "仿妆cos",
        "穿搭",
        "运动",
    }
)
_VISUAL_DEICTIC_CUES = (
    "看这里",
    "如图所示",
    "看这个",
    "注意看",
    "画面里",
    "屏幕上",
    "给大家看",
    "这一幕",
)


@dataclass(frozen=True, slots=True)
class _CroppedStoryboardFrame:
    want_sec: float
    got_sec: float
    data_url: str
    kb: float


@dataclass(frozen=True, slots=True)
class _BilibiliVideoContentEnrichment:
    inspection_mode: str = "card_only"  # "subtitle" | "frames" | "subtitle+frames" | "comments_only" | "card_only"
    subtitle_excerpt: str = ""
    vision_summary: str = ""
    frame_timestamps_sec: tuple[float, ...] = ()
    danmaku_highlights: tuple[str, ...] = ()
    top_comments: tuple[str, ...] = ()


# Process-level LRU-bounded cache by bvid so repeated 15-minute polls do not
# re-download storyboards, re-bill the multimodal vision model, or churn
# normalized_hash when play/danmaku counters tick up on the same video.
_VIDEO_ENRICHMENT_CACHE: dict[str, _BilibiliVideoContentEnrichment] = {}
_VIDEO_ENRICHMENT_DONE_CACHE: dict[str, bool] = {}
_VIDEO_ITEM_CACHE: dict[tuple[str, str], ExternalSignalSourceItem] = {}
_MAX_CACHE_ENTRIES = 256


class _BilibiliPersistentCache:
    """SQLite-backed Bilibili enrichment cache and daily vision call budget ledger."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bilibili_enrichment_cache (
                    bvid TEXT PRIMARY KEY,
                    vision_done INTEGER NOT NULL,
                    enrichment_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bilibili_vision_daily_usage (
                    day_key TEXT PRIMARY KEY,
                    vision_calls INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path), timeout=5.0)

    def get(self, bvid: str) -> tuple[_BilibiliVideoContentEnrichment, bool] | None:
        if not bvid:
            return None
        now_iso = datetime.now(UTC).isoformat()
        try:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT enrichment_json, vision_done, expires_at
                    FROM bilibili_enrichment_cache
                    WHERE bvid = ?
                    """,
                    (bvid,),
                ).fetchone()
            if row is None:
                return None
            raw_json, vision_done_int, expires_at = row
            if str(expires_at or "") <= now_iso:
                return None
            parsed = json.loads(raw_json)
            enrichment = _BilibiliVideoContentEnrichment(
                inspection_mode=str(parsed.get("inspection_mode") or "card_only"),
                subtitle_excerpt=str(parsed.get("subtitle_excerpt") or ""),
                vision_summary=str(parsed.get("vision_summary") or ""),
                frame_timestamps_sec=tuple(
                    float(x) for x in (parsed.get("frame_timestamps_sec") or ())
                ),
                danmaku_highlights=tuple(
                    str(x) for x in (parsed.get("danmaku_highlights") or ())
                ),
                top_comments=tuple(
                    str(x) for x in (parsed.get("top_comments") or ())
                ),
            )
            return enrichment, bool(vision_done_int)
        except Exception:
            return None

    def put(
        self,
        bvid: str,
        enrichment: _BilibiliVideoContentEnrichment,
        *,
        vision_done: bool,
        ttl_seconds: int,
    ) -> None:
        if not bvid:
            return
        now = datetime.now(UTC)
        expires_at = (now + timedelta(seconds=max(60, ttl_seconds))).isoformat()
        payload = json.dumps(asdict(enrichment), ensure_ascii=False)
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO bilibili_enrichment_cache(
                        bvid, vision_done, enrichment_json, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(bvid) DO UPDATE SET
                        vision_done = excluded.vision_done,
                        enrichment_json = excluded.enrichment_json,
                        updated_at = excluded.updated_at,
                        expires_at = excluded.expires_at
                    """,
                    (bvid, 1 if vision_done else 0, payload, now.isoformat(), expires_at),
                )
                conn.execute(
                    """
                    DELETE FROM bilibili_enrichment_cache
                    WHERE expires_at <= ?
                       OR bvid NOT IN (
                           SELECT bvid FROM bilibili_enrichment_cache
                           ORDER BY updated_at DESC
                           LIMIT ?
                       )
                    """,
                    (now.isoformat(), _MAX_PERSISTENT_CACHE_ROWS),
                )
        except Exception:
            return

    def daily_calls_used(self, day_key: str) -> int:
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT vision_calls FROM bilibili_vision_daily_usage WHERE day_key = ?",
                    (day_key,),
                ).fetchone()
            return int(row[0]) if row else 0
        except Exception:
            return 0

    def try_claim_daily_slot(self, day_key: str, *, daily_limit: int) -> bool:
        if daily_limit <= 0:
            return False
        conn = self._connect()
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT vision_calls FROM bilibili_vision_daily_usage WHERE day_key = ?",
                (day_key,),
            ).fetchone()
            used = int(row[0]) if row else 0
            if used >= daily_limit:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                """
                INSERT INTO bilibili_vision_daily_usage(day_key, vision_calls)
                VALUES (?, 1)
                ON CONFLICT(day_key) DO UPDATE SET
                    vision_calls = bilibili_vision_daily_usage.vision_calls + 1
                """,
                (day_key,),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            return False
        finally:
            conn.close()

    def refund_daily_slot(self, day_key: str) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE bilibili_vision_daily_usage
                    SET vision_calls = MAX(0, vision_calls - 1)
                    WHERE day_key = ?
                    """,
                    (day_key,),
                )
        except Exception:
            return


def _https(url: str) -> str:
    """Normalize Bilibili resource URLs to https.

    Bilibili view/popular APIs frequently return ``http://i0.hdslb.com/...`` or
    protocol-relative ``//...`` URLs.
    """
    u = str(url or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[len("http://") :]
    return u


def _cover_url(pic: str, width: int = _COVER_WIDTH) -> str:
    """Convert raw cover URL to Bilibili CDN resized URL (``@<width>w.jpg``)."""
    base = _https(str(pic).split("@", 1)[0])
    if not base:
        return ""
    return f"{base}@{width}w.jpg"


def _image_headers() -> dict[str, str]:
    """Headers for Bilibili CDN image/storyboard requests — never attach cookies."""
    return {"User-Agent": _WEB_UA, "Referer": "https://www.bilibili.com/"}


def _snapshot_entries(data: dict[str, Any], duration: float = 0.0) -> list[tuple[float, int]]:
    """Normalize videoshot ``index`` into ``[(seconds, tile_index), ...]``.

    Bilibili returns timestamps in either seconds or milliseconds depending on
    the video. Comparing against ``duration * 1.5`` avoids misclassifying
    multi-hour videos (e.g. 22163s) as milliseconds.
    """
    raws: list[tuple[float, int]] = []
    for i, item in enumerate(data.get("index") or []):
        ts = item.get("timestamp") if isinstance(item, dict) else item
        try:
            raws.append((float(ts), i))
        except (TypeError, ValueError):
            continue
    if not raws:
        return []
    biggest = max(v for v, _ in raws)
    looks_ms = duration > 0 and biggest > duration * 1.5
    scale = 1000.0 if looks_ms else 1.0
    return [(v / scale, i) for v, i in raws]


def _unpack_pvdata_entries(raw: bytes) -> list[tuple[float, int]]:
    """Fallback when ``index`` is empty: ``pvdata`` is a big-endian uint16 seconds array."""
    if not raw or len(raw) % 2 != 0:
        return []
    count = len(raw) // 2
    if count > 20_000:
        return []
    return [(float(sec), i) for i, sec in enumerate(struct.unpack(f">{count}H", raw))]


def _crop_tile(
    sheet: bytes,
    tile_index: int,
    tw: int = _TILE_W_DEFAULT,
    th: int = _TILE_H_DEFAULT,
) -> bytes:
    """Crop the ``tile_index``-th frame from a Bilibili videoshot sprite sheet."""
    img = Image.open(io.BytesIO(sheet))
    cols = max(1, img.width // tw)
    rows = max(1, img.height // th)
    if tile_index < 0 or tile_index >= cols * rows:
        raise ValueError(f"tile_index {tile_index} out of bounds for {cols}x{rows} sheet")
    col, row = tile_index % cols, tile_index // cols
    tile = img.crop((col * tw, row * th, (col + 1) * tw, (row + 1) * th)).convert("RGB")
    buf = io.BytesIO()
    tile.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _tile_sharpness(tile_bytes: bytes) -> float:
    """Estimate frame sharpness via 2D discrete Laplacian variance (dsh-video-storyboard pattern).

    Downsamples to a 64x36 grayscale grid in pure Pillow (zero OpenCV/NumPy dependency)
    and penalizes near-black / near-white fade frames so storyboard tile selection
    avoids motion-blurred transitions and black fades.
    """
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


def _compose_storyboard_contact_sheet(
    frames: tuple[_CroppedStoryboardFrame, ...],
    *,
    cols: int = _CONTACT_SHEET_COLS,
    tile_w: int = _CONTACT_TILE_W,
    tile_h: int = _CONTACT_TILE_H,
) -> str | None:
    """Compose cropped storyboard frames into a numbered 3x3 contact sheet data URL.

    Adopts ``SAOS-3624/dsh-video-storyboard``'s core visual-compression design:
    instead of sending many separate image blocks to the VLM, pack up to 9 frames
    across the full video timeline into one grid image with high-contrast
    ``#k MM:SS`` cell badges in the top-left corner of each tile.
    """
    if not frames:
        return None
    decoded_images: list[tuple[int, float, Image.Image]] = []
    for idx, frame in enumerate(frames[:9], start=1):
        prefix = "base64,"
        pos = frame.data_url.find(prefix)
        if pos < 0:
            continue
        try:
            raw = base64.b64decode(frame.data_url[pos + len(prefix) :])
            im = Image.open(io.BytesIO(raw)).convert("RGB").resize((tile_w, tile_h))
            decoded_images.append((idx, frame.got_sec, im))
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
    if len(raw_sheet) > _MAX_IMAGE_BYTES:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(raw_sheet).decode("ascii")


def _build_storyboard_cell_manifest(
    frames: tuple[_CroppedStoryboardFrame, ...],
    subtitle_excerpt: str,
    danmaku_highlights: tuple[str, ...],
) -> str:
    """Align subtitle and danmaku snippets to each numbered storyboard cell ``#1..#N``."""
    if not frames:
        return ""
    sub_items = [
        (int(m.group(1)), m.group(2).strip())
        for m in _TIMED_TOKEN_PATTERN.finditer(subtitle_excerpt or "")
        if m.group(2).strip()
    ]
    dm_items: list[tuple[int, str]] = []
    for raw_dm in danmaku_highlights:
        m = _TIMED_TOKEN_PATTERN.match(raw_dm.strip())
        if m and m.group(2).strip():
            dm_items.append((int(m.group(1)), m.group(2).strip()))
    boundaries = [f.got_sec for f in frames[:9]]
    lines: list[str] = []
    for idx, sec in enumerate(boundaries):
        lo = 0.0 if idx == 0 else (boundaries[idx - 1] + sec) / 2.0
        hi = float("inf") if idx == len(boundaries) - 1 else (sec + boundaries[idx + 1]) / 2.0
        cell_subs = [txt for ts, txt in sub_items if lo <= ts < hi][:2]
        cell_dms = [txt for ts, txt in dm_items if lo <= ts < hi][:2]
        parts = [f"#{idx + 1}[{_format_mmss(sec)}]"]
        if cell_subs:
            parts.append("字幕:" + "/".join(cell_subs))
        if cell_dms:
            parts.append("弹幕:" + "/".join(cell_dms))
        lines.append(" ".join(parts))
    return " ； ".join(lines)[:600]


def _should_inspect_frames(
    *,
    entry: dict[str, Any],
    subtitle_excerpt: str,
) -> bool:
    """Decide whether visual/audio inspection adds needed evidence beyond subtitles.

    - When subtitles are missing, very short, or repetitive/non-narrative, inspect
      the video stream or storyboard frames.
    - When the video belongs to a visual/demo/comedy/meme category (food, dance,
      crafts, gaming, pets, guichu, comedy) or the subtitle explicitly points to
      on-screen action ("看这里", "如图所示"), inspect visuals/audio too.
    - When subtitles already clearly carry dense commentary/news/science narrative,
      skip paid vision to conserve budget for visual/abstract videos.
    """
    clean_sub = subtitle_excerpt.strip()
    if len(clean_sub) < 100:
        return True
    stripped_sub = _TIMED_TOKEN_PATTERN.sub(r"\2", clean_sub)
    unique_informative_chars = {
        ch for ch in stripped_sub if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"
    }
    if len(unique_informative_chars) < 22:
        return True
    tname = _clean_text(entry.get("tname"), limit=80)
    if tname in _VISUAL_DEMO_CATEGORIES:
        return True
    if any(cue in subtitle_excerpt for cue in _VISUAL_DEICTIC_CUES):
        return True
    return False


def _score_visual_candidate(
    entry: dict[str, Any],
    stage1: _BilibiliVideoContentEnrichment,
) -> float:
    """Objective priority weight for selecting which visual/abstract candidates to inspect."""

    score = 1.0
    duration = float(entry.get("duration") or 0.0) if isinstance(entry.get("duration"), (int, float)) else 0.0
    if 0 < duration <= 180:
        score += 2.0
    elif duration <= 420:
        score += 1.0
    if not stage1.subtitle_excerpt.strip():
        score += 1.6
    elif len(stage1.subtitle_excerpt.strip()) < 60:
        score += 0.8
    desc = _clean_text(entry.get("desc"), limit=120)
    if not desc or desc == "-":
        score += 0.5
    stat = entry.get("stat") if isinstance(entry.get("stat"), dict) else {}
    try:
        views = max(1, int(stat.get("view") or 1))
        danmaku = max(0, int(stat.get("danmaku") or 0))
        likes = max(0, int(stat.get("like") or 0))
    except (TypeError, ValueError):
        views, danmaku, likes = 1, 0, 0
    dm_density = (danmaku * 1000.0) / max(views, 1000)
    like_density = (likes * 100.0) / max(views, 1000)
    score += min(1.5, dm_density * 0.25) + min(1.0, like_density * 0.1)
    if stage1.danmaku_highlights:
        score += 0.5
    if stage1.top_comments:
        score += 0.4
    return max(0.2, score)


def _weighted_sample_indices(
    scored_candidates: list[tuple[int, float]],
    *,
    k: int,
    rng: random.Random | None = None,
) -> list[int]:
    """Sample up to k candidates proportionally to weight without replacement."""

    if k <= 0 or not scored_candidates:
        return []
    gen = rng or random.Random()
    ranked = sorted(
        scored_candidates,
        key=lambda pair: max(1e-9, gen.random()) ** (1.0 / max(0.1, pair[1])),
        reverse=True,
    )
    return [idx for idx, _ in ranked[:k]]


def _validate_bilibili_endpoint(url: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").casefold() not in _ALLOWED_API_HOSTS
        or parsed.path not in _ALLOWED_API_PATHS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError("Bilibili popular feed URL is not in the exact endpoint allowlist")


class BilibiliPopularAdapter:
    """Acquire Bilibili popular video metadata without assigning World truth."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        source_id: str = "cn.social.bilibili.popular.v1",
        feed_url: str = BILIBILI_POPULAR_URL,
        signal_kind: str = "bilibili_popular_video",
        upstream_publisher_ref: str = "publisher:bilibili",
        vision_api_key: str | None = None,
        vision_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
        vision_model: str = "qwen3-vl-plus",
        max_deep_inspect_per_fetch: int | None = None,
        daily_vision_limit: int | None = None,
        cache_db_path: str | Path | None = None,
        bili_sessdata: str | None = None,
    ) -> None:
        if not source_id or not signal_kind or not upstream_publisher_ref:
            raise ValueError("Bilibili popular source identity is incomplete")
        _validate_bilibili_endpoint(feed_url)
        self.source_id = source_id
        self._http_client = http_client
        self._feed_url = feed_url
        self._signal_kind = signal_kind
        self._upstream_publisher_ref = upstream_publisher_ref
        self._gateway_ref = f"bilibili-api:{feed_url}"
        is_mock = isinstance(getattr(http_client, "_transport", None), httpx.MockTransport)
        vision_enabled = os.environ.get("WORLD_V2_BILIBILI_VISION_ENABLED", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        self._vision_api_key = (
            vision_api_key
            if vision_api_key is not None
            else (os.environ.get("QWEN_API_KEY", "") if (not is_mock and vision_enabled) else "")
        )
        self._vision_base_url = vision_base_url.rstrip("/")
        self._vision_model = vision_model
        if max_deep_inspect_per_fetch is None:
            raw_max_poll = os.environ.get("WORLD_V2_BILIBILI_VISION_MAX_PER_POLL", "").strip()
            resolved_max_poll = int(raw_max_poll) if raw_max_poll.isdigit() else _MAX_DEEP_INSPECT_PER_FETCH
        else:
            resolved_max_poll = int(max_deep_inspect_per_fetch)
        self._max_deep_inspect_per_fetch = max(0, resolved_max_poll)
        if daily_vision_limit is None:
            raw_daily = os.environ.get("WORLD_V2_BILIBILI_VISION_DAILY_LIMIT", "").strip()
            resolved_daily = int(raw_daily) if raw_daily.isdigit() else _DEFAULT_DAILY_VISION_LIMIT
        else:
            resolved_daily = int(daily_vision_limit)
        self._daily_vision_limit = max(0, resolved_daily)
        resolved_cache_path: Path | None = None
        if cache_db_path is not None:
            resolved_cache_path = Path(cache_db_path)
        elif not is_mock:
            env_cache_path = os.environ.get("WORLD_V2_BILIBILI_CACHE_DB_PATH", "").strip()
            if env_cache_path:
                resolved_cache_path = Path(env_cache_path)
        self._persistent_cache = (
            _BilibiliPersistentCache(resolved_cache_path)
            if resolved_cache_path is not None
            else None
        )
        self._in_memory_daily_usage: dict[str, int] = {}
        self._bili_sessdata = (
            bili_sessdata
            if bili_sessdata is not None
            else (os.environ.get("BILI_SESSDATA", "") if not is_mock else "")
        )

    def _today_key(self) -> str:
        return datetime.now().astimezone().strftime("%Y-%m-%d")

    def _try_claim_vision_slot(self) -> tuple[bool, str]:
        day_key = self._today_key()
        if self._daily_vision_limit <= 0:
            return False, day_key
        if self._persistent_cache is not None:
            return (
                self._persistent_cache.try_claim_daily_slot(
                    day_key, daily_limit=self._daily_vision_limit
                ),
                day_key,
            )
        used = self._in_memory_daily_usage.get(day_key, 0)
        if used >= self._daily_vision_limit:
            return False, day_key
        self._in_memory_daily_usage[day_key] = used + 1
        return True, day_key

    def _refund_vision_slot(self, day_key: str) -> None:
        if self._persistent_cache is not None:
            self._persistent_cache.refund_daily_slot(day_key)
            return
        used = self._in_memory_daily_usage.get(day_key, 0)
        if used > 0:
            self._in_memory_daily_usage[day_key] = used - 1

    async def fetch(
        self,
        *,
        after: SourceCursor | None,
        observed_at: datetime,
        deadline_at: datetime,
        limit: int,
    ) -> ExternalSignalSourcePage:
        fetched = await fetch_source_bytes(
            http_client=self._http_client,
            url=self._feed_url,
            after=after,
            observed_at=observed_at,
            deadline_at=deadline_at,
            accept="application/json",
            extra_headers=_DEFAULT_HEADERS,
        )
        if fetched.not_modified:
            return ExternalSignalSourcePage(
                evidence_media_type=fetched.media_type,
                evidence_bytes=b"",
                next_cursor=fetched.cursor,
                not_modified=True,
            )
        evidence = fetched.evidence_bytes
        try:
            payload = json.loads(evidence)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExternalSignalSourceFailure("bilibili_popular_json_malformed") from exc
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise ExternalSignalSourceFailure("bilibili_popular_response_invalid")
        data = payload.get("data")
        entries = data.get("list") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ExternalSignalSourceFailure("bilibili_popular_shape_invalid")
        bounded_entries = entries[:limit]
        deadline_monotonic = time.monotonic() + max(
            0.0, (deadline_at - observed_at).total_seconds()
        )
        enrichments = await self._enrich_entries(
            bounded_entries, deadline_monotonic=deadline_monotonic
        )
        items: list[ExternalSignalSourceItem] = []
        rejected = 0
        is_mock = isinstance(getattr(self._http_client, "_transport", None), httpx.MockTransport)
        for raw_entry, enrichment in zip(bounded_entries, enrichments, strict=True):
            try:
                bvid_key = (
                    _clean_text(raw_entry.get("bvid"), limit=64)
                    if isinstance(raw_entry, dict)
                    else ""
                )
                cache_key = (self._gateway_ref, bvid_key)
                if (
                    not is_mock
                    and bvid_key
                    and _VIDEO_ENRICHMENT_DONE_CACHE.get(bvid_key, False)
                    and cache_key in _VIDEO_ITEM_CACHE
                ):
                    items.append(_VIDEO_ITEM_CACHE[cache_key])
                    continue
                built_item = _source_item(
                    raw_entry,
                    gateway_ref=self._gateway_ref,
                    signal_kind=self._signal_kind,
                    upstream_publisher_ref=self._upstream_publisher_ref,
                    enrichment=enrichment,
                )
                if (
                    not is_mock
                    and bvid_key
                    and _VIDEO_ENRICHMENT_DONE_CACHE.get(bvid_key, False)
                ):
                    if len(_VIDEO_ITEM_CACHE) >= _MAX_CACHE_ENTRIES:
                        _VIDEO_ITEM_CACHE.pop(next(iter(_VIDEO_ITEM_CACHE)))
                    _VIDEO_ITEM_CACHE[cache_key] = built_item
                items.append(built_item)
            except (ArithmeticError, KeyError, TypeError, ValueError):
                rejected += 1
        return ExternalSignalSourcePage(
            evidence_media_type=fetched.media_type,
            evidence_bytes=evidence,
            next_cursor=fetched.cursor,
            items=tuple(items),
            parser_rejected_item_count=rejected,
            parser_failure_codes=("bilibili_video_item_malformed",) if rejected else (),
        )

    def _load_cached_enrichment(
        self, bvid: str
    ) -> tuple[_BilibiliVideoContentEnrichment, bool] | None:
        if bvid in _VIDEO_ENRICHMENT_CACHE:
            return (
                _VIDEO_ENRICHMENT_CACHE[bvid],
                _VIDEO_ENRICHMENT_DONE_CACHE.get(bvid, True),
            )
        if self._persistent_cache is not None:
            loaded = self._persistent_cache.get(bvid)
            if loaded is not None:
                enrichment, vision_done = loaded
                self._remember_in_process_cache(bvid, enrichment, vision_done=vision_done)
                return loaded
        return None

    def _remember_in_process_cache(
        self,
        bvid: str,
        enrichment: _BilibiliVideoContentEnrichment,
        *,
        vision_done: bool,
    ) -> None:
        if len(_VIDEO_ENRICHMENT_CACHE) >= _MAX_CACHE_ENTRIES:
            evicted = next(iter(_VIDEO_ENRICHMENT_CACHE))
            _VIDEO_ENRICHMENT_CACHE.pop(evicted, None)
            _VIDEO_ENRICHMENT_DONE_CACHE.pop(evicted, None)
        _VIDEO_ENRICHMENT_CACHE[bvid] = enrichment
        _VIDEO_ENRICHMENT_DONE_CACHE[bvid] = vision_done

    def _save_cached_enrichment(
        self,
        bvid: str,
        enrichment: _BilibiliVideoContentEnrichment,
        *,
        vision_done: bool,
    ) -> None:
        if vision_done:
            _VIDEO_ITEM_CACHE.pop((self._gateway_ref, bvid), None)
        self._remember_in_process_cache(bvid, enrichment, vision_done=vision_done)
        if self._persistent_cache is not None:
            ttl = (
                _COMPLETE_CACHE_TTL_SECONDS
                if vision_done
                else _STAGE1_CACHE_TTL_SECONDS
            )
            self._persistent_cache.put(
                bvid,
                enrichment,
                vision_done=vision_done,
                ttl_seconds=ttl,
            )

    @staticmethod
    def _compose_enrichment(
        *,
        subtitle_excerpt: str,
        vision_summary: str,
        used_omni_video: bool,
        frame_timestamps: tuple[float, ...],
        danmaku_highlights: tuple[str, ...],
        top_comments: tuple[str, ...],
    ) -> _BilibiliVideoContentEnrichment:
        if used_omni_video and subtitle_excerpt:
            mode = "subtitle+omni_video"
        elif used_omni_video:
            mode = "omni_video"
        elif subtitle_excerpt and vision_summary:
            mode = "subtitle+frames"
        elif subtitle_excerpt:
            mode = "subtitle"
        elif vision_summary:
            mode = "frames"
        elif danmaku_highlights or top_comments:
            mode = "comments_only"
        else:
            mode = "card_only"
        return _BilibiliVideoContentEnrichment(
            inspection_mode=mode,
            subtitle_excerpt=subtitle_excerpt,
            vision_summary=vision_summary,
            frame_timestamps_sec=frame_timestamps,
            danmaku_highlights=danmaku_highlights[:8],
            top_comments=top_comments[:4],
        )

    async def _enrich_entries(
        self,
        entries: list[Any],
        *,
        deadline_monotonic: float | None = None,
    ) -> tuple[_BilibiliVideoContentEnrichment, ...]:
        """Two-pass funnel: free text tracks first for all new videos, then smart budget vision."""
        is_mock = isinstance(getattr(self._http_client, "_transport", None), httpx.MockTransport)
        if is_mock and not self._vision_api_key and not self._bili_sessdata:
            return tuple(_BilibiliVideoContentEnrichment() for _ in entries)

        results: list[_BilibiliVideoContentEnrichment] = [
            _BilibiliVideoContentEnrichment() for _ in entries
        ]
        need_stage1: list[tuple[int, dict[str, Any], str]] = []
        stage2_pool: dict[int, tuple[dict[str, Any], str, _BilibiliVideoContentEnrichment]] = {}

        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            bvid = _clean_text(entry.get("bvid"), limit=64)
            if not bvid or not bvid.startswith("BV"):
                continue
            cached = self._load_cached_enrichment(bvid)
            if cached is not None:
                cached_enrichment, vision_done = cached
                results[idx] = cached_enrichment
                if (
                    not vision_done
                    and self._vision_api_key
                    and self._max_deep_inspect_per_fetch > 0
                    and _should_inspect_frames(
                        entry=entry,
                        subtitle_excerpt=cached_enrichment.subtitle_excerpt,
                    )
                ):
                    stage2_pool[idx] = (entry, bvid, cached_enrichment)
                continue
            need_stage1.append((idx, entry, bvid))

        # Pass 1: Fetch free text evidence (subtitles + danmaku + comments) in parallel.
        if need_stage1:
            stage1_sem = asyncio.Semaphore(6)

            async def _run_stage1(
                idx: int, entry: dict[str, Any], bvid: str
            ) -> tuple[int, dict[str, Any], str, _BilibiliVideoContentEnrichment]:
                async with stage1_sem:
                    s1 = await self._collect_stage1_evidence(entry, bvid=bvid)
                return idx, entry, bvid, s1

            stage1_done = await asyncio.gather(
                *(_run_stage1(idx, entry, bvid) for idx, entry, bvid in need_stage1)
            )
            for idx, entry, bvid, s1 in stage1_done:
                results[idx] = s1
                if not _should_inspect_frames(
                    entry=entry, subtitle_excerpt=s1.subtitle_excerpt
                ):
                    # Text-sufficient (e.g. news/commentary with clear transcript):
                    # mark complete without consuming any vision slot or daily quota.
                    self._save_cached_enrichment(bvid, s1, vision_done=True)
                else:
                    stage2_pool[idx] = (entry, bvid, s1)

        # Pass 2: Pick up to K visual/meme candidates objectively and run multimodal vision.
        chosen_with_slots: dict[int, str] = {}
        remaining_secs = (
            (deadline_monotonic - time.monotonic())
            if deadline_monotonic is not None
            else 999.0
        )
        if (
            self._vision_api_key
            and self._max_deep_inspect_per_fetch > 0
            and stage2_pool
            and remaining_secs >= 2.5
        ):
            scored = [
                (idx, _score_visual_candidate(entry, s1))
                for idx, (entry, _bvid, s1) in stage2_pool.items()
            ]
            picked = _weighted_sample_indices(
                scored,
                k=self._max_deep_inspect_per_fetch,
            )
            for idx in picked:
                claimed, day_key = self._try_claim_vision_slot()
                if not claimed:
                    break
                chosen_with_slots[idx] = day_key

        if chosen_with_slots:
            stage2_sem = asyncio.Semaphore(3)

            async def _run_stage2(idx: int, day_key: str) -> None:
                entry, bvid, s1 = stage2_pool[idx]
                async with stage2_sem:
                    full_enrichment, attempted_vision, completed = (
                        await self._inspect_stage2_vision(
                            entry,
                            bvid=bvid,
                            stage1=s1,
                            deadline_monotonic=deadline_monotonic,
                        )
                    )
                if not attempted_vision:
                    self._refund_vision_slot(day_key)
                results[idx] = full_enrichment
                self._save_cached_enrichment(
                    bvid, full_enrichment, vision_done=completed
                )

            await asyncio.gather(
                *(_run_stage2(idx, day_key) for idx, day_key in chosen_with_slots.items())
            )

        # Defer unchosen visual candidates with short Stage-1 TTL so future polls
        # skip Stage-1 HTTP overhead and give them a turn in Pass 2.
        for idx, (_entry, bvid, s1) in stage2_pool.items():
            if idx not in chosen_with_slots:
                self._save_cached_enrichment(bvid, s1, vision_done=False)

        return tuple(results)

    async def _collect_stage1_evidence(
        self, entry: dict[str, Any], *, bvid: str
    ) -> _BilibiliVideoContentEnrichment:
        aid = entry.get("aid")
        cid = entry.get("cid")
        subtitle_task = (
            self._fetch_subtitle_excerpt(bvid=bvid, cid=cid)
            if isinstance(cid, int) and cid > 0
            else asyncio.sleep(0, result="")
        )
        danmaku_task = (
            self._fetch_danmaku_highlights(cid)
            if isinstance(cid, int) and cid > 0
            else asyncio.sleep(0, result=())
        )
        replies_task = (
            self._fetch_top_comments(aid)
            if isinstance(aid, int) and aid > 0
            else asyncio.sleep(0, result=())
        )
        subtitle_excerpt, danmaku_highlights, top_comments = await asyncio.gather(
            subtitle_task,
            danmaku_task,
            replies_task,
        )
        return self._compose_enrichment(
            subtitle_excerpt=subtitle_excerpt,
            vision_summary="",
            used_omni_video=False,
            frame_timestamps=(),
            danmaku_highlights=danmaku_highlights,
            top_comments=top_comments,
        )

    async def _inspect_stage2_vision(
        self,
        entry: dict[str, Any],
        *,
        bvid: str,
        stage1: _BilibiliVideoContentEnrichment,
        deadline_monotonic: float | None = None,
    ) -> tuple[_BilibiliVideoContentEnrichment, bool, bool]:
        """Run Omni video+audio or storyboard VL inspection on a single Stage-1 item.

        Returns ``(enrichment, api_slot_used, vision_done)``.
        """
        cid = entry.get("cid")
        duration = (
            float(entry.get("duration") or 0.0)
            if isinstance(entry.get("duration"), (int, float))
            else 0.0
        )
        pic = _clean_text(entry.get("pic"), limit=512)
        title = _clean_text(entry.get("title"), limit=300)
        owner = entry.get("owner")
        owner_name = _clean_text(
            owner.get("name") if isinstance(owner, dict) else "", limit=80
        )
        desc = _clean_text(entry.get("desc"), limit=400)
        if desc == "-":
            desc = ""

        if deadline_monotonic is not None:
            remaining = deadline_monotonic - time.monotonic()
            if remaining < 2.2:
                return stage1, False, False

        vision_summary = ""
        frame_timestamps: tuple[float, ...] = ()
        used_omni_video = False
        invoked_vision = False
        is_mock = isinstance(getattr(self._http_client, "_transport", None), httpx.MockTransport)

        allow_omni = (
            deadline_monotonic is None
            or (deadline_monotonic - time.monotonic()) >= 5.0
        )
        if not is_mock and allow_omni and isinstance(cid, int) and cid > 0:
            video_data_url = await self._fetch_video_clip_data_url(bvid=bvid, cid=cid)
            if video_data_url:
                invoked_vision = True
                vision_summary = await self._analyze_video_with_omni(
                    title=title,
                    owner_name=owner_name,
                    desc=desc,
                    subtitle_excerpt=stage1.subtitle_excerpt,
                    danmaku_highlights=stage1.danmaku_highlights,
                    top_comments=stage1.top_comments,
                    video_data_url=video_data_url,
                )
                if vision_summary:
                    used_omni_video = True

        if not vision_summary:
            frames_task = (
                self._fetch_cropped_videoshot_frames(
                    bvid=bvid,
                    cid=cid,
                    duration=duration,
                    num=_FRAME_MAX,
                )
                if isinstance(cid, int) and cid > 0
                else asyncio.sleep(0, result=())
            )
            cover_url = _cover_url(pic, width=_COVER_WIDTH) if pic else ""
            cover_task = (
                self._fetch_image_data_url(cover_url)
                if cover_url.startswith("https://")
                else asyncio.sleep(0, result=None)
            )
            cropped_frames, cover_data_url = await asyncio.gather(frames_task, cover_task)
            frame_timestamps = tuple(f.got_sec for f in cropped_frames)
            if cropped_frames or cover_data_url:
                invoked_vision = True
                vision_summary = await self._analyze_video_with_vision(
                    title=title,
                    owner_name=owner_name,
                    desc=desc,
                    subtitle_excerpt=stage1.subtitle_excerpt,
                    cover_data_url=cover_data_url,
                    cropped_frames=cropped_frames,
                    danmaku_highlights=stage1.danmaku_highlights,
                    top_comments=stage1.top_comments,
                )

        enrichment = self._compose_enrichment(
            subtitle_excerpt=stage1.subtitle_excerpt,
            vision_summary=vision_summary,
            used_omni_video=used_omni_video,
            frame_timestamps=frame_timestamps,
            danmaku_highlights=stage1.danmaku_highlights,
            top_comments=stage1.top_comments,
        )
        # Mark vision_done when vision succeeded OR there were no visual frames to inspect.
        completed = bool(vision_summary) or not invoked_vision
        return enrichment, invoked_vision, completed

    async def _enrich_single_video(
        self, entry: dict[str, Any], *, bvid: str, allow_vision: bool = True
    ) -> _BilibiliVideoContentEnrichment:
        stage1 = await self._collect_stage1_evidence(entry, bvid=bvid)
        if not (
            allow_vision
            and self._vision_api_key
            and _should_inspect_frames(
                entry=entry, subtitle_excerpt=stage1.subtitle_excerpt
            )
        ):
            return stage1
        enrichment, _, _ = await self._inspect_stage2_vision(
            entry, bvid=bvid, stage1=stage1
        )
        return enrichment

    async def _fetch_subtitle_excerpt(self, *, bvid: str, cid: int) -> str:
        """Fetch Bilibili AI/CC subtitle text (0 vision token cost)."""
        headers = dict(_DEFAULT_HEADERS)
        if self._bili_sessdata:
            headers["Cookie"] = f"SESSDATA={self._bili_sessdata}"
        try:
            resp = await self._http_client.get(
                f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={cid}",
                headers=headers,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return ""
            body = resp.json()
            subtitles = (
                (((body.get("data") or {}).get("subtitle") or {}).get("subtitles") or [])
                if isinstance(body, dict)
                else []
            )
            if not subtitles or not isinstance(subtitles, list):
                return ""
            target: dict[str, Any] | None = None
            for s in subtitles:
                if isinstance(s, dict) and s.get("lan") in ("ai-zh", "zh-CN", "zh", "zh-Hans"):
                    target = s
                    break
            if target is None and isinstance(subtitles[0], dict):
                target = subtitles[0]
            if target is None:
                return ""
            sub_url = _https(str(target.get("subtitle_url") or ""))
            if not sub_url.startswith("https://"):
                return ""
            # Never send SESSDATA cookie to subtitle CDN host
            sub_resp = await self._http_client.get(
                sub_url,
                headers=_image_headers(),
                timeout=6.0,
            )
            if sub_resp.status_code != 200:
                return ""
            sub_data = sub_resp.json()
            raw_items = sub_data.get("body") if isinstance(sub_data, dict) else None
            if not isinstance(raw_items, list) or not raw_items:
                return ""
            lines: list[str] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                content = _clean_text(item.get("content"), limit=80)
                if not content:
                    continue
                if len(content) <= 40 and ("字幕by" in content or "字幕BY" in content):
                    continue
                try:
                    sec = int(float(item.get("from") or 0.0))
                except (TypeError, ValueError):
                    sec = 0
                lines.append(f"[{sec}s]{content}")
            if not lines:
                return ""
            # Sample evenly across the video if the transcript is long
            if len(lines) > 24:
                step = max(1, len(lines) // 24)
                lines = lines[::step][:24]
            return _clean_text(" ".join(lines), limit=700)
        except Exception:
            return ""

    async def _fetch_danmaku_highlights(self, cid: int) -> tuple[str, ...]:
        try:
            resp = await self._http_client.get(
                f"https://comment.bilibili.com/{cid}.xml",
                headers=_DEFAULT_HEADERS,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return ()
            matches = _DANMAKU_PATTERN.findall(resp.text)
            if not matches:
                return ()
            parsed: list[tuple[float, str]] = []
            for p_attr, text in matches:
                cleaned = _clean_text(text, limit=60)
                if not cleaned:
                    continue
                try:
                    ts = float(p_attr.split(",", 1)[0])
                except ValueError:
                    ts = 0.0
                parsed.append((ts, cleaned))
            if not parsed:
                return ()
            parsed.sort(key=lambda item: item[0])
            step = max(1, len(parsed) // 20)
            sampled: list[str] = []
            seen: set[str] = set()
            for ts, text in parsed[::step]:
                if text in seen:
                    continue
                seen.add(text)
                sampled.append(f"[{int(ts)}s]{text}")
                if len(sampled) >= 20:
                    break
            return tuple(sampled)
        except Exception:
            return ()

    async def _fetch_top_comments(self, aid: int) -> tuple[str, ...]:
        try:
            resp = await self._http_client.get(
                f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=2&ps=5",
                headers=_DEFAULT_HEADERS,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return ()
            body = resp.json()
            replies = ((body.get("data") or {}).get("replies") or []) if isinstance(body, dict) else []
            out: list[str] = []
            for item in replies:
                if not isinstance(item, dict):
                    continue
                member = item.get("member")
                content = item.get("content")
                if not isinstance(content, dict):
                    continue
                uname = _clean_text(member.get("uname") if isinstance(member, dict) else "", limit=32)
                raw_msg = _clean_text(content.get("message"), limit=120)
                if not raw_msg:
                    continue
                stripped_text = _BILI_SHORT_EMOJI_PATTERN.sub(
                    "", _BILI_EMOJI_PATTERN.sub("", raw_msg)
                ).strip()
                pictures = content.get("pictures")
                has_pictures = isinstance(pictures, list) and len(pictures) > 0
                # Skip pure emoji comments ("[doge]") or short captions attached
                # to unseen comment-section images ("大会员就是干这个的", "申请支援")
                # that make no sense without viewing the commenter's image.
                if not stripped_text:
                    continue
                if has_pictures and len(stripped_text) < 16:
                    continue
                if "大会员就是干这个" in raw_msg:
                    continue
                msg = _BILI_EMOJI_PATTERN.sub(r"(表情:\1)", raw_msg)
                like = item.get("like")
                like_str = f"(赞{like})" if isinstance(like, int) and like > 0 else ""
                prefix = f"{uname}：" if uname else ""
                out.append(f"{prefix}{msg}{like_str}")
                if len(out) >= 4:
                    break
            return tuple(out)
        except Exception:
            return ()

    async def _fetch_video_clip_data_url(self, *, bvid: str, cid: int) -> str | None:
        """Fetch a low-res 360p MP4 clip (video + audio) for Qwen-Omni inspection."""
        try:
            resp = await self._http_client.get(
                (
                    f"https://api.bilibili.com/x/player/playurl"
                    f"?bvid={bvid}&cid={cid}&qn=16&fnval=1&platform=html5&high_quality=0"
                ),
                headers=_DEFAULT_HEADERS,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return None
            body = resp.json()
            durls = ((body.get("data") or {}).get("durl") or []) if isinstance(body, dict) else []
            if not durls or not isinstance(durls[0], dict):
                return None
            durl = _https(str(durls[0].get("url") or ""))
            size = int(durls[0].get("size") or 0)
            if not durl.startswith("https://"):
                return None
            if 0 < size <= _MAX_VIDEO_DIRECT_BYTES:
                v_resp = await self._http_client.get(
                    durl,
                    headers=_DEFAULT_HEADERS,
                    timeout=12.0,
                )
                if v_resp.status_code == 200 and v_resp.content:
                    if len(v_resp.content) <= _MAX_VIDEO_DIRECT_BYTES:
                        return "data:video/mp4;base64," + base64.b64encode(v_resp.content).decode("ascii")
                    clipped = await asyncio.to_thread(
                        _shared_remux_video_clip_sync,
                        v_resp.content,
                        max_seconds=30,
                        max_output_bytes=_MAX_VIDEO_DIRECT_BYTES,
                    )
                    if clipped:
                        return "data:video/mp4;base64," + base64.b64encode(clipped).decode("ascii")
                return None
            ffmpeg_bin = _find_ffmpeg()
            if not ffmpeg_bin:
                return None
            v_resp = await self._http_client.get(
                durl,
                headers={**_DEFAULT_HEADERS, "Range": f"bytes=0-{_MAX_VIDEO_RANGE_BYTES}"},
                timeout=12.0,
            )
            if v_resp.status_code not in (200, 206) or not v_resp.content:
                return None
            raw_slice = v_resp.content
            clip_bytes = await asyncio.to_thread(
                _shared_remux_video_clip_sync,
                raw_slice,
                ffmpeg_bin=ffmpeg_bin,
                max_seconds=30,
                max_output_bytes=_MAX_VIDEO_DIRECT_BYTES,
            )
            if not clip_bytes:
                return None
            return "data:video/mp4;base64," + base64.b64encode(clip_bytes).decode("ascii")
        except Exception:
            return None

    async def _analyze_video_with_omni(
        self,
        *,
        title: str,
        owner_name: str,
        desc: str,
        video_data_url: str,
        subtitle_excerpt: str = "",
        danmaku_highlights: tuple[str, ...] = (),
        top_comments: tuple[str, ...] = (),
    ) -> str:
        """Use Qwen-Omni on actual video+audio stream plus danmaku/comments for meme & visual decoding."""
        summary = await _shared_analyze_video_clip_with_omni(
            api_key=self._vision_api_key,
            video_data_url=video_data_url,
            title=title,
            author=owner_name,
            desc=desc,
            subtitle_excerpt=subtitle_excerpt,
            danmaku_highlights=danmaku_highlights,
            top_comments=top_comments,
            base_url=self._vision_base_url,
            channel_label="B站视频",
            timeout_seconds=20.0,
        )
        return _clean_text(summary, limit=450) if summary else ""

    async def _fetch_cropped_videoshot_frames(
        self,
        *,
        bvid: str,
        cid: int,
        duration: float,
        num: int = _FRAME_MAX,
    ) -> tuple[_CroppedStoryboardFrame, ...]:
        """Fetch Bilibili storyboard and crop ``num`` 480x270 JPEG tiles (dsh-bili-scroll pattern)."""
        try:
            resp = await self._http_client.get(
                f"https://api.bilibili.com/x/player/videoshot?bvid={bvid}&cid={cid}&index=1",
                headers=_DEFAULT_HEADERS,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return ()
            body = resp.json()
            snap = (body.get("data") or {}) if isinstance(body, dict) else {}
            if not isinstance(snap, dict):
                return ()
            sheets = snap.get("image") or []
            if not isinstance(sheets, list) or not sheets:
                return ()

            covered = duration if duration > 0 else 120.0
            entries = _snapshot_entries(snap, covered)
            if not entries:
                pvdata_url = _https(str(snap.get("pvdata") or ""))
                if pvdata_url.startswith("https://"):
                    pv_resp = await self._http_client.get(
                        pvdata_url,
                        headers=_image_headers(),
                        timeout=6.0,
                    )
                    if pv_resp.status_code == 200:
                        entries = _unpack_pvdata_entries(pv_resp.content)

            if entries:
                story_max = max((e[0] for e in entries), default=0.0)
                if story_max > 0:
                    covered = min(covered, story_max) if duration > 0 else story_max
                n = max(1, min(int(num or _FRAME_MAX), _FRAME_MAX))
                targets = [covered * (i + 1) / (n + 1) for i in range(n)]
                picked: list[tuple[float, float, int]] = []
                seen_tiles: set[int] = set()
                for t in targets:
                    ts, tile = min(entries, key=lambda e: abs(e[0] - t))
                    if tile in seen_tiles:
                        continue
                    seen_tiles.add(tile)
                    picked.append((round(t, 1), round(ts, 1), tile))
            else:
                # Even if both index and pvdata are missing, still crop 3 tiles
                # (start / middle / end) from the first sprite sheet.
                picked = [(0.0, 0.0, 0), (30.0, 30.0, 4), (60.0, 60.0, 8)]

            tw = int(snap.get("img_x_size") or _TILE_W_DEFAULT)
            th = int(snap.get("img_y_size") or _TILE_H_DEFAULT)
            sheet_cache: dict[int, bytes] = {}

            async def _get_sheet(no: int) -> bytes | None:
                if no in sheet_cache:
                    return sheet_cache[no]
                if no < 0 or no >= len(sheets) or not isinstance(sheets[no], str):
                    return None
                sheet_url = _https(sheets[no])
                if not sheet_url.startswith("https://"):
                    return None
                r = await self._http_client.get(
                    sheet_url,
                    headers=_image_headers(),
                    timeout=8.0,
                )
                if r.status_code != 200 or not r.content or len(r.content) > _MAX_IMAGE_BYTES:
                    return None
                sheet_cache[no] = r.content
                return r.content

            first_sheet = await _get_sheet(0)
            if not first_sheet:
                return ()
            first_im = Image.open(io.BytesIO(first_sheet))
            cap = max(1, (first_im.width // tw) * (first_im.height // th))

            out: list[_CroppedStoryboardFrame] = []
            used_positions: set[tuple[int, int]] = set()
            for want_sec, got_sec, tile_idx in picked:
                sheet_no, pos = tile_idx // cap, tile_idx % cap
                sheet_bytes = await _get_sheet(sheet_no)
                if not sheet_bytes:
                    continue
                try:
                    raw_tile = _crop_tile(sheet_bytes, pos, tw, th)
                except Exception:
                    continue
                # Laplacian sharpness selection (dsh-video-storyboard pattern):
                # when the target tile is a dark fade or motion-blurred frame, check
                # immediate neighbor tiles on the same sprite sheet at zero extra HTTP cost.
                base_sharpness = _tile_sharpness(raw_tile)
                if base_sharpness < 18.0:
                    best_tile = raw_tile
                    best_sharp = base_sharpness
                    best_pos = pos
                    for delta in (-1, 1):
                        cand_pos = pos + delta
                        if cand_pos < 0 or cand_pos >= cap or (sheet_no, cand_pos) in used_positions:
                            continue
                        try:
                            cand_bytes = _crop_tile(sheet_bytes, cand_pos, tw, th)
                        except Exception:
                            continue
                        cand_sharp = _tile_sharpness(cand_bytes)
                        if cand_sharp > best_sharp * 1.25 and cand_sharp > 8.0:
                            best_tile = cand_bytes
                            best_sharp = cand_sharp
                            best_pos = cand_pos
                    raw_tile = best_tile
                    pos = best_pos
                used_positions.add((sheet_no, pos))
                if len(raw_tile) > _MAX_IMAGE_BYTES:
                    continue
                out.append(
                    _CroppedStoryboardFrame(
                        want_sec=want_sec,
                        got_sec=got_sec,
                        data_url="data:image/jpeg;base64," + base64.b64encode(raw_tile).decode("ascii"),
                        kb=round(len(raw_tile) / 1024, 1),
                    )
                )
            return tuple(out)
        except Exception:
            return ()

    async def _fetch_image_data_url(self, url: str) -> str | None:
        try:
            resp = await self._http_client.get(
                _https(url),
                headers=_image_headers(),
                timeout=8.0,
            )
            if resp.status_code != 200 or not resp.content or len(resp.content) > _MAX_IMAGE_BYTES:
                return None
            return "data:image/jpeg;base64," + base64.b64encode(resp.content).decode("ascii")
        except Exception:
            return None

    async def _analyze_video_with_vision(
        self,
        *,
        title: str,
        owner_name: str,
        desc: str,
        subtitle_excerpt: str,
        cover_data_url: str | None,
        cropped_frames: tuple[_CroppedStoryboardFrame, ...],
        danmaku_highlights: tuple[str, ...],
        top_comments: tuple[str, ...],
    ) -> str:
        image_urls: list[str] = []
        if cover_data_url:
            image_urls.append(cover_data_url)
        contact_sheet_url = (
            _compose_storyboard_contact_sheet(cropped_frames)
            if len(cropped_frames) >= 2
            else None
        )
        if contact_sheet_url:
            image_urls.append(contact_sheet_url)
        else:
            for frame in cropped_frames:
                image_urls.append(frame.data_url)
        cell_manifest = _build_storyboard_cell_manifest(
            cropped_frames, subtitle_excerpt, danmaku_highlights
        )
        prompt_lines = [
            f"请结合封面、带编号时间轴故事板拼接图（#1~#{len(cropped_frames)}，按时间顺序排列）、标题、弹幕与热评，用160字以内凝练概括这个B站视频《{title}》（UP主：{owner_name}）实际在拍什么或演什么：",
            "（1）先说清画面里的真实人物/动物/物体、关键表情动作与前中后推进、以及画面内花字/P图细节（忽略播放器UI、左上角黄字#编号角标和平台水印，不要逐格报幕流水账）；",
            "（2）如果这是抽象整活、搞笑反转或鬼畜玩梗视频，务必结合下面弹幕与热评点明让人觉得好笑或离谱的核心梗点/反差在哪。",
        ]
        if desc:
            prompt_lines.append(f"UP主简介参考：{desc}")
        if cell_manifest:
            prompt_lines.append(f"分镜时间轴对齐参考：{cell_manifest}")
        elif subtitle_excerpt:
            prompt_lines.append(f"已知字幕片段：{subtitle_excerpt[:300]}")
        if danmaku_highlights and not cell_manifest:
            prompt_lines.append("观众实时弹幕：" + " / ".join(danmaku_highlights[:8]))
        if top_comments:
            prompt_lines.append("高赞神评：" + " / ".join(top_comments[:4]))
        summary = await _shared_analyze_visual_data_urls_with_vision(
            api_key=self._vision_api_key,
            image_data_urls=image_urls,
            prompt_text="\n".join(prompt_lines),
            model=self._vision_model,
            base_url=self._vision_base_url,
            max_tokens=240,
            timeout_seconds=18.0,
        )
        return _clean_text(summary, limit=450) if summary else ""


def _clean_text(value: object, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _format_count(value: object) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def _source_item(
    value: Any,
    *,
    gateway_ref: str,
    signal_kind: str,
    upstream_publisher_ref: str,
    enrichment: _BilibiliVideoContentEnrichment | None = None,
) -> ExternalSignalSourceItem:
    if not isinstance(value, dict):
        raise ValueError("Bilibili popular item must be an object")
    bvid = _clean_text(value.get("bvid"), limit=64)
    if not bvid or not bvid.startswith("BV") or not bvid[2:].isalnum():
        raise ValueError("Bilibili popular item has no valid bvid")
    title = _clean_text(value.get("title"), limit=500)
    if not title:
        raise ValueError("Bilibili popular item has no title")
    pubdate = value.get("pubdate")
    if not isinstance(pubdate, int) or isinstance(pubdate, bool) or pubdate <= 0:
        raise ValueError("Bilibili popular item has no valid pubdate")
    published_at = datetime.fromtimestamp(pubdate, tz=UTC)
    owner = value.get("owner")
    owner_name = _clean_text(owner.get("name") if isinstance(owner, dict) else "", limit=120)
    tname = _clean_text(value.get("tname"), limit=80)
    desc = _clean_text(value.get("desc"), limit=600)
    if desc == "-":
        desc = ""
    rcmd = value.get("rcmd_reason")
    rcmd_reason = _clean_text(rcmd.get("content") if isinstance(rcmd, dict) else "", limit=160)
    stat = value.get("stat") if isinstance(value.get("stat"), dict) else {}
    views = _format_count(stat.get("view"))
    likes = _format_count(stat.get("like"))
    danmaku = _format_count(stat.get("danmaku"))
    canonical_url = f"https://www.bilibili.com/video/{bvid}"

    prefix = f"【{tname}】" if tname else ""
    suffix = f"（UP主：{owner_name}）" if owner_name else ""
    headline = f"{prefix}{title}{suffix}"[:1_000]

    summary_parts: list[str] = [f"B站热门视频《{title}》（BV号：{bvid}）"]
    if owner_name:
        summary_parts.append(f"UP主：{owner_name}")
    if tname:
        summary_parts.append(f"分区：{tname}")
    if rcmd_reason:
        summary_parts.append(f"热门标签：{rcmd_reason}")
    stat_parts = [
        part
        for part in (
            f"播放 {views}" if views else None,
            f"点赞 {likes}" if likes else None,
            f"弹幕 {danmaku}" if danmaku else None,
        )
        if part is not None
    ]
    if stat_parts:
        summary_parts.append("数据：" + " / ".join(stat_parts))
    if desc and desc != title:
        summary_parts.append(f"简介：{desc}")
    if enrichment is not None:
        if enrichment.subtitle_excerpt:
            summary_parts.append(f"字幕原文实读：{enrichment.subtitle_excerpt}")
        if enrichment.vision_summary:
            if "omni_video" in enrichment.inspection_mode:
                summary_parts.append(f"视频画面与声音实看：{enrichment.vision_summary}")
            else:
                summary_parts.append(f"视频内容实看：{enrichment.vision_summary}")
        if enrichment.danmaku_highlights:
            summary_parts.append(
                "时间轴弹幕：" + " / ".join(enrichment.danmaku_highlights[:8])
            )
        if enrichment.top_comments:
            summary_parts.append(
                "高赞神评：" + " ｜ ".join(enrichment.top_comments[:3])
            )
    summary_parts.append(f"链接：{canonical_url}")
    licensed_summary = "；".join(summary_parts)[:8_000]

    return ExternalSignalSourceItem(
        upstream_item_id=f"bvid:{bvid}",
        gateway_ref=gateway_ref,
        upstream_publisher_ref=upstream_publisher_ref,
        signal_kind=signal_kind,
        headline=headline,
        licensed_summary=licensed_summary,
        canonical_url=canonical_url,
        published_at=published_at,
    )


_BVID_PATTERN = re.compile(r"\b(BV1[0-9A-Za-z]{9})\b")
_B23_SHORTLINK_PATTERN = re.compile(r"https?://b23\.tv/([0-9A-Za-z_-]{4,24})")
_INBOUND_BILI_SUMMARY_CACHE: dict[str, str] = {}


async def extract_or_resolve_bvid(
    text: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str | None:
    """Extract a ``BV1...`` ID from text or resolve a ``b23.tv`` short link."""
    if not text:
        return None
    direct = _BVID_PATTERN.search(text)
    if direct is not None:
        return direct.group(1)
    short = _B23_SHORTLINK_PATTERN.search(text)
    if short is None:
        return None
    short_url = f"https://b23.tv/{short.group(1)}"

    async def _resolve(client: httpx.AsyncClient) -> str | None:
        try:
            resp = await client.get(
                short_url,
                headers=_DEFAULT_HEADERS,
                follow_redirects=False,
                timeout=4.0,
            )
            location = str(resp.headers.get("location") or "")
            m = _BVID_PATTERN.search(location)
            return m.group(1) if m is not None else None
        except Exception:
            return None

    if http_client is not None:
        return await _resolve(http_client)
    async with httpx.AsyncClient(trust_env=False) as client:
        return await _resolve(client)


async def inspect_bilibili_video_by_bvid(
    bvid: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    vision_api_key: str | None = None,
    bili_sessdata: str | None = None,
) -> str | None:
    """Fetch metadata + subtitle/frames/danmaku/comments for a user-shared Bilibili video."""
    if not bvid or not bvid.startswith("BV"):
        return None
    cached_summary = _INBOUND_BILI_SUMMARY_CACHE.get(bvid)
    if cached_summary:
        return cached_summary

    async def _inspect(client: httpx.AsyncClient) -> str | None:
        try:
            resp = await client.get(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                headers=_DEFAULT_HEADERS,
                timeout=6.0,
            )
            if resp.status_code != 200:
                return None
            body = resp.json()
            entry = body.get("data") if isinstance(body, dict) and body.get("code") == 0 else None
            if not isinstance(entry, dict):
                return None
            is_mock = isinstance(getattr(client, "_transport", None), httpx.MockTransport)
            effective_vision_key = (
                vision_api_key
                if vision_api_key is not None
                else (os.environ.get("QWEN_API_KEY", "") if not is_mock else "")
            )
            adapter = BilibiliPopularAdapter(
                http_client=client,
                vision_api_key=effective_vision_key,
                bili_sessdata=bili_sessdata,
            )
            cached_loaded = adapter._load_cached_enrichment(bvid)
            enrichment: _BilibiliVideoContentEnrichment | None = None
            vision_done = False
            if cached_loaded is not None:
                enrichment, vision_done = cached_loaded
            if enrichment is None:
                enrichment = await adapter._enrich_single_video(entry, bvid=bvid)
                vision_done = bool(enrichment.vision_summary) or not _should_inspect_frames(
                    entry=entry, subtitle_excerpt=enrichment.subtitle_excerpt
                )
            elif (
                not vision_done
                and effective_vision_key
                and _should_inspect_frames(
                    entry=entry, subtitle_excerpt=enrichment.subtitle_excerpt
                )
            ):
                upgraded, _, done_now = await adapter._inspect_stage2_vision(
                    entry, bvid=bvid, stage1=enrichment
                )
                enrichment = upgraded
                vision_done = done_now
            if enrichment.inspection_mode != "card_only":
                adapter._save_cached_enrichment(
                    bvid, enrichment, vision_done=vision_done
                )
            if not isinstance(entry.get("pubdate"), int) or entry.get("pubdate", 0) <= 0:
                entry = {**entry, "pubdate": 1}
            item = _source_item(
                entry,
                gateway_ref="bilibili-api:view",
                signal_kind="bilibili_shared_video",
                upstream_publisher_ref="publisher:bilibili",
                enrichment=enrichment,
            )
            if len(_INBOUND_BILI_SUMMARY_CACHE) >= _MAX_CACHE_ENTRIES:
                _INBOUND_BILI_SUMMARY_CACHE.pop(next(iter(_INBOUND_BILI_SUMMARY_CACHE)))
            _INBOUND_BILI_SUMMARY_CACHE[bvid] = item.licensed_summary
            return item.licensed_summary
        except Exception:
            return None

    if http_client is not None:
        return await _inspect(http_client)
    async with httpx.AsyncClient(trust_env=False) as client:
        return await _inspect(client)


async def enrich_qq_fragment_with_bilibili_video(
    fragment: Any,
    *,
    http_client: httpx.AsyncClient | None = None,
    vision_api_key: str | None = None,
    bili_sessdata: str | None = None,
) -> Any:
    """When an inbound QQ fragment carries a Bilibili video link/card, append real video inspection."""
    from dataclasses import replace

    text = getattr(fragment, "text", None)
    if not isinstance(text, str) or not text:
        return fragment
    if "【对方分享的B站视频实看：" in text:
        return fragment
    if "BV1" not in text and "b23.tv/" not in text:
        return fragment
    bvid = await extract_or_resolve_bvid(text, http_client=http_client)
    if not bvid:
        return fragment
    summary = await inspect_bilibili_video_by_bvid(
        bvid,
        http_client=http_client,
        vision_api_key=vision_api_key,
        bili_sessdata=bili_sessdata,
    )
    if not summary:
        return fragment
    enriched_text = f"{text}\n【对方分享的B站视频实看：{summary}】"[:12_000]
    return replace(fragment, text=enriched_text)


__all__ = [
    "BILIBILI_POPULAR_URL",
    "BilibiliPopularAdapter",
    "_build_storyboard_cell_manifest",
    "_compose_storyboard_contact_sheet",
    "_cover_url",
    "_crop_tile",
    "_https",
    "_image_headers",
    "_should_inspect_frames",
    "_snapshot_entries",
    "_tile_sharpness",
    "_unpack_pvdata_entries",
    "enrich_qq_fragment_with_bilibili_video",
    "extract_or_resolve_bvid",
    "inspect_bilibili_video_by_bvid",
]
