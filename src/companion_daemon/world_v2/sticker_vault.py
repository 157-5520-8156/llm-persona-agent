from __future__ import annotations
import base64
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Sequence
import httpx
from PIL import Image, ImageDraw, ImageFont
from .qq_attachment_archive import (
    QQAttachmentArchive,
    default_qq_attachment_archive,
    sniff_image_media_type,
)
_LOG = logging.getLogger(__name__)
_VAULT_LOCK = threading.RLock()
_DEFAULT_VAULT_DIR = Path("data/sticker_vault")
_MAX_HARVESTED_MEMES = 24
_MAX_STICKER_IMAGE_BYTES = 4 * 1024 * 1024
_MEME_ID_PATTERN = re.compile(r"^meme:[a-z0-9_-]{1,64}$")
_QUOTED_TEXT_IN_LABEL_RE = re.compile(r"(?:配字|文字|写着)[：:\s]*[“\"]([^”\"]{1,24})[”\"]")
_NOISY_VISION_PREFIX_RE = re.compile(
    r"^(?:静态表情包|动态表情包|这是一张|画面中?呈现(?:一个|一只|一幅)?|呈现(?:一个|一只)?|图中(?:是|有|展示)?|表情包)[：:\s]*"
)
def _sanitize_vault_text(value: object, *, max_len: int) -> str:
    text = " ".join(str(value or "").replace("「", "“").replace("」", "”").split()).strip()
    if len(text) <= max_len:
        return text
    return text[:max_len].rstrip()
@dataclass(frozen=True, slots=True)
class StickerVaultEntry:
    option_id: str
    label: str
    filename: str
    source: str = "builtin"
    sticker_note: str = ""
    mood_tag: str = ""
    source_attachment_ref: str = ""
    collected_at: str = ""
    use_count: int = 0
    last_used_at: str = ""
BUILTIN_MEME_ENTRIES: tuple[StickerVaultEntry, ...] = (
    StickerVaultEntry(
        option_id="meme:cat_peek",
        label="猫猫探头[画面:小猫从墙角悄悄探出半个脑袋睁圆眼睛张望]",
        filename="cat_peek.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_eyeroll",
        label="猫猫无语翻白眼[画面:小猫半耷拉眼皮翻白眼]",
        filename="cat_eyeroll.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_slump",
        label="猫猫瘫倒[画面:小猫四仰八叉瘫成一张猫饼]",
        filename="cat_slump.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_sigh",
        label="猫猫叹气[画面:小猫垂着耳朵低头吐出一口小白气]",
        filename="cat_sigh.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_smug",
        label="猫猫偷笑[画面:小猫捂嘴弯眼偷笑露出小虎牙]",
        filename="cat_smug.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_wronged",
        label="猫猫委屈[画面:小猫飞机耳眼眶含泪低头瘪嘴]",
        filename="cat_wronged.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_question",
        label="猫猫问号[画面:小猫歪着脑袋满脸茫然头顶三个问号]",
        filename="cat_question.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_bonk",
        label="猫猫举锤·敲打[画面:小猫举起玩具小锤子]",
        filename="cat_bonk.png",
    ),
)
def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    )
    for candidate in candidates:
        path = Path(candidate)
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()
def _draw_centered_caption(
    draw: ImageDraw.ImageDraw,
    *,
    text: str,
    y: int,
    width: int = 360,
    font_size: int = 36,
    fill: tuple[int, int, int] = (20, 20, 20),
    stroke_fill: tuple[int, int, int] = (255, 255, 255),
) -> None:
    font = _load_cjk_font(font_size)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=3)
    text_w = bbox[2] - bbox[0]
    x = max(12, (width - text_w) // 2)
    draw.text(
        (x, y),
        text,
        font=font,
        fill=fill,
        stroke_width=3,
        stroke_fill=stroke_fill,
    )
def _render_builtin_meme_png(option_id: str, target_path: Path) -> None:
    img = Image.new("RGBA", (360, 360), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    if option_id == "meme:tieba_sweat":
        draw.ellipse((45, 35, 315, 295), fill=(255, 214, 51), outline=(180, 125, 10), width=6)
        draw.arc((85, 80, 155, 125), start=200, end=340, fill=(90, 55, 10), width=6)
        draw.arc((205, 80, 275, 125), start=200, end=340, fill=(90, 55, 10), width=6)
        draw.ellipse((95, 115, 150, 150), fill=(255, 255, 255), outline=(70, 45, 10), width=4)
        draw.ellipse((210, 115, 265, 150), fill=(255, 255, 255), outline=(70, 45, 10), width=4)
        draw.ellipse((118, 122, 142, 144), fill=(35, 25, 10))
        draw.ellipse((232, 122, 256, 144), fill=(35, 25, 10))
        draw.chord((95, 165, 265, 260), start=0, end=180, fill=(175, 45, 45), outline=(90, 45, 10), width=5)
        draw.rectangle((108, 168, 252, 192), fill=(255, 255, 255), outline=(90, 45, 10), width=3)
        draw.polygon([(285, 52), (258, 118), (312, 118)], fill=(70, 175, 255))
        draw.ellipse((258, 98, 312, 152), fill=(70, 175, 255), outline=(25, 105, 190), width=4)
        _draw_centered_caption(draw, text="呃呃…你没事吧", y=302, font_size=34)
    elif option_id == "meme:tieba_huaji":
        draw.ellipse((45, 35, 315, 295), fill=(255, 218, 68), outline=(180, 125, 10), width=6)
        draw.arc((75, 65, 155, 110), start=190, end=350, fill=(80, 50, 10), width=5)
        draw.arc((205, 65, 285, 110), start=190, end=350, fill=(80, 50, 10), width=5)
        draw.rounded_rectangle((80, 112, 162, 138), radius=12, fill=(255, 255, 255), outline=(80, 50, 10), width=4)
        draw.rounded_rectangle((198, 112, 280, 138), radius=12, fill=(255, 255, 255), outline=(80, 50, 10), width=4)
        draw.ellipse((132, 115, 156, 135), fill=(30, 20, 10))
        draw.ellipse((250, 115, 274, 135), fill=(30, 20, 10))
        draw.ellipse((68, 145, 118, 172), fill=(255, 135, 145))
        draw.ellipse((242, 145, 292, 172), fill=(255, 135, 145))
        draw.arc((90, 135, 270, 255), start=15, end=165, fill=(90, 45, 10), width=6)
        _draw_centered_caption(draw, text="懂的都懂", y=302, font_size=36)
    elif option_id in {"meme:panda_jile", "meme:panda_sip_tea"}:
        draw.ellipse((55, 30, 120, 95), fill=(20, 20, 20))
        draw.ellipse((240, 30, 305, 95), fill=(20, 20, 20))
        draw.ellipse((55, 45, 305, 275), fill=(255, 255, 255), outline=(20, 20, 20), width=6)
        draw.ellipse((95, 85, 265, 245), fill=(250, 250, 250), outline=(40, 40, 40), width=3)
        draw.ellipse((110, 110, 165, 150), fill=(25, 25, 25))
        draw.ellipse((195, 110, 250, 150), fill=(25, 25, 25))
        draw.ellipse((132, 122, 148, 138), fill=(255, 255, 255))
        draw.ellipse((218, 122, 234, 138), fill=(255, 255, 255))
        draw.polygon([(180, 152), (170, 168), (190, 168)], fill=(25, 25, 25))
        if option_id == "meme:panda_jile":
            draw.chord((125, 175, 235, 230), start=0, end=180, fill=(255, 255, 255), outline=(20, 20, 20), width=4)
            draw.line((135, 198, 225, 198), fill=(20, 20, 20), width=3)
            draw.rounded_rectangle((225, 215, 320, 265), radius=18, fill=(255, 255, 255), outline=(20, 20, 20), width=5)
            draw.ellipse((200, 210, 255, 268), fill=(255, 255, 255), outline=(20, 20, 20), width=5)
            _draw_centered_caption(draw, text="急了急了", y=296, font_size=40)
        else:
            draw.arc((145, 175, 215, 205), start=10, end=170, fill=(20, 20, 20), width=4)
            draw.rounded_rectangle((145, 212, 220, 272), radius=10, fill=(220, 240, 255), outline=(20, 20, 20), width=4)
            draw.arc((205, 222, 240, 260), start=270, end=90, fill=(20, 20, 20), width=4)
            _draw_centered_caption(draw, text="静静看你装", y=296, font_size=36)
    else:
        bg_colors = {
            "meme:cat_peek": (252, 249, 242),
            "meme:cat_eyeroll": (245, 246, 250),
            "meme:cat_slump": (244, 247, 244),
            "meme:cat_sigh": (242, 245, 250),
            "meme:cat_smug": (255, 248, 238),
            "meme:cat_bonk": (255, 242, 242),
            "meme:cat_wronged": (240, 248, 255),
            "meme:cat_question": (254, 250, 238),
        }
        draw.rectangle((0, 0, 360, 360), fill=bg_colors.get(option_id, (250, 250, 250)))
        if option_id == "meme:cat_peek":
            draw.rectangle((0, 0, 110, 360), fill=(215, 205, 192), outline=(60, 45, 35), width=5)
            draw.polygon([(125, 130), (145, 42), (210, 88)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.polygon([(315, 130), (295, 42), (235, 88)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.ellipse((105, 76, 330, 276), fill=(250, 238, 220), outline=(60, 45, 35), width=5)
            draw.ellipse((148, 124, 198, 174), fill=(35, 30, 25))
            draw.ellipse((238, 124, 288, 174), fill=(35, 30, 25))
            draw.ellipse((158, 132, 176, 150), fill=(255, 255, 255))
            draw.ellipse((248, 132, 266, 150), fill=(255, 255, 255))
            draw.polygon([(210, 180), (226, 180), (218, 192)], fill=(245, 145, 155))
            draw.ellipse((85, 165, 135, 205), fill=(250, 238, 220), outline=(60, 45, 35), width=4)
            draw.ellipse((85, 220, 135, 260), fill=(250, 238, 220), outline=(60, 45, 35), width=4)
            _draw_centered_caption(draw, text="暗中观察…", y=296, font_size=36)
        elif option_id == "meme:cat_slump":
            draw.polygon([(60, 175), (78, 122), (132, 158)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.polygon([(300, 175), (282, 122), (228, 158)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.ellipse((35, 145, 325, 275), fill=(250, 238, 220), outline=(60, 45, 35), width=5)
            draw.line((102, 195, 152, 195), fill=(60, 45, 35), width=5)
            draw.line((208, 195, 258, 195), fill=(60, 45, 35), width=5)
            draw.polygon([(172, 208), (188, 208), (180, 218)], fill=(245, 145, 155))
            draw.ellipse((255, 65, 305, 108), fill=(255, 255, 255), outline=(140, 140, 150), width=3)
            draw.line((242, 130, 265, 105), fill=(140, 140, 150), width=3)
            _draw_centered_caption(draw, text="彻底瘫倒…勿扰", y=296, font_size=35)
        else:
            draw.polygon([(65, 125), (85, 38), (155, 85)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.polygon([(295, 125), (275, 38), (205, 85)], fill=(242, 222, 195), outline=(60, 45, 35), width=5)
            draw.polygon([(82, 112), (92, 58), (140, 88)], fill=(255, 185, 190))
            draw.polygon([(278, 112), (268, 58), (220, 88)], fill=(255, 185, 190))
            draw.ellipse((55, 72, 305, 282), fill=(250, 238, 220), outline=(60, 45, 35), width=5)
            draw.polygon([(172, 178), (188, 178), (180, 190)], fill=(245, 145, 155))
            draw.line((50, 180, 95, 185), fill=(80, 65, 55), width=3)
            draw.line((50, 200, 95, 198), fill=(80, 65, 55), width=3)
            draw.line((265, 185, 310, 180), fill=(80, 65, 55), width=3)
            draw.line((265, 198, 310, 200), fill=(80, 65, 55), width=3)
            if option_id == "meme:cat_eyeroll":
                draw.ellipse((100, 122, 155, 168), fill=(255, 255, 255), outline=(60, 45, 35), width=4)
                draw.ellipse((205, 122, 260, 168), fill=(255, 255, 255), outline=(60, 45, 35), width=4)
                draw.ellipse((118, 120, 140, 142), fill=(35, 30, 25))
                draw.ellipse((223, 120, 245, 142), fill=(35, 30, 25))
                draw.line((98, 132, 158, 132), fill=(60, 45, 35), width=5)
                draw.line((203, 132, 263, 132), fill=(60, 45, 35), width=5)
                draw.line((158, 212, 202, 210), fill=(60, 45, 35), width=5)
                _draw_centered_caption(draw, text="无语凝噎…", y=296, font_size=36)
            elif option_id == "meme:cat_sigh":
                draw.arc((98, 132, 158, 165), start=15, end=170, fill=(60, 45, 35), width=5)
                draw.arc((202, 132, 262, 165), start=10, end=165, fill=(60, 45, 35), width=5)
                draw.arc((158, 208, 202, 228), start=195, end=345, fill=(60, 45, 35), width=4)
                draw.ellipse((230, 195, 315, 242), fill=(255, 255, 255), outline=(130, 145, 165), width=3)
                _draw_centered_caption(draw, text="唉…心累", y=296, font_size=36)
            elif option_id == "meme:cat_smug":
                draw.arc((98, 125, 158, 160), start=190, end=355, fill=(60, 45, 35), width=5)
                draw.arc((202, 125, 262, 160), start=185, end=350, fill=(60, 45, 35), width=5)
                draw.arc((145, 185, 225, 230), start=10, end=145, fill=(60, 45, 35), width=5)
                _draw_centered_caption(draw, text="噗…偷笑", y=296, font_size=36)
            elif option_id == "meme:cat_question":
                draw.ellipse((104, 125, 152, 173), fill=(35, 30, 25))
                draw.ellipse((208, 125, 256, 173), fill=(35, 30, 25))
                draw.ellipse((116, 134, 132, 150), fill=(255, 255, 255))
                draw.ellipse((220, 134, 236, 150), fill=(255, 255, 255))
                draw.ellipse((172, 208, 188, 222), outline=(60, 45, 35), width=4)
                _draw_centered_caption(draw, text="？ ？ ？", y=12, font_size=42, fill=(195, 45, 45))
                _draw_centered_caption(draw, text="猫猫问号", y=296, font_size=36)
            elif option_id == "meme:cat_bonk":
                draw.line((98, 118, 155, 135), fill=(60, 45, 35), width=6)
                draw.line((262, 118, 205, 135), fill=(60, 45, 35), width=6)
                draw.ellipse((110, 132, 148, 168), fill=(40, 30, 25))
                draw.ellipse((212, 132, 250, 168), fill=(40, 30, 25))
                draw.arc((155, 198, 205, 230), start=190, end=350, fill=(60, 45, 35), width=5)
                draw.line((270, 250, 315, 135), fill=(140, 90, 45), width=10)
                draw.rounded_rectangle((265, 85, 350, 145), radius=12, fill=(235, 85, 85), outline=(60, 45, 35), width=4)
                _draw_centered_caption(draw, text="再皮一下试试", y=296, font_size=36)
            else:
                draw.ellipse((100, 122, 158, 178), fill=(35, 30, 25))
                draw.ellipse((202, 122, 260, 178), fill=(35, 30, 25))
                draw.ellipse((110, 130, 132, 152), fill=(255, 255, 255))
                draw.ellipse((212, 130, 234, 152), fill=(255, 255, 255))
                draw.ellipse((98, 168, 125, 205), fill=(95, 190, 255))
                draw.ellipse((235, 168, 262, 205), fill=(95, 190, 255))
                draw.arc((155, 205, 205, 232), start=195, end=345, fill=(60, 45, 35), width=4)
                _draw_centered_caption(draw, text="委屈巴巴…", y=296, font_size=36)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(target_path, format="PNG", optimize=True)
def _parse_catalog_entries(
    raw: object,
    *,
    images_dir: Path | None = None,
) -> tuple[dict[str, tuple[int, str]], list[StickerVaultEntry]]:
    builtin_usage: dict[str, tuple[int, str]] = {}
    harvested_by_id: dict[str, StickerVaultEntry] = {}
    harvested_order: list[str] = []
    if not isinstance(raw, list):
        return builtin_usage, []
    for item in raw:
        if not isinstance(item, dict):
            continue
        oid = str(item.get("option_id") or "").strip()
        label = _sanitize_vault_text(item.get("label") or "", max_len=120)
        filename = str(item.get("filename") or "").strip()
        source = str(item.get("source") or "harvested").strip()
        sticker_note = _sanitize_vault_text(item.get("sticker_note") or "", max_len=64)
        mood_tag = _sanitize_vault_text(item.get("mood_tag") or "", max_len=24)
        source_attachment_ref = str(item.get("source_attachment_ref") or "").strip()[:512]
        collected_at = str(item.get("collected_at") or "").strip()[:64]
        raw_use_count = item.get("use_count")
        use_count = raw_use_count if isinstance(raw_use_count, int) and not isinstance(raw_use_count, bool) and raw_use_count >= 0 else 0
        last_used_at = str(item.get("last_used_at") or "").strip()[:64]
        if source == "builtin":
            if oid and (use_count > 0 or last_used_at):
                builtin_usage[oid] = (use_count, last_used_at)
            continue
        if "【潜台词" in label:
            head = label.split("【潜台词", 1)[0].rstrip(" ]")
            label = f"{head}]" if head.startswith("收存表情包[") else head
        if (
            _MEME_ID_PATTERN.match(oid)
            and label
            and filename
            and (images_dir is None or (images_dir / filename).exists())
        ):
            if oid in harvested_by_id:
                harvested_order = [x for x in harvested_order if x != oid]
            harvested_order.append(oid)
            harvested_by_id[oid] = StickerVaultEntry(
                option_id=oid,
                label=label[:120],
                filename=filename,
                source=source,
                sticker_note=sticker_note,
                mood_tag=mood_tag,
                source_attachment_ref=source_attachment_ref,
                collected_at=collected_at,
                use_count=use_count,
                last_used_at=last_used_at,
            )
    return builtin_usage, [harvested_by_id[oid] for oid in harvested_order]
def _trim_non_builtin_entries(entries: list[StickerVaultEntry]) -> list[StickerVaultEntry]:
    if len(entries) <= _MAX_HARVESTED_MEMES:
        return list(entries)
    character_collected = [e for e in entries if e.source == "collected_by_character"]
    auto_harvested = [e for e in entries if e.source != "collected_by_character"]
    keep_collected = character_collected[-_MAX_HARVESTED_MEMES:]
    remaining_slots = max(0, _MAX_HARVESTED_MEMES - len(keep_collected))
    keep_auto = auto_harvested[-remaining_slots:] if remaining_slots > 0 else []
    keep_ids = {e.option_id for e in keep_collected} | {e.option_id for e in keep_auto}
    return [e for e in entries if e.option_id in keep_ids]
def read_sticker_vault_entries(
    vault_dir: Path = _DEFAULT_VAULT_DIR,
) -> tuple[StickerVaultEntry, ...]:
    catalog_path = vault_dir / "catalog.json"
    images_dir = vault_dir / "images"
    builtin_usage: dict[str, tuple[int, str]] = {}
    harvested: list[StickerVaultEntry] = []
    if catalog_path.is_file():
        try:
            raw = json.loads(catalog_path.read_text(encoding="utf-8"))
            builtin_usage, harvested = _parse_catalog_entries(raw, images_dir=images_dir)
        except Exception:
            _LOG.debug("failed reading sticker_vault catalog.json (read-only)", exc_info=True)
    builtins = [
        replace(
            entry,
            use_count=builtin_usage.get(entry.option_id, (0, ""))[0],
            last_used_at=builtin_usage.get(entry.option_id, (0, ""))[1],
        )
        for entry in BUILTIN_MEME_ENTRIES
    ]
    return tuple([*builtins, *_trim_non_builtin_entries(harvested)])
def ensure_sticker_vault_ready(vault_dir: Path = _DEFAULT_VAULT_DIR) -> list[StickerVaultEntry]:
    with _VAULT_LOCK:
        images_dir = vault_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        catalog_path = vault_dir / "catalog.json"
        for entry in BUILTIN_MEME_ENTRIES:
            image_path = images_dir / entry.filename
            if not image_path.exists() or image_path.stat().st_size == 0:
                try:
                    _render_builtin_meme_png(entry.option_id, image_path)
                except Exception:
                    _LOG.warning("failed rendering builtin meme %s", entry.option_id, exc_info=True)
        builtin_usage: dict[str, tuple[int, str]] = {}
        harvested: list[StickerVaultEntry] = []
        if catalog_path.exists():
            try:
                raw = json.loads(catalog_path.read_text(encoding="utf-8"))
                builtin_usage, harvested = _parse_catalog_entries(raw, images_dir=images_dir)
            except Exception:
                _LOG.warning("failed reading sticker_vault catalog.json", exc_info=True)
        builtins = [
            replace(
                entry,
                use_count=builtin_usage.get(entry.option_id, (0, ""))[0],
                last_used_at=builtin_usage.get(entry.option_id, (0, ""))[1],
            )
            for entry in BUILTIN_MEME_ENTRIES
        ]
        entries = [*builtins, *_trim_non_builtin_entries(harvested)]
        _write_catalog_unlocked(catalog_path, entries)
        return entries
def _write_catalog_unlocked(catalog_path: Path, entries: list[StickerVaultEntry]) -> None:
    payload = []
    for item in entries:
        row: dict[str, Any] = {
            "option_id": item.option_id,
            "label": item.label,
            "filename": item.filename,
            "source": item.source,
        }
        if item.sticker_note:
            row["sticker_note"] = item.sticker_note
        if item.mood_tag:
            row["mood_tag"] = item.mood_tag
        if item.source_attachment_ref:
            row["source_attachment_ref"] = item.source_attachment_ref
        if item.collected_at:
            row["collected_at"] = item.collected_at
        if item.use_count > 0:
            row["use_count"] = item.use_count
        if item.last_used_at:
            row["last_used_at"] = item.last_used_at
        payload.append(row)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    scratch = catalog_path.with_name(f"{catalog_path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    scratch.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    try:
        scratch.replace(catalog_path)
    except OSError:
        scratch.unlink(missing_ok=True)
        raise
def _append_collection_audit_unlocked(vault_dir: Path, record: dict[str, object]) -> None:
    audit_path = vault_dir / "collection_audit.jsonl"
    try:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        _LOG.debug("failed appending sticker collection audit line", exc_info=True)
def sticker_vault_option_tuples(
    vault_dir: Path = _DEFAULT_VAULT_DIR,
) -> tuple[tuple[str, str], ...]:
    entries = ensure_sticker_vault_ready(vault_dir)
    return tuple((item.option_id, item.label[:120]) for item in entries)
def is_valid_sticker_vault_id(
    sticker_id: str,
    *,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
) -> bool:
    if not isinstance(sticker_id, str) or not _MEME_ID_PATTERN.match(sticker_id):
        return False
    return resolve_sticker_vault_image_path(sticker_id, vault_dir=vault_dir) is not None
def resolve_sticker_vault_image_path(
    sticker_id: str,
    *,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
) -> Path | None:
    if not isinstance(sticker_id, str) or not _MEME_ID_PATTERN.match(sticker_id):
        return None
    entries = ensure_sticker_vault_ready(vault_dir)
    images_dir = vault_dir / "images"
    for item in entries:
        if item.option_id == sticker_id:
            candidate = images_dir / item.filename
            if candidate.exists() and candidate.is_file():
                return candidate
    return None
def _decode_image_bytes(
    *,
    source_image_ref: str,
    archive: QQAttachmentArchive | None = None,
    archive_root: Path | None = None,
    data_url: str | None = None,
) -> bytes | None:
    if isinstance(data_url, str) and data_url.startswith("data:image/") and ";base64," in data_url:
        try:
            _, encoded = data_url.split(";base64,", 1)
            raw = base64.b64decode(encoded, validate=False)
            return raw if raw else None
        except Exception:
            return None
    if not isinstance(source_image_ref, str) or not source_image_ref.strip():
        return None
    resolved_archive = archive or default_qq_attachment_archive(archive_root)
    try:
        return resolved_archive.read(source_image_ref.strip())
    except ValueError:
        return None
def collect_sticker_from_attachment(
    *,
    source_image_ref: str,
    sticker_note: str,
    mood_tag: str = "",
    vl_description: str = "",
    archive: QQAttachmentArchive | None = None,
    archive_root: Path | None = None,
    data_url: str | None = None,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
    collected_at: str | None = None,
) -> StickerVaultEntry | None:
    ref = str(source_image_ref or "").strip()
    clean_note = _sanitize_vault_text(sticker_note, max_len=64)
    clean_mood = _sanitize_vault_text(mood_tag, max_len=24)
    clean_vl = _sanitize_vault_text(vl_description, max_len=64)
    if not ref or not clean_note:
        return None
    raw_bytes = _decode_image_bytes(
        source_image_ref=ref,
        archive=archive,
        archive_root=archive_root,
        data_url=data_url,
    )
    if not raw_bytes or len(raw_bytes) > _MAX_STICKER_IMAGE_BYTES:
        return None
    media_type = sniff_image_media_type(raw_bytes)
    if media_type is None:
        return None
    is_gif = media_type == "image/gif"
    content_hash = hashlib.sha256(raw_bytes).hexdigest()[:10]
    canon_data_url = f"data:{media_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    harvest_input_hash = "sha256:" + hashlib.sha256(canon_data_url.encode("utf-8")).hexdigest()
    harvest_legacy_id = f"meme:user_{hashlib.sha256(harvest_input_hash.encode('utf-8')).hexdigest()[:10]}"
    default_option_id = f"meme:user_{content_hash}"
    timestamp = str(collected_at or datetime.now(UTC).isoformat()).strip()[:64]
    with _VAULT_LOCK:
        entries = ensure_sticker_vault_ready(vault_dir)
        images_dir = vault_dir / "images"
        existing: StickerVaultEntry | None = None
        for item in entries:
            if item.source == "builtin":
                continue
            if (
                (item.source_attachment_ref and item.source_attachment_ref == ref)
                or item.option_id == default_option_id
                or item.option_id == harvest_legacy_id
            ):
                existing = item
                break
        option_id = existing.option_id if existing is not None else default_option_id
        ext = "gif" if is_gif else "png"
        filename = existing.filename if (existing is not None and (images_dir / existing.filename).exists()) else f"{option_id.removeprefix('meme:')}.{ext}"
        target_path = images_dir / filename
        if not target_path.exists():
            try:
                if is_gif:
                    target_path.write_bytes(raw_bytes)
                else:
                    with Image.open(io.BytesIO(raw_bytes)) as im:
                        im.thumbnail((420, 420))
                        im.convert("RGBA").save(target_path, format="PNG", optimize=True)
            except Exception:
                _LOG.debug("collected sticker image bytes could not be saved", exc_info=True)
                return None
        note_core = f"{clean_mood}·{clean_note}" if clean_mood else clean_note
        label = f"自存[{note_core}]"
        if clean_vl:
            vl_short = _NOISY_VISION_PREFIX_RE.sub("", clean_vl.split("【潜台词", 1)[0]).strip(" 。；;")
            if vl_short and len(label) + len(vl_short) + 6 <= 120:
                label = f"{label}[画面:{vl_short}]"
        label = label[:120]
        new_entry = StickerVaultEntry(
            option_id=option_id,
            label=label,
            filename=filename,
            source="collected_by_character",
            sticker_note=clean_note,
            mood_tag=clean_mood,
            source_attachment_ref=ref,
            collected_at=timestamp,
            use_count=existing.use_count if existing is not None else 0,
            last_used_at=existing.last_used_at if existing is not None else "",
        )
        builtins = [item for item in entries if item.source == "builtin"]
        non_builtins = [
            item
            for item in entries
            if item.source != "builtin" and item.option_id != option_id
        ]
        non_builtins.append(new_entry)
        updated = [*builtins, *_trim_non_builtin_entries(non_builtins)]
        _write_catalog_unlocked(vault_dir / "catalog.json", updated)
        _append_collection_audit_unlocked(
            vault_dir,
            {
                "event": "collect_sticker",
                "option_id": option_id,
                "source_attachment_ref": ref,
                "sticker_note": clean_note,
                "mood_tag": clean_mood,
                "collected_at": timestamp,
                "upgraded_existing": existing is not None,
            },
        )
        return new_entry
def record_sticker_usage(
    sticker_id: str,
    *,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
    used_at: str | None = None,
) -> bool:
    if not isinstance(sticker_id, str) or not _MEME_ID_PATTERN.match(sticker_id):
        return False
    timestamp = str(used_at or datetime.now(UTC).isoformat()).strip()[:64]
    with _VAULT_LOCK:
        entries = ensure_sticker_vault_ready(vault_dir)
        matched = False
        updated: list[StickerVaultEntry] = []
        for item in entries:
            if item.option_id == sticker_id:
                matched = True
                updated.append(
                    replace(
                        item,
                        use_count=item.use_count + 1,
                        last_used_at=timestamp,
                    )
                )
            else:
                updated.append(item)
        if not matched:
            return False
        _write_catalog_unlocked(vault_dir / "catalog.json", updated)
        return True
def select_bounded_sticker_palette(
    entries: Sequence[StickerVaultEntry] | None = None,
    *,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
    rotation_seed: str = "",
    max_total: int = 12,
    max_collected_recent: int = 4,
    max_frequent: int = 3,
    max_exploration: int = 3,
) -> tuple[StickerVaultEntry, ...]:
    pool = list(entries) if entries is not None else list(read_sticker_vault_entries(vault_dir))
    if max_total <= 0 or not pool:
        return ()
    selected: list[StickerVaultEntry] = []
    seen_ids: set[str] = set()
    def _add(item: StickerVaultEntry) -> bool:
        if item.option_id in seen_ids or len(selected) >= max_total:
            return False
        seen_ids.add(item.option_id)
        selected.append(item)
        return True
    # 1. Newly collected user stickers (character-collected first, then harvested, newest first).
    indexed_non_builtins = [
        (idx, item) for idx, item in enumerate(pool) if item.source != "builtin"
    ]
    collected_sorted = sorted(
        indexed_non_builtins,
        key=lambda pair: (
            1 if pair[1].source == "collected_by_character" else 0,
            pair[1].collected_at,
            pair[0],
        ),
        reverse=True,
    )
    collected_added = 0
    for _, item in collected_sorted:
        if collected_added >= max_collected_recent or len(selected) >= max_total:
            break
        if _add(item):
            collected_added += 1
    # 2. Frequently used stickers.
    frequent_candidates = [
        item for item in pool if item.option_id not in seen_ids and item.use_count > 0
    ]
    frequent_candidates.sort(key=lambda item: item.option_id)
    frequent_candidates.sort(key=lambda item: item.last_used_at, reverse=True)
    frequent_candidates.sort(key=lambda item: item.use_count, reverse=True)
    frequent_added = 0
    for item in frequent_candidates:
        if frequent_added >= max_frequent or len(selected) >= max_total:
            break
        if _add(item):
            frequent_added += 1
    # 3. Deterministic light exploration rotation over remaining items.
    remaining = [item for item in pool if item.option_id not in seen_ids]
    if remaining and max_exploration > 0 and len(selected) < max_total:
        rotated = sorted(
            remaining,
            key=lambda item: hashlib.sha256(
                f"{rotation_seed}|{item.option_id}".encode("utf-8")
            ).hexdigest(),
        )
        explore_added = 0
        for item in rotated:
            if explore_added >= max_exploration or len(selected) >= max_total:
                break
            if _add(item):
                explore_added += 1
    # 4. Backfill up to max_total (preserving canonical builtin order first).
    if len(selected) < max_total:
        for item in pool:
            if item.source == "builtin" and item.option_id not in seen_ids:
                if not _add(item) or len(selected) >= max_total:
                    break
    if len(selected) < max_total:
        for item in pool:
            if item.option_id not in seen_ids:
                if not _add(item) or len(selected) >= max_total:
                    break
    return tuple(selected)
def format_sticker_palette_entry(entry: StickerVaultEntry) -> str:
    oid = entry.option_id.strip()
    if entry.sticker_note:
        note = _sanitize_vault_text(entry.sticker_note, max_len=28)
        mood = _sanitize_vault_text(entry.mood_tag, max_len=12)
        desc = f"{mood}·{note}" if mood else note
        return f"{oid}({desc})"
    raw_label = _sanitize_vault_text(entry.label, max_len=120)
    if raw_label.startswith("自存["):
        inner = raw_label[len("自存[") :].split("]", 1)[0].strip()
        if inner:
            return f"{oid}({inner[:28]})"
    if oid.startswith("meme:user_"):
        quoted = _QUOTED_TEXT_IN_LABEL_RE.search(raw_label)
        if quoted:
            return f"{oid}(收存:{quoted.group(1).strip()[:18]})"
        inner = raw_label.removeprefix("收存表情包[").rstrip("]")
        inner = inner.split("[画面:", 1)[0].split("【潜台词", 1)[0].strip()
        inner = _NOISY_VISION_PREFIX_RE.sub("", inner).strip(" ，,。；;：:")
        return f"{oid}(收存:{inner[:18]})" if inner else oid
    short = raw_label.split("[", 1)[0].strip()
    return f"{oid}({short[:18]})" if short else oid
def harvest_inbound_meme_from_data_url(
    *,
    data_url: str,
    input_hash: str,
    vl_description: str,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
) -> str | None:
    desc = _sanitize_vault_text(vl_description, max_len=240)
    if not desc or not any(
        marker in desc
        for marker in (
            "表情包",
            "梗图",
            "动图",
            "搞抽象",
            "无厘头",
            "熊猫头",
            "猫猫头",
            "黄豆",
            "滑稽",
            "龙图",
        )
    ):
        return None
    if not data_url.startswith("data:image/") or ";base64," not in data_url:
        return None
    try:
        _, encoded = data_url.split(";base64,", 1)
        raw_bytes = base64.b64decode(encoded, validate=False)
    except Exception:
        return None
    if not raw_bytes or len(raw_bytes) > _MAX_STICKER_IMAGE_BYTES:
        return None
    is_gif = raw_bytes[:6] in (b"GIF87a", b"GIF89a") or data_url.startswith("data:image/gif;")
    short_hash = hashlib.sha256((input_hash or desc).encode("utf-8")).hexdigest()[:10]
    option_id = f"meme:user_{short_hash}"
    filename = f"user_{short_hash}.gif" if is_gif else f"user_{short_hash}.png"
    with _VAULT_LOCK:
        entries = ensure_sticker_vault_ready(vault_dir)
        images_dir = vault_dir / "images"
        target_path = images_dir / filename
        if not target_path.exists():
            try:
                if is_gif:
                    target_path.write_bytes(raw_bytes)
                else:
                    with Image.open(io.BytesIO(raw_bytes)) as im:
                        im.thumbnail((420, 420))
                        im.convert("RGBA").save(target_path, format="PNG", optimize=True)
            except Exception:
                _LOG.debug("inbound meme bytes could not be saved to sticker vault", exc_info=True)
                return None
        compact_desc = desc.split("【潜台词", 1)[0].replace("\n", " ").strip()
        prefix = "收存表情包["
        max_inner = 120 - len(prefix) - 1
        label = f"{prefix}{compact_desc[:max_inner]}]"
        existing = next((item for item in entries if item.option_id == option_id), None)
        if existing is not None and existing.source == "collected_by_character":
            return option_id
        builtins = [item for item in entries if item.source == "builtin"]
        harvested = [
            item
            for item in entries
            if item.source != "builtin" and item.option_id != option_id
        ]
        harvested.append(
            StickerVaultEntry(
                option_id=option_id,
                label=label,
                filename=filename,
                source="harvested_inbound",
                use_count=existing.use_count if existing is not None else 0,
                last_used_at=existing.last_used_at if existing is not None else "",
            )
        )
        updated = [*builtins, *_trim_non_builtin_entries(harvested)]
        _write_catalog_unlocked(vault_dir / "catalog.json", updated)
        return option_id
__all__ = [
    "BUILTIN_MEME_ENTRIES",
    "StickerVaultEntry",
    "collect_sticker_from_attachment",
    "ensure_sticker_vault_ready",
    "format_sticker_palette_entry",
    "harvest_inbound_meme_from_data_url",
    "is_valid_sticker_vault_id",
    "read_sticker_vault_entries",
    "record_sticker_usage",
    "resolve_sticker_vault_image_path",
    "select_bounded_sticker_palette",
    "sticker_vault_option_tuples",
]
