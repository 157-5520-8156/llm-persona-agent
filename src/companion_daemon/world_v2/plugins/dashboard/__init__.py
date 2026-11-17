"""6-Domain Bento Dashboard & Room Projection Plugin (`plugins/dashboard`).

Encapsulates the 6-Domain Bento Panorama Dashboard (`dashboard_http.py`,
`dashboard_read_model.py`) and 2D/Godot Room & Avatar State Projection.
"""

from __future__ import annotations

from ..bus import BaseWorldPlugin, PluginDomainSpec


DASHBOARD_SPEC = PluginDomainSpec(
    plugin_id="dashboard",
    title_zh="六域 Bento 全景控制台与房间状态投影",
    phases=("present", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/dashboard_operator_http.py",
        "src/companion_daemon/world_v2/dashboard_home_snapshot.py",
        "src/companion_daemon/world_v2/dashboard_projection_composition.py",
        "src/companion_daemon/world_v2/room_projection.py",
    ),
    material_slices=(
        "stable_self",
        "lived_moment",
    ),
    capabilities=(
        "six_domain_bento_read_model",
        "realtime_sse_world_state_projection",
        "mind_inspector_markdown_export",
    ),
    hard_boundaries=(
        "dashboard_is_strictly_read_only_projection_never_mutates_world_state",
    ),
    summary=(
        "提供只读六域 Bento 全景仪表盘（/dashboard）与实时心智透视镜投影，"
        "严格隔离观测视图与世界账本写入权限。"
    ),
)


class DashboardPlugin(BaseWorldPlugin):
    """Plugin adapter for the Read-Only Dashboard & Mind Projection subsystem."""

    def __init__(self) -> None:
        super().__init__(DASHBOARD_SPEC)


def __getattr__(name: str) -> object:
    if name in {"DashboardHomeSnapshot", "DashboardHomeSnapshotModule"}:
        from ... import dashboard_home_snapshot

        return getattr(dashboard_home_snapshot, name)
    if name in {"DashboardProjectionAdapter", "DashboardPublicProjectionAdapter"}:
        from ... import dashboard_projection_composition

        return getattr(dashboard_projection_composition, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DASHBOARD_SPEC",
    "DashboardHomeSnapshot",
    "DashboardHomeSnapshotModule",
    "DashboardPlugin",
    "DashboardProjectionAdapter",
    "DashboardPublicProjectionAdapter",
]
