from __future__ import annotations
import hashlib
import json
def conversation_source_cluster_ref(*, actor_ref: str, channel: str) -> str:
    material = json.dumps(
        {"actor": actor_ref, "channel": channel},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "conversation:" + hashlib.sha256(material.encode()).hexdigest()
