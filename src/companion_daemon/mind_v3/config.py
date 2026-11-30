"""Mind v3 configuration — OpenRouter Gemini 3.5 Flash-Lite plain-tag voice + DeepSeek JSON bookkeeper/world, with 1-line rollback."""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path

from companion_daemon.config import Settings, get_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True, slots=True)
class MindV3Config:
    # Primary MindCore dialogue route: "openrouter" (default when OPENROUTER_API_KEY present), "deepseek", or "gemini"
    primary_provider: str
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    gemini_api_key: str
    gemini_base_url: str
    gemini_model: str
    openai_proxy_url: str | None

    # Storage paths (mind_v3.sqlite is writable; prehistory_db_path is STRICTLY read-only!)
    db_path: Path
    prehistory_db_path: Path
    character_yaml_path: Path
    sticker_vault_dir: Path

    # Local BGE-M3 embedding endpoint
    bge_base_url: str
    bge_model: str

    # OneBot / NapCat QQ channel configuration
    onebot_api_url: str
    onebot_access_token: str | None
    onebot_event_token: str | None
    target_user_id: str
    counterpart_name: str

    # Mechanical loop intervals (pure transport/polling cadence — ZERO behavioral lockouts!)
    world_tick_interval_seconds: float = 900.0
    living_checkin_interval_seconds: float = 3600.0
    organic_trigger_interval_seconds: float = 300.0
    feed_poll_interval_seconds: float = 1800.0
    ingress_coalesce_seconds: float = 1.4
    ingress_wait_more_seconds: float = 6.5
    deepseek_reasoning_effort: str = "low"

    # OpenRouter voice provider + plain-tag / async bookkeeper settings (defaulted for full backwards compatibility)
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "google/gemini-3.5-flash-lite"
    openrouter_reasoning_effort: str = "off"
    # Tencent Cloud TokenHub direct provider (e.g. hy4 / hy4-flash at https://tokenhub.tencentmaas.com/v1)
    tokenhub_api_key: str = ""
    tokenhub_base_url: str = "https://tokenhub.tencentmaas.com/v1"
    tokenhub_model: str = "hy4"
    tokenhub_reasoning_effort: str = "off"
    mind_output_mode: str = "json"
    bookkeeper_debounce_seconds: float = 45.0
    bookkeeper_max_pending_turns: int = 4

    # Foreground plain-tag `think()` sampling defaults (overridable via MIND_V3_FG_* env vars)
    fg_temperature_deepseek: float = 1.3
    fg_temperature_tokenhub_hy4: float = 0.78
    fg_temperature_default: float = 0.85
    fg_frequency_penalty_deepseek: float = 0.28
    fg_presence_penalty_deepseek: float = 0.18
    fg_frequency_penalty_tokenhub_hy4: float = 0.12
    fg_presence_penalty_tokenhub_hy4: float = 0.22


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except ValueError:
        return default


def _resolve_primary_provider(*, has_openrouter_key: bool = False) -> str:
    raw = (os.getenv("MIND_V3_PROVIDER") or "").strip().lower()
    if raw in {"tokenhub", "openrouter", "deepseek", "gemini"}:
        return raw
    return "openrouter" if has_openrouter_key else "deepseek"


def _resolve_output_mode(provider: str) -> str:
    raw = (os.getenv("MIND_V3_OUTPUT_MODE") or "").strip().lower()
    if raw in {"plain_tags", "json"}:
        return raw
    return "plain_tags" if provider in {"openrouter", "tokenhub"} else "json"


def load_mind_v3_config(
    settings: Settings | None = None,
    *,
    db_path: Path | None = None,
    primary_provider: str | None = None,
) -> MindV3Config:
    s = settings if settings is not None else get_settings()
    allowed_ids = [
        x.strip()
        for x in (s.napcat_allowed_private_user_ids or "").split(",")
        if x.strip()
    ]
    target_uid = allowed_ids[0] if allowed_ids else ""
    openrouter_key = (
        os.getenv("OPENROUTER_API_KEY")
        or getattr(s, "openrouter_api_key", None)
        or ""
    ).strip()
    provider = (
        primary_provider or _resolve_primary_provider(has_openrouter_key=bool(openrouter_key))
    ).strip().lower()
    resolved_db = (
        db_path
        if db_path is not None
        else Path(os.getenv("MIND_V3_DB_PATH") or str(REPO_ROOT / "data" / "mind_v3.sqlite"))
    )
    prehistory_db = Path(
        os.getenv("MIND_V3_PREHISTORY_DB_PATH")
        or str(REPO_ROOT / "data" / "companion.epoch2.sqlite")
    )
    deepseek_model = (
        os.getenv("MIND_V3_DEEPSEEK_MODEL")
        or getattr(s, "deepseek_model", None)
        or "deepseek-chat"
    )
    gemini_model = (
        os.getenv("MIND_V3_GEMINI_MODEL")
        or getattr(s, "world_v2_character_model", None)
        or "gemini-3.8-flash"
    )
    openrouter_base = (
        os.getenv("OPENROUTER_BASE_URL")
        or getattr(s, "openrouter_base_url", None)
        or "https://openrouter.ai/api/v1"
    ).strip()
    openrouter_model = (
        os.getenv("MIND_V3_OPENROUTER_MODEL")
        or "google/gemini-3.5-flash-lite"
    ).strip()
    tokenhub_key = (
        os.getenv("TOKENHUB_API_KEY")
        or getattr(s, "tokenhub_api_key", None)
        or ""
    ).strip()
    tokenhub_base = (
        os.getenv("TOKENHUB_BASE_URL")
        or getattr(s, "tokenhub_base_url", None)
        or "https://tokenhub.tencentmaas.com/v1"
    ).strip()
    tokenhub_model = (
        os.getenv("MIND_V3_TOKENHUB_MODEL")
        or "hy4"
    ).strip()
    output_mode = _resolve_output_mode(provider)
    try:
        debounce_s = max(0.0, float(os.getenv("MIND_V3_BOOKKEEPER_DEBOUNCE_SECONDS") or "45.0"))
    except ValueError:
        debounce_s = 45.0

    return MindV3Config(
        primary_provider=provider,
        deepseek_api_key=getattr(s, "deepseek_api_key", None) or "",
        deepseek_base_url=getattr(s, "deepseek_base_url", None) or "https://api.deepseek.com",
        deepseek_model=deepseek_model,
        gemini_api_key=getattr(s, "gemini_api_key", None) or "",
        gemini_base_url=getattr(s, "gemini_base_url", None) or "https://generativelanguage.googleapis.com",
        gemini_model=gemini_model,
        openai_proxy_url=getattr(s, "openai_proxy_url", None) or None,
        db_path=resolved_db,
        prehistory_db_path=prehistory_db,
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url=getattr(s, "world_v2_recall_embedding_base_url", None) or "http://127.0.0.1:8190/v1",
        bge_model=getattr(s, "world_v2_recall_embedding_model", None) or "bge-m3",
        onebot_api_url=(getattr(s, "napcat_api_url", None) or getattr(s, "onebot_api_url", None) or "http://127.0.0.1:3000").rstrip("/"),
        onebot_access_token=getattr(s, "napcat_access_token", None) or getattr(s, "onebot_access_token", None) or None,
        onebot_event_token=getattr(s, "napcat_event_token", None) or getattr(s, "onebot_event_token", None) or None,
        target_user_id=target_uid,
        counterpart_name=(os.getenv("MIND_V3_COUNTERPART_NAME") or "").strip() or "对方",
        deepseek_reasoning_effort=(
            os.getenv("MIND_V3_DEEPSEEK_REASONING_EFFORT") or "low"
        ).strip().lower(),
        openrouter_api_key=openrouter_key,
        openrouter_base_url=openrouter_base,
        openrouter_model=openrouter_model,
        openrouter_reasoning_effort=(
            os.getenv("MIND_V3_OPENROUTER_REASONING_EFFORT") or "off"
        ).strip().lower(),
        tokenhub_api_key=tokenhub_key,
        tokenhub_base_url=tokenhub_base,
        tokenhub_model=tokenhub_model,
        tokenhub_reasoning_effort=(
            os.getenv("MIND_V3_TOKENHUB_REASONING_EFFORT") or "off"
        ).strip().lower(),
        mind_output_mode=output_mode,
        bookkeeper_debounce_seconds=debounce_s,
        fg_temperature_deepseek=_env_float("MIND_V3_FG_TEMPERATURE_DEEPSEEK", 1.3),
        fg_temperature_tokenhub_hy4=_env_float("MIND_V3_FG_TEMPERATURE_TOKENHUB_HY4", 0.78),
        fg_temperature_default=_env_float("MIND_V3_FG_TEMPERATURE_DEFAULT", 0.85),
        fg_frequency_penalty_deepseek=_env_float("MIND_V3_FG_FREQUENCY_PENALTY_DEEPSEEK", 0.28),
        fg_presence_penalty_deepseek=_env_float("MIND_V3_FG_PRESENCE_PENALTY_DEEPSEEK", 0.18),
        fg_frequency_penalty_tokenhub_hy4=_env_float("MIND_V3_FG_FREQUENCY_PENALTY_TOKENHUB_HY4", 0.12),
        fg_presence_penalty_tokenhub_hy4=_env_float("MIND_V3_FG_PRESENCE_PENALTY_TOKENHUB_HY4", 0.22),
    )
