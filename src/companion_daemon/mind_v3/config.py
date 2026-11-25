"""Mind v3 configuration — defaults to DeepSeek-V4.1-Flash with 1-line switch to Gemini 3.8 Flash."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from companion_daemon.config import Settings, get_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True, slots=True)
class MindV3Config:
    # Primary LLM route: "deepseek" (default: DeepSeek-V4.1-Flash, ~2.5s latency) or "gemini" (Gemini 3.8 Flash)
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
    feed_poll_interval_seconds: float = 1800.0
    ingress_coalesce_seconds: float = 1.4
    enable_pre_conscious_flash: bool = False  # Optional Pass 1; single-pass default hits ~2.5s & ¥26/mo


def _resolve_primary_provider() -> str:
    raw = (os.getenv("MIND_V3_PROVIDER") or "deepseek").strip().lower()
    return raw if raw in {"deepseek", "gemini"} else "deepseek"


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
    provider = (primary_provider or _resolve_primary_provider()).strip().lower()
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
    enable_flash = (os.getenv("MIND_V3_PRE_CONSCIOUS_FLASH") or "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }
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
        counterpart_name=os.getenv("MIND_V3_COUNTERPART_NAME") or "丁奥轩",
        enable_pre_conscious_flash=enable_flash,
    )
