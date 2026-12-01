"""Shared data models for the 3-Ring Mind v3 architecture (all timestamps Asia/Shanghai CST)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import math
from typing import Any

from .clock import SHANGHAI_TZ, now_shanghai as now_shanghai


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
    modality: str = "text"  # "text" | "image" | "sticker" | "voice" | "photo" | "react" | "poke"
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


VALID_LOCATION_KINDS: frozenset[str] = frozenset(
    {"residence", "campus_study", "dining", "public_venue", "transit"}
)

_HOME_CITY_ALIASES: dict[str, str] = {
    "shanghai": "shanghai",
    "上海": "shanghai",
    "jiaxing": "jiaxing",
    "嘉兴": "jiaxing",
}


def normalize_home_city(value: Any) -> str | None:
    """Normalize a structured city value into `'shanghai'` or `'jiaxing'`."""
    if not isinstance(value, str):
        return None
    return _HOME_CITY_ALIASES.get(value.strip().lower())


def normalize_location_kind(value: Any, *, default: str = "residence") -> str:
    """Normalize a location_kind value into the closed set of 5 physical venue kinds."""
    if value is None:
        return default
    raw = str(value).strip().lower()
    if not raw:
        return default
    if raw in VALID_LOCATION_KINDS:
        return raw
    return "public_venue"


@dataclass(slots=True)
class EmbodiedTransitionProposal:
    """Structured state-transition proposal emitted by WorldEngine/Bookkeeper and validated by WorldEngine."""

    location_kind: str | None = None
    location: str | None = None
    activity: str | None = None
    sleep_transition: str | None = None  # "enter" | "wake" | None
    activity_absorption: float | None = None
    co_presence: str | None = None
    physical_friction: str | None = None
    physical_feel: str | None = None
    appearance: str | None = None
    home_city: str | None = None

    @classmethod
    def from_dict(
        cls,
        data: Any,
        *,
        currently_asleep: bool = False,
    ) -> "EmbodiedTransitionProposal | None":
        if not isinstance(data, dict):
            return None

        def _clean_opt_str(val: Any) -> str | None:
            if not isinstance(val, str):
                return None
            s = val.strip()
            if not s or s.lower() in {"null", "none"}:
                return None
            return s

        raw_kind = _clean_opt_str(data.get("location_kind"))
        loc_kind = (
            normalize_location_kind(raw_kind, default="public_venue")
            if raw_kind is not None
            else None
        )
        loc = _clean_opt_str(data.get("location"))

        raw_act = data.get("activity") if "activity" in data else data.get("current_activity")
        act = _clean_opt_str(raw_act)

        sleep_trans: str | None = None
        raw_st = _clean_opt_str(data.get("sleep_transition"))
        if raw_st is not None and raw_st.lower() in {"enter", "wake"}:
            sleep_trans = raw_st.lower()
        elif isinstance(data.get("asleep"), bool):
            if data["asleep"]:
                sleep_trans = "enter"
            elif currently_asleep:
                sleep_trans = "wake"

        act_abs: float | None = None
        raw_abs = data.get("activity_absorption")
        if raw_abs is not None and not isinstance(raw_abs, bool):
            try:
                f = float(raw_abs)
                if math.isfinite(f):
                    act_abs = max(0.0, min(1.0, f))
            except (TypeError, ValueError):
                pass

        def _clean_clearable_str(key: str) -> str | None:
            if key not in data or not isinstance(data[key], str):
                return None
            s = data[key].strip()
            if s.lower() in {"null", "none"}:
                return None
            return s

        co_p = _clean_clearable_str("co_presence")
        phys_f = _clean_clearable_str("physical_friction")
        phys_feel = _clean_opt_str(data.get("physical_feel"))
        app = _clean_opt_str(data.get("appearance"))
        home_city = normalize_home_city(_clean_opt_str(data.get("home_city")))

        if all(
            v is None
            for v in (loc_kind, loc, act, sleep_trans, act_abs, co_p, phys_f, phys_feel, app, home_city)
        ):
            return None
        return cls(
            location_kind=loc_kind,
            location=loc,
            activity=act,
            sleep_transition=sleep_trans,
            activity_absorption=act_abs,
            co_presence=co_p,
            physical_friction=phys_f,
            physical_feel=phys_feel,
            appearance=app,
            home_city=home_city,
        )


@dataclass(slots=True)
class EmbodiedState:
    location: str = "华东师大宿舍"
    location_kind: str = "residence"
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
    # Universal sub-personal biological/autonomic physics (100% stimulus-agnostic, 0 vice-brain!)
    energy_level: float = 0.78          # Borbély two-process physiological energy [0.05, 1.0]
    sleep_debt_hours: float = 0.0       # Cumulative sleep debt hours [0.0, 12.0]
    core_affect_valence: float = 0.0    # Zillmann/Russell slow-decay core affect valence [-1.0, 1.0]
    core_affect_arousal: float = 0.0    # Autonomic residual arousal [0.0, 1.0]
    affect_updated_at: datetime | None = None
    activity_absorption: float = 0.10   # Objective physical sensory resistance R in [0.0, 1.0]
    home_city: str = ""                 # Canonical residence city when at residence ("shanghai" | "jiaxing" | "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "location_kind": self.location_kind,
            "home_city": self.home_city,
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
            "energy_level": round(float(self.energy_level), 4),
            "sleep_debt_hours": round(float(self.sleep_debt_hours), 3),
            "core_affect_valence": round(float(self.core_affect_valence), 4),
            "core_affect_arousal": round(float(self.core_affect_arousal), 4),
            "affect_updated_at": self.affect_updated_at.isoformat() if self.affect_updated_at else None,
            "activity_absorption": round(float(self.activity_absorption), 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EmbodiedState":
        def _clamp(val: Any, lo: float, hi: float, default: float) -> float:
            if val is None or isinstance(val, bool):
                return default
            try:
                f = float(val)
            except (TypeError, ValueError):
                return default
            if not math.isfinite(f):
                return default
            return max(lo, min(hi, f))

        asleep_flag = bool(data.get("asleep", False))
        default_abs = 1.0 if asleep_flag else 0.10
        raw_loc = data.get("location")
        return cls(
            location=str(raw_loc) if raw_loc is not None else "华东师大宿舍",
            location_kind=normalize_location_kind(data.get("location_kind"), default="residence"),
            current_activity=str(data.get("current_activity") or "空闲休息"),
            physical_friction=str(data.get("physical_friction") or ""),
            appearance=str(data.get("appearance") or "穿干净舒服的日常卫衣"),
            physical_feel=str(data.get("physical_feel") or "精力正常"),
            awake_hours=_clamp(data.get("awake_hours"), 0.0, 24.0, 4.0),
            asleep=asleep_flag,
            slept_well=bool(data.get("slept_well", True)),
            weather=str(data.get("weather") or "上海多云，14°C"),
            co_presence=str(data.get("co_presence") or ""),
            updated_at=to_shanghai(data.get("updated_at")),
            energy_level=_clamp(data.get("energy_level"), 0.05, 1.0, 0.78),
            sleep_debt_hours=_clamp(data.get("sleep_debt_hours"), 0.0, 12.0, 0.0),
            core_affect_valence=_clamp(data.get("core_affect_valence"), -1.0, 1.0, 0.0),
            core_affect_arousal=_clamp(data.get("core_affect_arousal"), 0.0, 1.0, 0.0),
            affect_updated_at=to_shanghai(data.get("affect_updated_at")),
            activity_absorption=_clamp(data.get("activity_absorption"), 0.0, 1.0, default_abs),
            home_city=normalize_home_city(data.get("home_city")) or "",
        )


@dataclass(slots=True)
class LivingNotebook:
    """Anti-snowball concrete-event anchored subjective notebook (ZERO abstract bp numbers!)."""

    concrete_anchors: list[str] = field(default_factory=list)
    current_mood: str = "平静放松"
    relational_feel: str = "在 QQ 读书/城市漫游群认识，平时偶尔私聊，关系靠真实相处自然生长"
    relational_knots: list[str] = field(default_factory=list)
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
            "relational_knots": list(self.relational_knots),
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
            relational_knots=[str(x) for x in (data.get("relational_knots") or [])],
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
    continue_seconds: int | None = None
    continue_note: str | None = None
    reply_to_snippet: str | None = None
    reply_to_bubble_index: int = 0
    collect_sticker_note: str | None = None
    life_intention: str | None = None
    notebook_update: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


def parse_affect_delta(
    raw_aff: Any,
    *,
    max_valence: float = 0.50,
    max_arousal: float = 0.50,
) -> tuple[float, float] | None:
    """Parse and clamp an `(valence_delta, arousal_delta)` perturbation; returns None below salient noise floor."""
    if not isinstance(raw_aff, dict):
        return None
    try:
        dv_f = float(raw_aff.get("valence") or 0.0)
        da_f = float(raw_aff.get("arousal") or 0.0)
    except (TypeError, ValueError):
        return None
    dv = max(-max_valence, min(max_valence, dv_f)) if math.isfinite(dv_f) else 0.0
    da = max(0.0, min(max_arousal, da_f)) if math.isfinite(da_f) else 0.0
    if abs(dv) >= 0.05 or da >= 0.05:
        return round(dv, 4), round(da, 4)
    return None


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
