"""Mind v3 — Pure 3-Ring Character-Centered Consciousness Engine.

Ring 1: Mind Core (`memory_river.py`, `llm_client.py`, `mind_core.py`)
Ring 2: Independent External World (`world_engine.py`, `external_feeds.py`)
Ring 3: Embodiment / Channel Plugins (`media_plugin.py`, `channel_qq.py`, `runtime.py`, `app.py`)
"""
from __future__ import annotations

from .config import MindV3Config, load_mind_v3_config
from .store import MindV3Store

__all__ = ["MindV3Config", "MindV3Store", "load_mind_v3_config"]
