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
import shutil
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
_BUILTIN_ASSET_DIR = Path(__file__).resolve().parents[3] / "assets" / "sticker_vault"
_MAX_HARVESTED_MEMES = 24
_MAX_STICKER_IMAGE_BYTES = 4 * 1024 * 1024
_MEME_ID_PATTERN = re.compile(r"^meme:[a-z0-9_-]{1,64}$")
_QUOTED_TEXT_IN_LABEL_RE = re.compile(
    r"(?:配[^，。；\n“\"]{0,4}(?:字|字幕|文)|文字|字幕|写着)[：:\s]*[“\"]([^”\"]{1,24})[”\"]"
)
_INLINE_QUOTED_PHRASE_RE = re.compile(r"[“\"]([^”\"]{1,20})[”\"]")
_SCENE_CAPTION_CLAUSE_RE = re.compile(
    r"[，,、\s]*(?:配字|文字|写着)[：:\s]*[“\"][^”\"]+[”\"]"
)
_LABEL_NORM_PUNCT_RE = re.compile(r"[\s！!？?。.,，·:：]+")
_NOISY_VISION_PREFIX_RE = re.compile(
    r"^(?:【[^】]{1,16}】|二次元动漫GIF动图|这是GIF动图(?:的\d+帧关键画面)?|静态表情包|动态表情包|这是一张|画面中?呈现(?:一个|一只|一幅)?|呈现(?:一个|一只|一幅)?|图中(?:是|有|展示)?|表情包)[：:，,\s]*"
)
def _strip_noisy_vision_prefixes(text: str) -> str:
    cleaned = text.strip(" ，,。；;：:")
    for _ in range(4):
        nxt = _NOISY_VISION_PREFIX_RE.sub("", cleaned).strip(" ，,。；;：:")
        if nxt == cleaned:
            break
        cleaned = nxt
    return cleaned
def _truncate_cleanly(text: str, *, max_len: int) -> str:
    cleaned = " ".join(text.split()).strip(" ，,、；;：:")
    if max_len <= 0 or not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    budget = max_len - 1
    if budget <= 0:
        return cleaned[:max_len]
    head = cleaned[:budget]
    best_break = -1
    for sep in ("。", "；", "，", "、", "：", " "):
        pos = head.rfind(sep)
        if pos >= max(4, budget // 2) and pos > best_break:
            best_break = pos
    if best_break > 0:
        head = head[:best_break]
    head = head.rstrip("，,、；;：: （([【“\"")
    for open_ch, close_ch in (("（", "）"), ("(", ")"), ("【", "】"), ("“", "”")):
        if head.count(open_ch) > head.count(close_ch):
            cut = head.rfind(open_ch)
            if cut >= 4:
                head = head[:cut].rstrip("，,、；;：: ")
    return (head + "…") if head else cleaned[:max_len]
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
        label="猫猫探头[画面:折耳小猫从墙角慢慢探出半个脑袋暗中观察]",
        filename="cat_peek.gif",
    ),
    StickerVaultEntry(
        option_id="meme:cat_eyeroll",
        label="无语沉默[画面:橘白猫凑近镜头面无表情，配字“……”]",
        filename="cat_eyeroll.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_slump",
        label="摊会儿[画面:橘白小猫四仰八叉仰躺摆烂，配字“摊会儿”]",
        filename="cat_slump.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_sigh",
        label="墙角沮丧[画面:线条小狗缩在墙角瘫下去叹气沮丧]",
        filename="cat_sigh.gif",
    ),
    StickerVaultEntry(
        option_id="meme:cat_smug",
        label="得意偷笑[画面:柴犬眯着眼睛一脸得意坏笑]",
        filename="cat_smug.gif",
    ),
    StickerVaultEntry(
        option_id="meme:cat_wronged",
        label="忍住不哭[画面:小猫眼含泪花拿爪子捂嘴，配字“捂住嘴巴不让自己哭出声”]",
        filename="cat_wronged.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_question",
        label="啊？猫猫问号[画面:橘猫歪头睁大眼睛满脸茫然，经典“Huh?”表情]",
        filename="cat_question.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_bonk",
        label="举锤敲打[画面:白色线条小狗举起红锤子啪啪敲打小金毛]",
        filename="cat_bonk.gif",
    ),
    StickerVaultEntry(
        option_id="meme:sleepy_goodnight",
        label="困困睁不开眼[画面:折耳小猫困到眼皮打架迷糊眯眼]",
        filename="sleepy_goodnight.gif",
    ),
    StickerVaultEntry(
        option_id="meme:shocked",
        label="小猫震惊[画面:蓝白猫猛地转头张大嘴一脸震惊]",
        filename="shocked.gif",
    ),
    StickerVaultEntry(
        option_id="meme:happy_yay",
        label="好耶撒花[画面:线条小狗戴派对小帽蹦高庆祝、彩带飘落]",
        filename="happy_yay.gif",
    ),
    StickerVaultEntry(
        option_id="meme:ok_sure",
        label="行叭[画面:糊图小猫无奈比出OK手势，配字“行叭”]",
        filename="ok_sure.png",
    ),
    StickerVaultEntry(
        option_id="meme:sulk_humph",
        label="哼[画面:橘白小猫别过脸不看人，配字“哼！”]",
        filename="sulk_humph.png",
    ),
    StickerVaultEntry(
        option_id="meme:flower_heart",
        label="送你花花[画面:线条小狗小跑着递上一束花花]",
        filename="flower_heart.gif",
    ),
    StickerVaultEntry(
        option_id="meme:stare_watch",
        label="盯[画面:白色柯尔鸭正脸直勾勾盯着镜头，配字“盯”]",
        filename="stare_watch.png",
    ),
    StickerVaultEntry(
        option_id="meme:awkward_sweat",
        label="汗流浃背[画面:小八满头大汗尴尬紧张地挤出微笑]",
        filename="awkward_sweat.gif",
    ),
    StickerVaultEntry(
        option_id="meme:cat_choke",
        label="哽住[画面:虎斑猫瞪大眼睛微张着嘴一脸无言以对，配字“哽住”]",
        filename="cat_choke.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_beg",
        label="拜托求求了[画面:小猫闭眼双爪合十上下晃动讨好拜托]",
        filename="cat_beg.gif",
    ),
    StickerVaultEntry(
        option_id="meme:cat_slap",
        label="小拳拳拍头[画面:橘色小奶猫站起来双爪连环轻拍白猫脑袋]",
        filename="cat_slap.gif",
    ),
    StickerVaultEntry(
        option_id="meme:anya_heh",
        label="呵·意味深长笑[画面:阿尼亚半月眼狡黠微笑，配字“给你一个笑容自己体会”]",
        filename="anya_heh.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_weak",
        label="弱小可怜但能吃[画面:橘白小猫委屈趴着，配字“弱小 可怜 又无助 但能吃”]",
        filename="cat_weak.png",
    ),
    StickerVaultEntry(
        option_id="meme:cat_smallscene",
        label="别慌小场面[画面:折耳猫淡定蹲在灶台炒锅里，配字“别慌 小场面”]",
        filename="cat_smallscene.png",
    ),
    StickerVaultEntry(
        option_id="meme:chiikawa_cry",
        label="委屈流泪[画面:吉伊卡哇眼眶含泪委屈巴巴叉着西兰花]",
        filename="chiikawa_cry.gif",
    ),
    StickerVaultEntry(
        option_id="meme:pingu_pretend",
        label="假装听懂了[画面:Pingu企鹅呆滞张嘴，配字“假装认真听 假装听懂了”]",
        filename="pingu_pretend.png",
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
def _materialize_builtin_meme(entry: StickerVaultEntry, target_path: Path) -> None:
    bundled = _BUILTIN_ASSET_DIR / entry.filename
    if bundled.is_file():
        bundled_size = bundled.stat().st_size
        if bundled_size > 0:
            if target_path.exists() and target_path.stat().st_size == bundled_size:
                return
            target_path.parent.mkdir(parents=True, exist_ok=True)
            scratch = target_path.with_name(
                f"{target_path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
            )
            try:
                shutil.copy2(bundled, scratch)
                scratch.replace(target_path)
                return
            except OSError:
                scratch.unlink(missing_ok=True)
                raise
    if not target_path.exists() or target_path.stat().st_size == 0:
        _render_builtin_meme_png(entry.option_id, target_path)
def ensure_sticker_vault_ready(vault_dir: Path = _DEFAULT_VAULT_DIR) -> list[StickerVaultEntry]:
    with _VAULT_LOCK:
        images_dir = vault_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        catalog_path = vault_dir / "catalog.json"
        for entry in BUILTIN_MEME_ENTRIES:
            image_path = images_dir / entry.filename
            try:
                _materialize_builtin_meme(entry, image_path)
            except Exception:
                _LOG.warning("failed materializing builtin meme %s", entry.option_id, exc_info=True)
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
_OVERUSE_DAMPING_THRESHOLD = 5
def _rotation_digest(rotation_seed: str, salt: str, option_id: str) -> str:
    return hashlib.sha256(
        f"{rotation_seed}|{salt}|{option_id}".encode("utf-8")
    ).hexdigest()
def select_bounded_sticker_palette(
    entries: Sequence[StickerVaultEntry] | None = None,
    *,
    vault_dir: Path = _DEFAULT_VAULT_DIR,
    rotation_seed: str = "",
    recent_used_ids: Sequence[str] = (),
    max_total: int = 8,
    max_collected_recent: int = 2,
    max_frequent: int = 2,
    max_exploration: int = 4,
) -> tuple[StickerVaultEntry, ...]:
    pool = list(entries) if entries is not None else list(read_sticker_vault_entries(vault_dir))
    if max_total <= 0 or not pool:
        return ()
    cooldown_ids = frozenset(
        oid.strip() for oid in recent_used_ids if isinstance(oid, str) and oid.strip()
    )
    selected: list[StickerVaultEntry] = []
    seen_ids: set[str] = set()
    def _add(item: StickerVaultEntry) -> bool:
        if item.option_id in seen_ids or len(selected) >= max_total:
            return False
        seen_ids.add(item.option_id)
        selected.append(item)
        return True
    has_builtins = any(
        item.source == "builtin" and item.option_id not in cooldown_ids for item in pool
    )
    effective_non_builtin_cap = (
        min(max_collected_recent, 2) if has_builtins else max_collected_recent
    )
    # 1. Non-builtin stickers (capped <= 2 when builtins exist):
    #    - Character-collected entries keep priority;
    #    - Auto-harvested inbound entries rotate fairly by rotation_seed and participate in slot shuffle.
    char_collected = [
        item
        for item in pool
        if item.source == "collected_by_character" and item.option_id not in cooldown_ids
    ]
    char_collected.sort(
        key=lambda item: (
            item.collected_at,
            _rotation_digest(rotation_seed, "collected", item.option_id),
        ),
        reverse=True,
    )
    collected_added = 0
    for item in char_collected:
        if collected_added >= effective_non_builtin_cap or len(selected) >= max_total:
            break
        if _add(item):
            collected_added += 1
    char_collected_prefix_count = len(selected)
    if collected_added < effective_non_builtin_cap and len(selected) < max_total:
        harvested_candidates = [
            item
            for item in pool
            if item.source not in ("builtin", "collected_by_character")
            and item.option_id not in seen_ids
            and item.option_id not in cooldown_ids
        ]
        harvested_candidates.sort(
            key=lambda item: (
                1 if item.use_count >= _OVERUSE_DAMPING_THRESHOLD else 0,
                _rotation_digest(rotation_seed, "harvested", item.option_id),
            )
        )
        for item in harvested_candidates:
            if collected_added >= effective_non_builtin_cap or len(selected) >= max_total:
                break
            if _add(item):
                collected_added += 1
    # 2. Identify familiar callbacks (fair seeded rotation across all used builtins; dampen heavy overuse).
    used_non_cooldown = [
        item
        for item in pool
        if (not has_builtins or item.source == "builtin")
        and item.option_id not in seen_ids
        and item.option_id not in cooldown_ids
        and item.use_count > 0
    ]
    familiar_candidates: list[StickerVaultEntry] = []
    for item in used_non_cooldown:
        if item.use_count >= _OVERUSE_DAMPING_THRESHOLD:
            gate = int(_rotation_digest(rotation_seed, "familiar-gate", item.option_id)[:8], 16)
            if gate % 3 != 0:
                continue
        familiar_candidates.append(item)
    familiar_candidates.sort(
        key=lambda item: (
            1 if item.use_count >= _OVERUSE_DAMPING_THRESHOLD else 0,
            _rotation_digest(rotation_seed, "familiar", item.option_id),
        )
    )
    remaining_budget = max_total - len(selected)
    familiar_reserve = min(max_frequent, len(familiar_candidates), remaining_budget)
    # 3. Stratified fresh exploration FIRST (unused / cooled-off builtins rotated deterministically).
    explore_pool = [
        item
        for item in pool
        if (not has_builtins or item.source == "builtin")
        and item.option_id not in seen_ids
        and item.option_id not in cooldown_ids
    ]
    explore_cap = min(max_exploration, max(0, remaining_budget - familiar_reserve))
    if explore_pool and explore_cap > 0:
        rotated_explore = sorted(
            explore_pool,
            key=lambda item: (
                1 if item.use_count >= _OVERUSE_DAMPING_THRESHOLD else 0,
                1 if item.use_count > 0 else 0,
                _rotation_digest(rotation_seed, "explore", item.option_id),
            ),
        )
        explore_added = 0
        for item in rotated_explore:
            if explore_added >= explore_cap or len(selected) >= max_total:
                break
            if _add(item):
                explore_added += 1
    # 4. Familiar callbacks (bounded, fairly rotated across all non-cooled-down used builtins).
    frequent_added = 0
    for item in familiar_candidates:
        if frequent_added >= max_frequent or len(selected) >= max_total:
            break
        if _add(item):
            frequent_added += 1
    # 5. Deterministic rotated backfill (never fixed index 0..N builtin order; cooldown only as last resort).
    if len(selected) < max_total:
        backfill_builtins = sorted(
            (
                item
                for item in pool
                if item.source == "builtin"
                and item.option_id not in seen_ids
                and item.option_id not in cooldown_ids
            ),
            key=lambda item: (
                1 if item.use_count >= _OVERUSE_DAMPING_THRESHOLD else 0,
                _rotation_digest(rotation_seed, "backfill", item.option_id),
            ),
        )
        for item in backfill_builtins:
            if not _add(item) or len(selected) >= max_total:
                break
    if len(selected) < max_total:
        backfill_other = sorted(
            (
                item
                for item in pool
                if item.option_id not in seen_ids and item.option_id not in cooldown_ids
            ),
            key=lambda item: _rotation_digest(rotation_seed, "backfill-ext", item.option_id),
        )
        for item in backfill_other:
            if not _add(item) or len(selected) >= max_total:
                break
    if len(selected) < max_total and cooldown_ids:
        cooldown_fallback = sorted(
            (item for item in pool if item.option_id not in seen_ids),
            key=lambda item: _rotation_digest(rotation_seed, "cooldown", item.option_id),
        )
        for item in cooldown_fallback:
            if not _add(item) or len(selected) >= max_total:
                break
    # 6. Anti-position-bias deterministic slot shuffle (includes harvested_inbound + builtins; no permanent pinning).
    if len(selected) > char_collected_prefix_count + 1:
        tail = selected[char_collected_prefix_count:]
        tail.sort(key=lambda item: _rotation_digest(rotation_seed, "slot", item.option_id))
        selected = [*selected[:char_collected_prefix_count], *tail]
    return tuple(selected)
def _format_vivid_builtin_description(raw_label: str, *, max_desc: int = 28) -> str:
    short = raw_label.split("[", 1)[0].strip()
    if "[画面:" not in raw_label:
        return short[:max_desc]
    scene = raw_label.split("[画面:", 1)[1].split("]", 1)[0].strip()
    if not scene:
        return short[:max_desc]
    quoted_match = _QUOTED_TEXT_IN_LABEL_RE.search(scene)
    if quoted_match is None:
        quoted_match = _INLINE_QUOTED_PHRASE_RE.search(scene)
    quoted = quoted_match.group(1).strip() if quoted_match else ""
    visual = _SCENE_CAPTION_CLAUSE_RE.sub("", scene).strip(" ，,。；;：:")
    visual = _NOISY_VISION_PREFIX_RE.sub("", visual).strip(" ，,。；;：:")
    norm_short = _LABEL_NORM_PUNCT_RE.sub("", short)
    norm_quoted = _LABEL_NORM_PUNCT_RE.sub("", quoted)
    quoted_adds_info = bool(quoted) and (
        not norm_quoted
        or (norm_quoted != norm_short and norm_quoted not in norm_short)
    )
    prefix = f"{short}：" if short else ""
    if quoted_adds_info:
        quote_part = f"“{quoted}”"
        if len(quoted) <= 4 and visual:
            avail_vis = max_desc - len(prefix) - len(quote_part)
            if avail_vis >= 4:
                vis_head = visual[:avail_vis].rstrip("，、；;：: ")
                return f"{prefix}{vis_head}{quote_part}"[:max_desc]
        if len(prefix) + len(quote_part) <= max_desc:
            return f"{prefix}{quote_part}"
        avail_q = max_desc - len(prefix) - 2
        if avail_q >= 6:
            return f"{prefix}“{quoted[:avail_q].rstrip()}”"
        return f"“{quoted[: max_desc - 2].rstrip()}”"
    if visual:
        avail_vis = max_desc - len(prefix)
        if avail_vis >= 4:
            vis_head = visual[:avail_vis].rstrip("，、；;：: ")
            return f"{prefix}{vis_head}"[:max_desc]
    return short[:max_desc]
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
            clean_q = _truncate_cleanly(quoted.group(1), max_len=18)
            if clean_q:
                return f"{oid}(收存:“{clean_q}”)"
        inner = raw_label.removeprefix("收存表情包[").rstrip("]")
        inner = inner.split("[画面:", 1)[0].split("【潜台词", 1)[0].strip()
        inner = _strip_noisy_vision_prefixes(inner)
        compact_inner = _truncate_cleanly(inner, max_len=20)
        return f"{oid}(收存:{compact_inner})" if compact_inner else oid
    vivid = _format_vivid_builtin_description(raw_label, max_desc=28)
    return f"{oid}({vivid})" if vivid else oid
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
