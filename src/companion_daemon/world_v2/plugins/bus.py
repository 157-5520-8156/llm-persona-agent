"""In-Place Plugin Harness Bus for World V2 (`Occasion -> Present -> Consider -> Consequence`).

Organizes the 8 mature domain mechanisms of Girl-Agent into explicit, composable,
auditable plugins without splitting the repository into a parallel `v3` tree or
violating `AGENTS.md` agency boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol, runtime_checkable


VALID_PLUGIN_PHASES: frozenset[str] = frozenset(
    {"occasion", "present", "consider", "consequence"}
)


@dataclass(frozen=True)
class PluginDomainSpec:
    """Declarative specification and module ownership manifest for a World V2 plugin."""

    plugin_id: str
    title_zh: str
    phases: tuple[str, ...]
    owned_modules: tuple[str, ...]
    material_slices: tuple[str, ...]
    capabilities: tuple[str, ...]
    hard_boundaries: tuple[str, ...]
    summary: str

    def __post_init__(self) -> None:
        if not self.plugin_id or not self.plugin_id.strip():
            raise ValueError("plugin_id must not be empty")
        invalid = set(self.phases) - VALID_PLUGIN_PHASES
        if invalid:
            raise ValueError(f"Invalid plugin phases for {self.plugin_id}: {sorted(invalid)}")
        if not self.owned_modules:
            raise ValueError(f"Plugin {self.plugin_id} must declare at least one owned_module")


@runtime_checkable
class WorldPlugin(Protocol):
    """Protocol implemented by each domain organ plugin on the 4-stage spine."""

    @property
    def plugin_id(self) -> str: ...

    @property
    def spec(self) -> PluginDomainSpec: ...

    def enrich_inbound_present(
        self,
        packet: dict[str, object],
        materials: dict[str, object],
    ) -> None:
        """Participate in the `Present` stage of inbound context window compilation.

        Plugins may normalize or annotate their owned material slices, but must
        NEVER prescribe character behavior or override model-owned semantic choices.
        """
        ...

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        """Return a structured diagnostic snapshot of this plugin's state for the turn."""
        ...


class BaseWorldPlugin:
    """Base helper for concrete World V2 domain plugins."""

    _spec: PluginDomainSpec

    def __init__(self, spec: PluginDomainSpec) -> None:
        self._spec = spec

    @property
    def plugin_id(self) -> str:
        return self._spec.plugin_id

    @property
    def spec(self) -> PluginDomainSpec:
        return self._spec

    def enrich_inbound_present(
        self,
        packet: dict[str, object],
        materials: dict[str, object],
    ) -> None:
        _ = (packet, materials)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        active_slices = [
            key for key in self._spec.material_slices if key in materials and materials.get(key)
        ]
        return {
            "plugin_id": self.plugin_id,
            "title_zh": self._spec.title_zh,
            "phases": list(self._spec.phases),
            "active_material_slices": active_slices,
            "active": bool(active_slices),
            "context_window_present": bool(context_window),
        }


@dataclass
class PluginRegistry:
    """Deterministic registry of World V2 domain plugins."""

    _plugins: dict[str, WorldPlugin] = field(default_factory=dict)
    _disabled: set[str] = field(default_factory=set)

    def register(self, plugin: WorldPlugin) -> None:
        pid = plugin.plugin_id
        if pid in self._plugins:
            raise ValueError(f"Duplicate plugin registration: {pid}")
        self._plugins[pid] = plugin

    def disable(self, plugin_id: str) -> None:
        if plugin_id not in self._plugins:
            raise KeyError(f"Unknown plugin_id: {plugin_id}")
        self._disabled.add(plugin_id)

    def enable(self, plugin_id: str) -> None:
        if plugin_id not in self._plugins:
            raise KeyError(f"Unknown plugin_id: {plugin_id}")
        self._disabled.discard(plugin_id)

    def is_enabled(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins and plugin_id not in self._disabled

    def get(self, plugin_id: str) -> WorldPlugin:
        return self._plugins[plugin_id]

    def plugins(self, *, include_disabled: bool = False) -> tuple[WorldPlugin, ...]:
        if include_disabled:
            return tuple(self._plugins.values())
        return tuple(p for pid, p in self._plugins.items() if pid not in self._disabled)

    def run_present_hooks(
        self,
        packet: dict[str, object],
        materials: dict[str, object],
    ) -> list[str]:
        """Run `enrich_inbound_present` across all enabled plugins in registration order."""
        executed: list[str] = []
        for plugin in self.plugins():
            if "present" in plugin.spec.phases:
                plugin.enrich_inbound_present(packet, materials)
                executed.append(plugin.plugin_id)
        return executed

    def inspect_all(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, dict[str, object]]:
        return {
            plugin.plugin_id: plugin.inspect_turn_slice(materials, context_window)
            for plugin in self.plugins()
        }

    def verify_module_ownership(self, repo_root: Path) -> list[str]:
        """Verify that every module path claimed by any registered plugin exists on disk."""
        errors: list[str] = []
        for plugin in self.plugins(include_disabled=True):
            for rel_path in plugin.spec.owned_modules:
                abs_path = repo_root / rel_path
                if not abs_path.is_file():
                    errors.append(f"{plugin.plugin_id}: missing owned module {rel_path}")
        return errors

from datetime import datetime

_LIVE_STATUSES = frozenset({"active"})


def _material_entries(materials: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    if key == "affect":
        from ..present_prompt import affect_material_entries
        return affect_material_entries(materials.get(key))
    value = materials.get(key)
    if isinstance(value, dict):
        if "items" in value:
            value = value.get("items")
        elif "stable_turns" in value or "volatile_last_turn" in value:
            turns = [
                item
                for item in (value.get("stable_turns") or [])
                if isinstance(item, dict)
            ]
            last = value.get("volatile_last_turn")
            if isinstance(last, dict):
                turns.append(last)
            return turns
        else:
            value = None
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _is_live(entry: Mapping[str, object]) -> bool:
    status = entry.get("status")
    return status is None or status in _LIVE_STATUSES


def _instant(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None and value.utcoffset() is not None else None
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _elapsed_phrase(earlier: datetime, later: datetime) -> str | None:
    seconds = (later - earlier).total_seconds()
    if seconds < 0:
        return None
    if seconds < 60:
        return "刚刚"
    if seconds < 3_600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86_400:
        return f"{int(seconds // 3_600)} 小时前"
    return f"{int(seconds // 86_400)} 天前"


def _format_duration_human(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}分{sec}秒" if sec else f"{minutes}分钟"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}小时{mins}分" if mins else f"{hours}小时"
    days, rem_hours = divmod(hours, 24)
    return f"{days}天{rem_hours}小时" if rem_hours else f"{days}天"
