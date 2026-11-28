"""Shared data models for the 3-Ring Mind v3 architecture (all timestamps Asia/Shanghai CST)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def to_shanghai(dt: datetime | str | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.astimezone(SHANGHAI_TZ) if dt.tzinfo else dt.replace(tzinfo=SHANGHAI_TZ)
    raw = str(dt).strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(SHANGHAI_TZ) if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI_TZ)
    except ValueError:
        return None


@dataclass(slots=True)
class ChatMessage:
    id: int | None
    speaker: str  # "user" | "self"
    text: str
    at: datetime
    modality: str = "text"  # "text" | "image" | "sticker" | "voice" | "photo" | "reaction" | "poke"
    platform_msg_id: str = ""
    recalled: bool = False
    seen_before_recall: bool = True
    attachments: list[dict[str, Any]] = field(default_factory=list)
    reply_to_msg_id: str = ""


@dataclass(slots=True)
class WorldEvent:
    event_id: str
    occurred_at: datetime
    causal_weight: str  # "ambient" | "causal"
    summary: str  # 1-line for ambient; 2-4 sentence objective factual account for causal
    unknown_boundary: str = ""  # Objective statement of what is NOT yet known/decided
    involved_npcs: tuple[str, ...] = ()
    shared_with_user: bool = False
    irreversible: bool = False


@dataclass(slots=True)
class EpisodicMemory:
    mem_id: str
    kind: str  # "prehistory" | "episodic_chat" | "episodic_world" | "counterpart_fact" | "self_detail" | "idioculture"
    text: str
    occurred_at: datetime
    known_by: set[str] = field(default_factory=lambda: {"self"})
    embedding: list[float] | None = None
    prospective_at: datetime | None = None  # Exact CST datetime for minute-accurate countdown!
    superseded_by: str | None = None


@dataclass(slots=True)
class NPCProfile:
    npc_id: str
    name: str
    relation: str
    recent_state: str
    open_notes: list[str] = field(default_factory=list)
    last_updated_at: datetime | None = None


@dataclass(slots=True)
class EmbodiedState:
    location: str = "华东师大宿舍"
    current_activity: str = "空闲休息"
    physical_friction: str = ""
    appearance: str = "穿干净舒服的日常卫衣，自然黑色中长发松松披着或扎低马尾"
    physical_feel: str = "精力正常"
    awake_hours: float = 4.0
    asleep: bool = False
    slept_well: bool = True
    weather: str = "上海多云，14°C"
    co_presence: str = "室友周祺也在宿舍各自忙各自的"
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "current_activity": self.current_activity,
            "physical_friction": self.physical_friction,
            "appearance": self.appearance,
            "physical_feel": self.physical_feel,
            "awake_hours": self.awake_hours,
            "asleep": self.asleep,
            "slept_well": self.slept_well,
            "weather": self.weather,
            "co_presence": self.co_presence,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EmbodiedState":
        return cls(
            location=str(data.get("location") or "华东师大宿舍"),
            current_activity=str(data.get("current_activity") or "空闲休息"),
            physical_friction=str(data.get("physical_friction") or ""),
            appearance=str(data.get("appearance") or "穿干净舒服的日常卫衣"),
            physical_feel=str(data.get("physical_feel") or "精力正常"),
            awake_hours=float(data.get("awake_hours") or 4.0),
            asleep=bool(data.get("asleep", False)),
            slept_well=bool(data.get("slept_well", True)),
            weather=str(data.get("weather") or "上海多云，14°C"),
            co_presence=str(data.get("co_presence") or ""),
            updated_at=to_shanghai(data.get("updated_at")),
        )


@dataclass(slots=True)
class LivingNotebook:
    """Anti-snowball concrete-event anchored subjective notebook (ZERO abstract bp numbers!)."""

    concrete_anchors: list[str] = field(default_factory=list)
    current_mood: str = "平静放松"
    relational_feel: str = "在 QQ 读书/城市漫游群认识，平时偶尔私聊，关系靠真实相处自然生长"
    lingering_thoughts: list[str] = field(default_factory=list)
    idioculture: list[str] = field(default_factory=list)
    self_narrative: list[str] = field(default_factory=list)
    stable_portrait: list[str] = field(default_factory=list)
    undercurrents: list[str] = field(default_factory=list)
    counterpart_threads: list[str] = field(default_factory=list)
    dominant_tide: str = ""
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "concrete_anchors": list(self.concrete_anchors),
            "current_mood": self.current_mood,
            "relational_feel": self.relational_feel,
            "lingering_thoughts": list(self.lingering_thoughts),
            "idioculture": list(self.idioculture),
            "self_narrative": list(self.self_narrative),
            "stable_portrait": list(self.stable_portrait),
            "undercurrents": list(self.undercurrents),
            "counterpart_threads": list(self.counterpart_threads),
            "dominant_tide": self.dominant_tide,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LivingNotebook":
        return cls(
            concrete_anchors=[str(x) for x in (data.get("concrete_anchors") or [])],
            current_mood=str(data.get("current_mood") or "平静放松"),
            relational_feel=str(
                data.get("relational_feel")
                or "在 QQ 读书/城市漫游群认识，平时偶尔私聊，关系靠真实相处自然生长"
            ),
            lingering_thoughts=[str(x) for x in (data.get("lingering_thoughts") or [])],
            idioculture=[str(x) for x in (data.get("idioculture") or [])],
            self_narrative=[str(x) for x in (data.get("self_narrative") or [])],
            stable_portrait=[str(x) for x in (data.get("stable_portrait") or [])],
            undercurrents=[str(x) for x in (data.get("undercurrents") or [])],
            counterpart_threads=[str(x) for x in (data.get("counterpart_threads") or [])],
            dominant_tide=str(data.get("dominant_tide") or "").strip(),
            updated_at=to_shanghai(data.get("updated_at")),
        )


@dataclass(slots=True)
class ScheduledWake:
    wake_id: str
    kind: str  # "come_back" | "micro_followup" | "aftermath"
    due_at: datetime
    note: str
    messages: list[str] = field(default_factory=list)
    created_after_msg_id: int = 0
    status: str = "pending"  # "pending" | "fired" | "cancelled"


@dataclass(slots=True)
class MindAction:
    inner_thought: str = ""
    messages: list[str] = field(default_factory=list)
    sticker: str | None = None
    voice_text: str | None = None
    react_emoji: str | None = None
    photo_scene: str | None = None
    web_search_query: str | None = None
    poke: bool = False
    recall_own_last: bool = False
    wait_for_more: bool = False
    come_back_minutes: int | None = None
    come_back_note: str | None = None
    micro_followup: str | None = None
    micro_followup_seconds: int | None = None
    aftermath_seconds: int | None = None
    collect_sticker_note: str | None = None
    life_intention: str | None = None
    notebook_update: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CallTelemetry:
    recorded_at: datetime
    provider: str
    model: str
    purpose: str
    latency_ms: int
    prompt_tokens: int
    cache_hit_tokens: int
    completion_tokens: int
    cost_cny: float
    error: str = ""
