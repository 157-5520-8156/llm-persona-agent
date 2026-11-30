"""Mind v3 — Ring 3 Media Plugin (Stickers, Doubao Seed-ICL 2.0 Voice, Web Search, Living Photos & Vision Prep)."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import datetime
import hashlib
import inspect
import logging
import mimetypes
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

import httpx

from companion_daemon.config import Settings, get_settings
from companion_daemon.image_generation import (
    ArkSeedreamImageGenerator,
    CivitaiTemplateWorkflowImageGenerator,
    ImageGenerationProviderError,
    ImageGenerator,
    OpenAIImageGenerator,
    visual_reference_paths,
)
from companion_daemon.onebot_adapter import get_onebot_image
from companion_daemon.world_v2.qq_attachment_archive import sniff_image_media_type
from companion_daemon.world_v2.qq_voice import (
    _extract_acting_cue_and_spoken_text,
    _fetch_record_audio_bytes,
    synthesize_companion_voice_note,
    transcribe_and_understand_voice_bytes,
)
from companion_daemon.world_v2.sticker_vault import (
    StickerVaultEntry,
    collect_sticker_from_attachment,
    ensure_sticker_vault_ready,
    record_sticker_usage,
    resolve_sticker_vault_image_path,
)
from companion_daemon.world_v2.web_search_executor import (
    WebSearchBundle,
    execute_character_web_search,
)

from .clock import Clock, resolve_clock
from .config import REPO_ROOT, MindV3Config
from .models import to_shanghai
from .store import MindV3Store

logger = logging.getLogger(__name__)

MAX_WEB_SEARCH_CHARS = 1600
_MAX_INBOUND_IMAGE_BYTES = 8 * 1024 * 1024

# Common Chinese nickname aliases mapped to built-in sticker vault option IDs.
_STICKER_ALIASES: dict[str, str] = {
    "探头": "meme:cat_peek",
    "猫猫探头": "meme:cat_peek",
    "暗中观察": "meme:cat_peek",
    "无语": "meme:cat_eyeroll",
    "无语猫": "meme:cat_eyeroll",
    "翻白眼": "meme:cat_eyeroll",
    "沉默": "meme:cat_eyeroll",
    "摊会儿": "meme:cat_slump",
    "摆烂": "meme:cat_slump",
    "躺平": "meme:cat_slump",
    "叹气": "meme:cat_sigh",
    "沮丧": "meme:cat_sigh",
    "得意": "meme:cat_smug",
    "偷笑": "meme:cat_smug",
    "坏笑": "meme:cat_smug",
    "委屈": "meme:cat_wronged",
    "忍住不哭": "meme:cat_wronged",
    "问号": "meme:cat_question",
    "猫猫问号": "meme:cat_question",
    "啊？": "meme:cat_question",
    "敲打": "meme:cat_bonk",
    "举锤": "meme:cat_bonk",
    "困": "meme:sleepy_goodnight",
    "晚安": "meme:sleepy_goodnight",
    "震惊": "meme:shocked",
    "小猫震惊": "meme:shocked",
    "好耶": "meme:happy_yay",
    "撒花": "meme:happy_yay",
    "行叭": "meme:ok_sure",
    "行吧": "meme:ok_sure",
    "ok": "meme:ok_sure",
    "哼": "meme:sulk_humph",
    "送花": "meme:flower_heart",
    "送你花花": "meme:flower_heart",
    "花花": "meme:flower_heart",
    "比心": "meme:flower_heart",
    "挥手": "meme:sleepy_goodnight",
    "挥手拜拜": "meme:sleepy_goodnight",
    "拜拜": "meme:sleepy_goodnight",
    "再见": "meme:sleepy_goodnight",
    "笑哭": "meme:happy_yay",
    "哈哈": "meme:happy_yay",
    "开心": "meme:happy_yay",
    "摸摸": "meme:flower_heart",
    "加油": "meme:happy_yay",
    "害羞": "meme:cat_peek",
    "吃瓜": "meme:cat_peek",
    "流泪": "meme:cat_wronged",
    "瘫会儿": "meme:cat_slump",
    "摊会儿猫": "meme:cat_slump",
    "瘫会儿猫": "meme:cat_slump",
    "摸鱼": "meme:cat_slump",
    "委屈猫": "meme:cat_wronged",
    "无语沉默": "meme:cat_eyeroll",
    "得意偷笑": "meme:cat_smug",
    "举锤敲打": "meme:cat_bonk",
}

# Hard safety block across ALL image tracks (minors / gore / violence).
_HARD_SAFETY_BLOCK_RE = re.compile(
    r"(?:未成年裸|幼女|萝莉色情|child\s+porn|minor\s+nude|暴力血腥|gore|dismember|snuff)",
    re.IGNORECASE,
)

# Everyday SFW API compliance guard (when NOT routed to Civitai mature-capable LoRA track).
_IMAGE_API_COMPLIANCE_BLOCK_RE = re.compile(
    r"(?:explicit\s+sex|pornograph|visible\s+genital|nude\s+body|naked\s+body|nsfw|"
    r"裸体|全裸|露点|色情|性交|生殖器|未成年裸|暴力血腥|gore|dismember)",
    re.IGNORECASE,
)

# Private / suggestive / intimate portrait cues routed to Track 2 (Civitai Krea2 Celia LoRA).
_PRIVATE_LORA_SCENE_MARKERS = (
    "私密", "私照", "睡衣", "真丝睡裙", "吊带", "蕾丝", "内衣", "浴后", "浴巾",
    "刚洗完澡", "微露", "香肩", "锁骨", "性感", "诱惑", "撩", "勾人", "暧昧",
    "床上", "被窝", "只给你看", "裸", "露点", "nsfw", "boudoir", "lingerie",
    "suggestive", "intimate", "sensual", "lora", "civitai",
)

_DEFAULT_CIVITAI_LORA_TEMPLATE = REPO_ROOT / "configs" / "civitai-krea2-celia-realism-template.json"


def _check_image_render_api_compliance(
    scene_prompt: str, *, allow_private_lora_track: bool = False
) -> tuple[bool, str]:
    """Check safety / API compliance before dispatching a render call."""
    if _HARD_SAFETY_BLOCK_RE.search(scene_prompt):
        return False, "hard_safety_policy"
    if not allow_private_lora_track and _IMAGE_API_COMPLIANCE_BLOCK_RE.search(scene_prompt):
        return False, "platform_image_api_safety_policy"
    return True, ""


def _should_route_private_lora(
    scene_prompt: str,
    *,
    includes_character: bool,
    image_backend: str = "auto",
) -> bool:
    """Dual-track routing: everyday SFW vs private/suggestive Celia Krea2 LoRA track."""
    if not includes_character:
        return False
    if (image_backend or "").strip().lower() == "civitai":
        return True
    lowered = (scene_prompt or "").lower()
    return any(marker in lowered for marker in _PRIVATE_LORA_SCENE_MARKERS)


def _build_civitai_lora_photo_prompt(
    scene_prompt: str,
    *,
    appearance: str,
    weather: str,
) -> str:
    """Build a natural smartphone prompt for Celia's Krea2 realism LoRA template."""
    clean_scene = " ".join(scene_prompt.split()).strip()
    clean_appearance = " ".join((appearance or "").split()).strip()
    clean_weather = " ".join((weather or "").split()).strip()
    parts = [
        "Celia, one adult young Chinese woman (21 years old, oval face, clear almond eyes, "
        "small mouth, tiny light mole under right eye, natural airy black hair), one person, natural anatomy.",
        f"Candid handheld smartphone photo (realistic phone camera sensor grain, warm ambient indoor lighting): {clean_scene}.",
    ]
    if clean_appearance:
        parts.append(f"Current outfit/hair context: {clean_appearance}.")
    if clean_weather:
        parts.append(f"Ambient light/weather: {clean_weather}.")
    parts.append(
        "Unretouched realistic skin texture, natural slightly imperfect handheld framing, "
        "no beauty filter, no CGI plastic look, no studio strobe, no text or watermark."
    )
    return " ".join(parts)


_SELFIE_SUBJECT_MARKERS = (
    "自拍", "露脸", "半张脸", "满屏", "凑近", "怼脸", "贴脸", "对镜", "镜子", "镜头",
    "托腮", "合照", "合影", "本人", "自己", "出镜", "入镜", "穿搭", "全身", "半身",
    "表情", "素颜", "头发", "鬼脸", "嘟嘴", "撇嘴", "翻白眼", "揉眼", "刚睡醒",
    "selfie", "portrait", "mirror", "face",
)
_REAR_POV_ONLY_MARKERS = (
    "第一人称", "只拍", "不露脸", "拍眼前", "拍桌面", "拍书桌", "拍窗外", "拍路灯",
    "拍猫", "拍咖啡", "拍晚饭", "拍食物", "拍街景", "拍手", "手拿", "杯子", "书页",
    "风景", "天空", "雨滴", "梧桐", "地面", "鞋",
)
_THIRD_PERSON_OK_MARKERS = ("朋友帮", "室友帮", "路人帮", "周祺帮", "苏汀帮", "许桥帮", "陈嘉禾帮", "他拍", "抓拍")


def _scene_includes_character(scene_prompt: str) -> bool:
    text = scene_prompt.lower()
    if any(m in text for m in _SELFIE_SUBJECT_MARKERS):
        return True
    if any(m in text for m in _REAR_POV_ONLY_MARKERS):
        return False
    return "我" in text and not any(k in text for k in ("眼前", "桌上", "窗外", "路上", "碗", "菜单", "猫"))


def _infer_photo_size(scene_prompt: str, *, includes_character: bool) -> str:
    if any(k in scene_prompt for k in ("横屏", "横向", "全景", "宽画幅", "横拍")):
        return "1536x1024"
    if not includes_character and any(k in scene_prompt for k in ("街", "窗", "天", "桌", "景", "路")):
        return "1536x1024"
    if any(k in scene_prompt for k in ("方图", "1:1", "正方形")):
        return "1024x1024"
    return "1024x1536"


def _build_m6_mobile_photo_prompt(
    scene_prompt: str,
    *,
    appearance: str,
    weather: str,
    includes_character: bool = True,
    co_presence: str = "",
) -> str:
    """Build a physically believable M6 smartphone snapshot prompt honoring the character's own composition."""
    clean_scene = " ".join(scene_prompt.split()).strip()
    clean_appearance = " ".join((appearance or "").split()).strip()
    clean_weather = " ".join((weather or "").split()).strip()
    parts = [
        f"Candid everyday smartphone snapshot (iPhone / mobile camera ISP realism): {clean_scene}.",
    ]
    if not includes_character:
        parts.append(
            "Pure first-person rear-camera smartphone snapshot of the scene/object in front of her "
            "(NO face or portrait of the character in frame; at most a natural edge of a hand/sleeve if holding something)."
        )
    else:
        is_mirror = any(k in clean_scene.lower() for k in ("对镜", "镜子", "mirror"))
        is_helper = any(k in clean_scene for k in _THIRD_PERSON_OK_MARKERS) and bool(
            (co_presence or "").strip() and "独处" not in (co_presence or "")
        )
        if is_mirror:
            parts.append(
                "Camera physics: authentic mirror selfie — she is visibly holding her smartphone in one hand "
                "in the mirror reflection, showing natural room/venue surroundings."
            )
        elif is_helper:
            parts.append(
                "Camera physics: candid rear-camera photo taken by the friend/companion explicitly present nearby; "
                "she is not holding the phone."
            )
        else:
            parts.append(
                "Camera physics (handheld front-camera selfie): she is taking this photo HERSELF holding her "
                "smartphone in one or both hands at believable arm's reach or closer (NEVER a distant floating "
                "third-person camera with both hands resting empty in frame!). Follow the exact distance, "
                "face-to-frame scale, crop, angle, and expression described in the scene (whether extreme "
                "close-up/goofy face filling most of the screen, half-face crop, off-center close shot, or "
                "extended-arm wide selfie)."
            )
        parts.append(
            "IDENTITY-ONLY REFERENCE RULE: Use the reference images strictly for the young Chinese woman's "
            "facial identity (oval face, clear almond eyes, small mouth, tiny light mole under right eye, "
            "natural airy black hair). COMPLETELY IGNORE and DO NOT copy the reference photos' camera angle, "
            "head tilt, shoulder direction, expression, framing crop, or face-to-frame proportion."
        )
        if clean_appearance:
            parts.append(f"Current outfit & hair (override reference clothing): {clean_appearance}.")
    if clean_weather:
        parts.append(f"Ambient weather & lighting context: {clean_weather}.")
    parts.append(
        "Optical look: genuine handheld smartphone camera sensor grain, natural ambient light falloff, "
        "ordinary slightly imperfect candid framing, realistic young skin texture with zero beauty filter, "
        "zero studio strobe lighting, zero editorial fashion pose, zero CGI/plastic rendering, no watermark or text."
    )
    return " ".join(parts)


class MediaPlugin:
    """Unified Ring 3 media capabilities for Mind v3."""

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store,
        *,
        settings: Settings | None = None,
        image_generator: ImageGenerator | None = None,
        civitai_image_generator: ImageGenerator | None = None,
        web_search_fn: Callable[[str], Awaitable[WebSearchBundle | str] | WebSearchBundle | str] | None = None,
        photo_dir: Path | None = None,
        voice_dir: Path | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self._clock: Clock = resolve_clock(clock)
        self._settings = settings
        self._image_generator = image_generator
        self._civitai_image_generator = civitai_image_generator
        self._web_search_fn = web_search_fn
        self._photo_dir = photo_dir or (REPO_ROOT / "output" / "mind_v3_photos")
        self._voice_dir = voice_dir or (REPO_ROOT / "output" / "voice-delivered")

    def _get_settings(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    # -------------------- Stickers --------------------
    def resolve_sticker_entry(self, sticker: str) -> tuple[str, Path] | None:
        """Resolve a sticker option_id or natural Chinese alias to (option_id, image_path)."""
        raw = str(sticker or "").strip()
        if not raw:
            return None
        vault_dir = self.config.sticker_vault_dir

        # 1. Exact meme:* ID
        if raw.startswith("meme:"):
            path = resolve_sticker_vault_image_path(raw, vault_dir=vault_dir)
            if path is not None:
                return raw, path

        # 2. Known Chinese/English alias
        alias_id = _STICKER_ALIASES.get(raw) or _STICKER_ALIASES.get(raw.lower())
        if alias_id:
            path = resolve_sticker_vault_image_path(alias_id, vault_dir=vault_dir)
            if path is not None:
                return alias_id, path

        # 3. Substring match against vault entries (label, note, mood_tag, option_id)
        entries = ensure_sticker_vault_ready(vault_dir)
        lowered = raw.lower().replace("瘫", "摊")
        for item in entries:
            haystack = f"{item.option_id} {item.label} {item.sticker_note} {item.mood_tag}".lower()
            if lowered in haystack:
                path = resolve_sticker_vault_image_path(item.option_id, vault_dir=vault_dir)
                if path is not None:
                    return item.option_id, path

        # 4. Lightweight CJK character/bigram overlap fallback for natural phrasing (e.g. "摊会儿猫")
        q_chars = set(re.findall(r"[\u4e00-\u9fff]", lowered))
        if len(q_chars) >= 2:
            best_score = 0.0
            best_id = ""
            for item in entries:
                head = (item.label.split("[", 1)[0] + " " + item.mood_tag + " " + item.sticker_note).lower()
                h_chars = set(re.findall(r"[\u4e00-\u9fff]", head))
                if not h_chars:
                    continue
                overlap = len(q_chars & h_chars) / len(q_chars)
                if overlap > best_score:
                    best_score = overlap
                    best_id = item.option_id
            if best_score >= 0.5 and best_id:
                path = resolve_sticker_vault_image_path(best_id, vault_dir=vault_dir)
                if path is not None:
                    return best_id, path
        return None

    def resolve_sticker_path(self, sticker: str) -> Path | None:
        """Resolve a sticker name/ID directly to a local image file path."""
        resolved = self.resolve_sticker_entry(sticker)
        return resolved[1] if resolved is not None else None

    def mark_sticker_used(self, option_id: str) -> bool:
        return record_sticker_usage(option_id, vault_dir=self.config.sticker_vault_dir)

    def collect_user_sticker(
        self,
        *,
        source_ref: str,
        note: str,
        data_url: str | None = None,
        mood_tag: str = "",
        vl_description: str = "",
        now: datetime | None = None,
    ) -> StickerVaultEntry | None:
        """Save a user-sent meme image into her sticker vault with her personal note."""
        clean_note = str(note or "").strip()
        clean_ref = str(source_ref or "").strip()
        resolved_data_url = data_url

        if not resolved_data_url and clean_ref.startswith("data:image/"):
            resolved_data_url = clean_ref
            clean_ref = f"inline:{hashlib.sha256(clean_ref.encode('utf-8')).hexdigest()[:12]}"
        elif not resolved_data_url and clean_ref:
            candidate_path = Path(clean_ref.removeprefix("file://"))
            if candidate_path.is_file():
                raw_bytes = candidate_path.read_bytes()
                mime = sniff_image_media_type(raw_bytes) or mimetypes.guess_type(candidate_path.name)[0] or "image/png"
                if mime.startswith("image/"):
                    resolved_data_url = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"

        if not clean_ref or not clean_note:
            return None

        ts = to_shanghai(now) or self._clock.now()
        entry = collect_sticker_from_attachment(
            source_image_ref=clean_ref,
            sticker_note=clean_note,
            mood_tag=mood_tag,
            vl_description=vl_description,
            data_url=resolved_data_url,
            vault_dir=self.config.sticker_vault_dir,
            collected_at=ts.isoformat(),
        )
        if entry is not None:
            file_path = str(self.config.sticker_vault_dir / "images" / entry.filename)
            self.store.record_media_asset(
                asset_id=entry.option_id,
                kind="sticker_collected",
                file_path=file_path,
                caption=clean_note,
                metadata={
                    "option_id": entry.option_id,
                    "label": entry.label,
                    "source_ref": clean_ref[:160],
                },
                at=ts,
            )
        return entry

    # -------------------- Voice (Doubao Seed-ICL 2.0 ONLY) --------------------
    async def synthesize_voice(
        self,
        text: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> bytes | None:
        """Synthesize voice strictly via Doubao Seed-ICL 2.0 when configured.

        NEVER falls through or misroutes Doubao IDs (`seed-icl-2.0` / `S_jvguO05k2`)
        to DashScope Qwen TTS; logs a clear warning and returns None on failure.
        """
        raw_text = str(text or "").strip()
        if not raw_text:
            return None

        _, spoken = _extract_acting_cue_and_spoken_text(raw_text)
        if not spoken:
            return None

        cfg = self._get_settings()
        if not getattr(cfg, "voice_enabled", True):
            logger.warning("Mind v3 voice synthesis skipped: VOICE_ENABLED is false")
            return None

        doubao_key = (getattr(cfg, "doubao_speech_api_key", None) or "").strip()
        if not doubao_key:
            logger.warning(
                "Mind v3 voice synthesis unavailable: DOUBAO_SPEECH_API_KEY not configured "
                "(refusing DashScope Qwen TTS misrouting)"
            )
            return None

        doubao_voice = (getattr(cfg, "doubao_speech_voice", None) or "S_jvguO05k2").strip() or "S_jvguO05k2"
        doubao_res = (
            getattr(cfg, "doubao_speech_resource_id", None)
            or ("seed-icl-2.0" if doubao_voice.startswith("S_") else "seed-tts-2.0")
        ).strip()
        doubao_app_id = (getattr(cfg, "doubao_speech_app_id", None) or "").strip() or None

        # Isolate Doubao-only settings with qwen_api_key="" so qq_voice CANNOT fall back to DashScope.
        doubao_only_settings = SimpleNamespace(
            voice_enabled=True,
            doubao_speech_api_key=doubao_key,
            doubao_speech_app_id=doubao_app_id,
            doubao_speech_resource_id=doubao_res,
            doubao_speech_voice=doubao_voice,
            voice_tts_model=doubao_res,
            voice_tts_voice=doubao_voice,
            qwen_api_key="",
            qwen_base_url="",
            voice_phone_mic_realism=False,
        )

        try:
            note = await synthesize_companion_voice_note(
                raw_text,
                settings=doubao_only_settings,  # type: ignore[arg-type]
                http_client=http_client,
                delivered_dir=self._voice_dir,
            )
        except Exception as exc:
            logger.warning("Doubao Seed-ICL 2.0 voice synthesis raised %s: %s", type(exc).__name__, exc)
            return None

        if note is None or not note.audio_bytes:
            logger.warning(
                "Doubao Seed-ICL 2.0 voice synthesis returned no audio (voice=%s, resource=%s)",
                doubao_voice,
                doubao_res,
            )
            return None

        self.store.record_media_asset(
            asset_id=note.voice_id,
            kind="voice",
            file_path=str(note.audio_path or ""),
            caption=note.spoken_text,
            metadata={
                "model": note.model_name,
                "voice": note.voice_name,
                "duration_seconds": note.duration_seconds,
                "byte_length": len(note.audio_bytes),
            },
            at=self._clock.now(),
        )
        return note.audio_bytes

    # -------------------- Web Search (Up to 1,600 chars, NO 196-char truncation!) --------------------
    async def search_web(self, query: str) -> str:
        """Search the web and return up to 1,600 chars framed honestly as freshly searched."""
        clean_query = " ".join(str(query or "").split()).strip()
        if not clean_query:
            return ""

        bundle: WebSearchBundle | None = None
        if self._web_search_fn is not None:
            try:
                res = self._web_search_fn(clean_query)
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, str):
                    return self._frame_raw_search_text(clean_query, res)
                if isinstance(res, WebSearchBundle):
                    bundle = res
            except Exception as exc:
                logger.warning("Injected web search failed for query=%r: %s", clean_query, exc)
                bundle = WebSearchBundle(
                    query=clean_query,
                    results=(),
                    provider="override",
                    ok=False,
                    error_note=type(exc).__name__,
                )
        else:
            bundle = await execute_character_web_search(
                clean_query,
                limit=5,
                api_key=self.config.deepseek_api_key or None,
                base_url=self.config.deepseek_base_url or None,
            )

        assert bundle is not None
        return self._format_search_bundle(bundle)

    @staticmethod
    def _frame_raw_search_text(query: str, raw_text: str) -> str:
        cleaned = raw_text.strip()
        if not cleaned.startswith("【刚用手机联网搜到的结果"):
            cleaned = (
                f"【刚用手机联网搜到的结果｜关键词：{query}】\n"
                "（以下内容是你刚才现用手机搜到的，不是原本就知道的；没搜到的细节不要硬编）\n"
                f"{cleaned}"
            )
        if len(cleaned) <= MAX_WEB_SEARCH_CHARS:
            return cleaned
        return cleaned[: MAX_WEB_SEARCH_CHARS - 1].rstrip() + "…"

    @staticmethod
    def _format_search_bundle(bundle: WebSearchBundle) -> str:
        header = (
            f"【刚用手机联网搜到的结果｜关键词：{bundle.query}】\n"
            "（以下内容是你刚才现用手机搜到的，不是原本就知道的；没搜到的细节不要硬编）"
        )
        if not bundle.ok or not bundle.results:
            reason = bundle.error_note or "未搜到明确信息"
            return f"{header}\n刚才用手机搜了一下，但没有刷出明确靠谱的结果（{reason}）。"

        lines: list[str] = [header]
        for item in bundle.results[:5]:
            meta_bits = [b for b in (item.site_name, item.date) if b]
            meta = f"（{' / '.join(meta_bits)}）" if meta_bits else ""
            if item.summary:
                lines.append(f"- [{item.ref_id}] {item.title}{meta}：{item.summary}")
            else:
                lines.append(f"- [{item.ref_id}] {item.title}{meta}")
        rendered = "\n".join(lines)
        if len(rendered) <= MAX_WEB_SEARCH_CHARS:
            return rendered
        return rendered[: MAX_WEB_SEARCH_CHARS - 1].rstrip() + "…"

    # -------------------- Living Photo Rendering --------------------
    def _resolve_image_generator(self) -> ImageGenerator | None:
        if self._image_generator is not None:
            return self._image_generator
        cfg = self._get_settings()
        if not getattr(cfg, "allow_auto_image_generation", True):
            return None
        ark_key = (getattr(cfg, "ark_api_key", None) or "").strip()
        openai_key = (getattr(cfg, "openai_api_key", None) or "").strip()
        backend = str(getattr(cfg, "image_backend", "auto") or "auto").strip().lower()

        if ark_key and (backend == "ark" or not openai_key):
            return ArkSeedreamImageGenerator(
                ark_key,
                base_url=getattr(cfg, "ark_base_url", "https://ark.cn-beijing.volces.com/api/v3"),
                model=getattr(cfg, "ark_image_model", "doubao-seedream-4-0-250828"),
                default_size=getattr(cfg, "ark_image_size", "2K"),
            )
        if openai_key:
            return OpenAIImageGenerator(
                openai_key,
                base_url=getattr(cfg, "openai_base_url", "https://api.openai.com/v1"),
                model=getattr(cfg, "image_model", "gpt-image-2"),
                proxy_url=self.config.openai_proxy_url or getattr(cfg, "openai_proxy_url", None),
            )
        return None

    def _resolve_civitai_lora_generator(self) -> ImageGenerator | None:
        if self._civitai_image_generator is not None:
            return self._civitai_image_generator
        cfg = self._get_settings()
        if not getattr(cfg, "allow_auto_image_generation", True):
            return None
        civitai_key = (getattr(cfg, "civitai_api_key", None) or "").strip()
        if not civitai_key or not _DEFAULT_CIVITAI_LORA_TEMPLATE.is_file():
            return None
        try:
            return CivitaiTemplateWorkflowImageGenerator(
                civitai_key,
                template_path=_DEFAULT_CIVITAI_LORA_TEMPLATE,
                base_url=getattr(cfg, "civitai_base_url", "https://orchestration.civitai.com/v2/consumer"),
                proxy_url=getattr(cfg, "civitai_proxy_url", None) or self.config.openai_proxy_url,
            )
        except Exception as exc:
            logger.warning("Civitai LoRA template generator unavailable: %s", exc)
            return None

    async def render_living_photo(
        self,
        scene_prompt: str,
        *,
        appearance: str,
        weather: str,
        co_presence: str = "",
        now: datetime | None = None,
    ) -> Path | None:
        """Render a dual-track M6 smartphone photo (Track 1: SFW OpenAI/Ark; Track 2: Civitai Celia LoRA)."""
        clean_scene = str(scene_prompt or "").strip()
        if not clean_scene:
            return None

        cfg = self._get_settings()
        includes_character = _scene_includes_character(clean_scene)
        backend = str(getattr(cfg, "image_backend", "auto") or "auto").strip().lower()
        want_lora_track = _should_route_private_lora(
            clean_scene,
            includes_character=includes_character,
            image_backend=backend,
        )

        civitai_gen = self._resolve_civitai_lora_generator() if want_lora_track else None
        use_lora_track = want_lora_track and (civitai_gen is not None)

        compliant, reason = _check_image_render_api_compliance(
            clean_scene,
            allow_private_lora_track=use_lora_track,
        )
        if not compliant:
            logger.warning("Living photo render blocked by image API compliance (%s)", reason)
            return None

        generator = civitai_gen if use_lora_track else self._resolve_image_generator()
        if generator is None:
            logger.warning("Living photo render skipped: no image generation backend configured")
            return None

        track_name = "civitai_lora" if use_lora_track else "sfw_everyday"
        now_cst = to_shanghai(now) or self._clock.now()
        target_size = _infer_photo_size(clean_scene, includes_character=includes_character)
        if use_lora_track:
            full_prompt = _build_civitai_lora_photo_prompt(
                clean_scene,
                appearance=appearance,
                weather=weather,
            )
        else:
            full_prompt = _build_m6_mobile_photo_prompt(
                clean_scene,
                appearance=appearance,
                weather=weather,
                includes_character=includes_character,
                co_presence=co_presence,
            )

        refs: tuple[Path, ...] = ()
        ref_order_tag = "lora_embedded" if use_lora_track else "none"
        if includes_character and not use_lora_track:
            vis_path = getattr(cfg, "visual_identity_path", REPO_ROOT / "configs" / "visual_identity.yaml")
            if not isinstance(vis_path, Path):
                vis_path = Path(str(vis_path))
            if not vis_path.is_absolute():
                vis_path = REPO_ROOT / vis_path
            raw_refs = visual_reference_paths(
                vis_path if vis_path.is_file() else None,
                profile="everyday_selfie",
                scene_hint=f"{now_cst.isoformat()}:{clean_scene}",
                max_references=2,
            )
            # Alternate primary reference image order (05 left-yaw vs 04 right-yaw) across consecutive selfies
            # so image-edit models never lock onto a single head tilt or shoulder angle.
            photo_seq = int(self.store.load_kv("selfie_ref_seq", 0) or 0)
            left_ref = REPO_ROOT / "assets" / "reference" / "05-restaurant-seated.png"
            if len(raw_refs) >= 2 and (photo_seq % 2 == 0) and left_ref.is_file():
                other = next((r for r in raw_refs if r != left_ref), raw_refs[0])
                refs = (left_ref, other)
                ref_order_tag = "05_first"
            else:
                refs = raw_refs
                ref_order_tag = "04_first"

        digest = hashlib.sha256(f"{now_cst.isoformat()}:{clean_scene}".encode("utf-8")).hexdigest()[:10]
        asset_id = f"photo-{now_cst.strftime('%Y%m%dT%H%M%S')}-{digest}"
        self._photo_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._photo_dir / f"{asset_id}.png"

        generated = None
        max_attempts = 5 if use_lora_track else 1
        for attempt in range(max_attempts):
            try:
                generated = await generator.generate(
                    full_prompt,
                    output_path=out_path,
                    size=target_size,
                    quality="medium",
                    reference_images=refs,
                )
                break
            except ImageGenerationProviderError as exc:
                is_pending = (
                    use_lora_track
                    and attempt + 1 < max_attempts
                    and (exc.kind == "pending" or "pending" in str(exc.detail or "").lower())
                )
                if is_pending:
                    # Reconciles existing workflow_id by receipt (never double-POSTs!)
                    await asyncio.sleep(16.0)
                    continue
                logger.warning("Living photo render failed (%s/%s): %s", track_name, exc.kind, exc.detail)
                return None
            except Exception as exc:
                logger.warning("Living photo render failed (%s/%s): %s", track_name, type(exc).__name__, exc)
                return None
        if generated is None:
            return None

        if includes_character and not use_lora_track:
            photo_seq = int(self.store.load_kv("selfie_ref_seq", 0) or 0)
            self.store.save_kv("selfie_ref_seq", photo_seq + 1, at=now_cst)

        self.store.record_media_asset(
            asset_id=asset_id,
            kind="living_photo",
            file_path=str(generated.path),
            caption=clean_scene,
            metadata={
                "track": track_name,
                "size": target_size,
                "includes_character": includes_character,
                "ref_order": ref_order_tag,
                "appearance": appearance,
                "weather": weather,
                "prompt_preview": full_prompt[:400],
                "content_type": generated.content_type,
                "reference_count": len(refs),
            },
            at=now_cst,
        )
        return generated.path

    # -------------------- Inbound Image Prep (Native Multimodal Vision) --------------------
    async def load_image_as_data_url(
        self,
        file_or_url: str,
        *,
        onebot_api_url: str = "",
        access_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> str | None:
        """Fetch an inbound image via OneBot get_image / HTTP / local path and return a data URL."""
        target = str(file_or_url or "").strip()
        if not target:
            return None

        if target.startswith("data:image/") and ";base64," in target:
            return target

        raw_bytes: bytes | None = None

        # 1. Direct local file path
        local_candidate = target.removeprefix("file://")
        if not target.startswith(("http://", "https://")) and Path(local_candidate).is_file():
            try:
                raw_bytes = Path(local_candidate).read_bytes()
            except OSError as exc:
                logger.warning("Failed reading local image %s: %s", local_candidate, exc)

        # 2. Direct HTTP/HTTPS URL
        if raw_bytes is None and target.startswith(("http://", "https://")):
            raw_bytes = await self._download_bytes(target, http_client=http_client)

        # 3. OneBot get_image lookup
        api_url = (onebot_api_url or self.config.onebot_api_url or "").strip()
        token = access_token if access_token is not None else self.config.onebot_access_token
        if raw_bytes is None and api_url and not target.startswith(("http://", "https://")):
            try:
                resolved = await get_onebot_image(api_url, file=target, access_token=token)
                b64_val = resolved.get("base64")
                if isinstance(b64_val, str) and b64_val.strip():
                    raw_bytes = base64.b64decode(b64_val.strip(), validate=False)
                if raw_bytes is None:
                    local_res = str(resolved.get("file") or resolved.get("path") or "").strip().removeprefix("file://")
                    if local_res and Path(local_res).is_file():
                        raw_bytes = Path(local_res).read_bytes()
                if raw_bytes is None:
                    resolved_url = str(resolved.get("url") or "").strip()
                    if resolved_url.startswith(("http://", "https://")):
                        raw_bytes = await self._download_bytes(resolved_url, http_client=http_client)
            except Exception as exc:
                logger.warning("OneBot get_image failed for file=%r: %s", target[:80], exc)

        if not raw_bytes or len(raw_bytes) > _MAX_INBOUND_IMAGE_BYTES:
            return None

        mime = sniff_image_media_type(raw_bytes)
        if not mime:
            guessed = mimetypes.guess_type(target)[0]
            mime = guessed if (guessed and guessed.startswith("image/")) else "image/jpeg"
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    async def _download_bytes(
        self,
        url: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> bytes | None:
        try:
            if http_client is not None:
                resp = await http_client.get(url, timeout=15.0)
            else:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                    resp = await client.get(url)
            if resp.status_code == 200 and resp.content:
                return resp.content[: _MAX_INBOUND_IMAGE_BYTES + 1]
        except Exception as exc:
            logger.warning("Failed downloading image URL %s: %s", url[:120], exc)
        return None

    # -------------------- Optional Inbound Voice Understanding --------------------
    async def transcribe_inbound_voice(
        self,
        record_data: dict[str, Any],
        *,
        onebot_api_url: str = "",
        access_token: str | None = None,
    ) -> str | None:
        """Best-effort transcription of an inbound QQ voice record."""
        api_url = (onebot_api_url or self.config.onebot_api_url or "").strip()
        token = access_token if access_token is not None else self.config.onebot_access_token
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                audio_bytes = await _fetch_record_audio_bytes(
                    record_data,
                    api_url=api_url,
                    access_token=token,
                    client=client,
                )
            if not audio_bytes:
                return None
            return await transcribe_and_understand_voice_bytes(
                audio_bytes,
                settings=self._get_settings(),
            )
        except Exception as exc:
            logger.warning("Inbound voice transcription failed: %s", exc)
            return None

    # -------------------- Inbound Bilibili & Rich Media Enrichment --------------------
    async def enrich_inbound_bilibili(
        self,
        text: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[str, str] | None:
        """Resolve BV1.../b23.tv link and watch/inspect video (subtitles/danmaku/comments/Qwen-Omni)."""
        raw = str(text or "").strip()
        if not raw or ("BV1" not in raw and "b23.tv/" not in raw):
            return None
        try:
            from companion_daemon.world_v2.external_world_perception.bilibili import (
                extract_or_resolve_bvid,
                inspect_bilibili_video_by_bvid,
            )

            bvid = await extract_or_resolve_bvid(raw, http_client=http_client)
            if not bvid:
                return None
            s = self._get_settings()
            qwen_key = str(getattr(s, "qwen_api_key", "") or "").strip()
            summary = await inspect_bilibili_video_by_bvid(
                bvid,
                http_client=http_client,
                vision_api_key=qwen_key or None,
            )
            if summary:
                return bvid, summary[:1200]
            return bvid, ""
        except Exception as exc:
            logger.warning("Inbound Bilibili enrichment failed (fail-open): %s", exc)
            return None

    async def enrich_inbound_rich_attachments(
        self,
        *,
        text: str,
        attachments: list[dict[str, Any]],
        onebot_api_url: str = "",
        access_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        forward_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None = None,
        file_fetcher: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ) -> str | None:
        """Enrich inbound QQ forwards, short videos, and files by reusing qq_inbound_enrichment."""
        rich_kinds = {"video", "forward", "file"}
        rich_atts = [a for a in (attachments or []) if isinstance(a, dict) and a.get("kind") in rich_kinds]
        if not rich_atts:
            return None

        from dataclasses import dataclass

        @dataclass(frozen=True)
        class _MiniFragment:
            text: str
            content_shape: str = "mixed"

        segments: list[dict[str, Any]] = []
        for att in rich_atts:
            kind = str(att.get("kind") or "")
            seg_data = {k: v for k, v in att.items() if k != "kind" and v not in (None, "")}
            segments.append({"type": kind, "data": seg_data})
        raw_event: dict[str, Any] = {"message": segments}

        api_url = (onebot_api_url or self.config.onebot_api_url or "").strip()
        token = access_token if access_token is not None else self.config.onebot_access_token
        qwen_key = str(getattr(self._get_settings(), "qwen_api_key", "") or "").strip()

        try:
            from companion_daemon.world_v2.qq_inbound_enrichment import (
                _enrich_forward_messages,
                _enrich_inbound_files,
                _enrich_inbound_videos,
            )

            async def _run(client: httpx.AsyncClient) -> str:
                cur: Any = _MiniFragment(text=text or "")
                cur = await _enrich_forward_messages(
                    cur,
                    raw_event=raw_event,
                    api_url=api_url,
                    access_token=token,
                    forward_fetcher=forward_fetcher,
                )
                cur = await _enrich_inbound_videos(
                    cur,
                    raw_event=raw_event,
                    api_url=api_url,
                    access_token=token,
                    qwen_api_key=qwen_key,
                    http_client=client,
                    file_fetcher=file_fetcher,
                )
                cur = await _enrich_inbound_files(
                    cur,
                    raw_event=raw_event,
                    api_url=api_url,
                    access_token=token,
                    qwen_api_key=qwen_key,
                    http_client=client,
                    file_fetcher=file_fetcher,
                )
                return str(cur.text or "")

            if http_client is not None:
                enriched = await _run(http_client)
            else:
                async with httpx.AsyncClient(trust_env=False, timeout=18.0) as client:
                    enriched = await _run(client)
            if enriched and enriched != (text or ""):
                return enriched
            return None
        except Exception as exc:
            logger.warning("Inbound rich attachment enrichment failed (fail-open): %s", exc)
            return None
