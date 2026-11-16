from __future__ import annotations
from datetime import datetime
import hashlib
from .platform_action_executor import PlatformDispatchReceipt, PlatformDispatchRequest
class SimulatorIdentityResolver:
    def __init__(self, *, canonical_user_id: str) -> None:
        if not canonical_user_id:
            raise ValueError("simulator canonical_user_id must not be empty")
        self._canonical_user_id = canonical_user_id
    def resolve(self, *, platform: str, platform_user_id: str) -> tuple[str, str]:
        if platform != "simulator" or not platform_user_id:
            raise ValueError("simulator ingress requires the simulator platform and a user id")
        reference = f"user:{self._canonical_user_id}"
        return reference, reference
__all__ = ["SimulatorIdentityResolver"]
