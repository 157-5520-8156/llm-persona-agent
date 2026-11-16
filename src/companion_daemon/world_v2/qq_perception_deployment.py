from __future__ import annotations
from dataclasses import dataclass
import logging
from pathlib import Path
import sqlite3
from companion_daemon.config import Settings
from .model_usage_budget import usage_store_for_settings
from .perception_authority_provisioning import (
    PERCEPTION_CONSENT_ID,
    PERCEPTION_PRIVACY_POLICY_ID,
    PERCEPTION_VISION_CAPABILITY_ID,
)
from .perception_vision_transport import SQLiteDurableVisionPerceptionTransport
from .qq_attachment_archive import QQAttachmentArchive, QQOneBotAttachmentArchiver
_LOG = logging.getLogger(__name__)
PERCEPTION_ACCOUNT_ID = "account:world-v2:perception"
_REQUIRED_AUTHORITY = (
    ("CapabilityGranted", PERCEPTION_VISION_CAPABILITY_ID),
    ("ConsentGranted", PERCEPTION_CONSENT_ID),
    ("PrivacyPolicyRevised", PERCEPTION_PRIVACY_POLICY_ID),
)
@dataclass(frozen=True, slots=True)
class QQPerceptionDeploymentBundle:
    input_source: QQAttachmentArchive
    transport: SQLiteDurableVisionPerceptionTransport
    budget_limit: int
    archiver: QQOneBotAttachmentArchiver
    def close(self) -> None:
        self.transport.close()
def _provisioned_authority_present(*, database_path: Path, world_id: str) -> bool:
    if not database_path.exists():
        return False
    try:
        connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        for event_type, entity_id in _REQUIRED_AUTHORITY:
            row = connection.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id = ? "
                "AND json_extract(event_json, '$.event_type') = ? "
                "AND event_json LIKE ?",
                (world_id, event_type, f"%{entity_id}%"),
            ).fetchone()
            if row is None or int(row[0]) < 1:
                return False
        return True
    except sqlite3.Error:
        return False
    finally:
        connection.close()
def build_qq_perception_deployment(
    *,
    settings: Settings,
    world_id: str,
    api_url: str,
    access_token: str | None = None,
) -> QQPerceptionDeploymentBundle | None:
    missing: list[str] = []
    if settings.world_v2_perception_budget_limit <= 0:
        missing.append("PERCEPTION_BUDGET_LIMIT (0 disables the lane)")
    if not settings.qwen_api_key:
        missing.append("QWEN_API_KEY")
    database_path = Path(settings.database_path)
    if not missing and not _provisioned_authority_present(
        database_path=database_path, world_id=world_id
    ):
        missing.append(
            "perception enforcement authority "
            "(scripts/provision_world_v2_perception_authority.py)"
        )
    if missing:
        _LOG.warning(
            "world v2 perception lane disabled for %s; missing: %s",
            world_id,
            ", ".join(missing),
        )
        return None
    archive = QQAttachmentArchive(Path(settings.attachment_cache_path) / "qq-c2c-v2")
    transport = SQLiteDurableVisionPerceptionTransport(
        database_path,
        api_key=settings.qwen_api_key,
        base_url=settings.qwen_base_url,
        model=settings.vision_model,
        thinking_disabled=True,
        usage_store=usage_store_for_settings(settings),
        world_id=world_id,
    )
    archiver = QQOneBotAttachmentArchiver(
        archive=archive, api_url=api_url, access_token=access_token
    )
    _LOG.warning(
        "world v2 perception lane enabled for %s (vision=%s, daily_limit=%d)",
        world_id,
        settings.vision_model,
        settings.world_v2_perception_budget_limit,
    )
    return QQPerceptionDeploymentBundle(
        input_source=archive,
        transport=transport,
        budget_limit=settings.world_v2_perception_budget_limit,
        archiver=archiver,
    )
__all__ = [
    "PERCEPTION_ACCOUNT_ID",
    "QQPerceptionDeploymentBundle",
    "build_qq_perception_deployment",
]
