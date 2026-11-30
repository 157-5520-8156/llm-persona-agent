"""Mind v3 — Ring 3 Unified Outreach & Attention Governor (`OutreachGovernor`).

Architectural boundary (strict Brain-in-a-Vat purity):
- Lives 100% in Ring 3 (channel/sensory coordination) — ZERO bloat in Ring 1 (`MindCore`).
- NEVER intercepts, censors, or modifies any explicit choice the character has already made
  (messages, stickers, pokes, reactions, recalls, explicit `come_back`, or rapid bursts).
- ONLY governs *automatic background wakeups* (when the environment or subconscious nudges
  her attention back to QQ) using:
  1. 4 explicit priority tiers (Tier 0 Direct -> Tier 1 Afterglow -> Tier 2 High Salience -> Tier 3 Ambient Ripple)
  2. Continuous exponential-decay social pressure `P` (half-life 3.0h; released on counterpart reply;
     augmented by unanswered-streak friction; never a rigid midnight-reset daily cap)
  3. Bounded 2-stage mid-range Attention Afterglow (`Wave 0` 25-110s -> `Wave 1` 5-20m / rare `hot_lull` ->
     `Wave 2` 60-150m deeper reflection -> `Wave 3` >=16h long rumination)
  4. Single-slot pending wake absorption (prevents back-to-back colliding proactive wakes)
  5. Pure observational telemetry & neutral factual tool-repetition mirror (ZERO swallowing!)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import math
import secrets
from typing import Any

from .clock import Clock, resolve_clock
from .models import SHANGHAI_TZ, ChatMessage, to_shanghai
from .store import MindV3Store

TIER_DIRECT = 0          # Counterpart real-world interactions, explicit come_back, prospective_reminder, sleep winddown
TIER_AFTERGLOW = 1       # Wave 0/1/2/3 attention afterglow & rare hot-chat drop-off fallback
TIER_HIGH_SALIENCE = 2   # High-precision BGE 20y echo, irreversible major turn, surfaced dominant_tide
TIER_AMBIENT_RIPPLE = 3  # Routine world_event, passive_feed resonance, circadian_wake

DEFAULT_HALF_LIFE_HOURS = 3.0
KV_KEY = "outreach_governor_state"

_TOOL_LABELS_ZH: dict[str, str] = {
    "sticker": "表情包",
    "poke": "拍一拍",
    "react_emoji": "贴表情",
    "recall": "撤回",
    "voice": "语音",
    "photo": "随手拍",
    "micro_followup": "十几秒补一句",
    "short_continue": "几秒后接着说",
}


@dataclass(frozen=True, slots=True)
class GovernorDecision:
    allowed: bool
    tier: int
    reason: str
    social_pressure: float
    effective_pressure: float
    unanswered_rounds: int


@dataclass(frozen=True, slots=True)
class SensoryArrivalDecision:
    deliver_now: bool
    reason: str
    effective_resistance: float
    penetration_pressure: float
    glance_probability: float
    oldest_wait_minutes: float


def classify_wakeup_tier(
    wakeup_kind: str,
    *,
    is_real_world_interaction: bool = False,
    is_irreversible_major: bool = False,
    is_bge_20y_echo: bool = False,
    has_dominant_tide: bool = False,
) -> int:
    wk = (wakeup_kind or "").strip().lower()
    if is_real_world_interaction or wk in {
        "world_interaction",
        "come_back",
        "prospective_reminder",
        "circadian_winddown",
        "short_continue",
    }:
        return TIER_DIRECT
    if wk in {
        "self_aftermath",
        "afterglow_w1",
        "afterglow_w2",
        "hot_lull",
        "quiet_rumination",
    }:
        return TIER_AFTERGLOW
    if wk == "solitary_spillover" or is_bge_20y_echo or is_irreversible_major or has_dominant_tide:
        return TIER_HIGH_SALIENCE
    return TIER_AMBIENT_RIPPLE


def count_trailing_unanswered_rounds(recent: list[ChatMessage]) -> tuple[int, datetime | None]:
    """Count distinct trailing self rounds (bubbles within 20m = 1 round) since last user message."""
    if not recent or recent[-1].speaker != "self":
        return 0, (recent[-1].at.astimezone(SHANGHAI_TZ) if recent else None)
    unanswered = 0
    anchor: datetime | None = None
    last_user_at: datetime | None = None
    for m in reversed(recent):
        if m.speaker == "user":
            last_user_at = m.at.astimezone(SHANGHAI_TZ)
            break
        m_at = m.at.astimezone(SHANGHAI_TZ)
        if anchor is None or (anchor - m_at).total_seconds() > 1200.0:
            unanswered += 1
            anchor = m_at
    return unanswered, last_user_at


class OutreachGovernor:
    """Ring 3 unified attention/outreach coordinator persisted inside `kv_state`."""

    def __init__(
        self,
        store: MindV3Store,
        *,
        half_life_hours: float = DEFAULT_HALF_LIFE_HOURS,
        clock: Clock | None = None,
    ) -> None:
        self.store = store
        self.half_life_hours = max(0.25, float(half_life_hours))
        self._clock: Clock = resolve_clock(clock)

    # -------------------- State Persistence --------------------
    def _load(self) -> dict[str, Any]:
        raw = self.store.load_kv(KV_KEY)
        if isinstance(raw, dict):
            return dict(raw)
        return {}

    def _save(self, state: dict[str, Any], *, at: datetime) -> None:
        self.store.save_kv(KV_KEY, state, at=at)

    def _decayed_pressure(self, state: dict[str, Any], now: datetime) -> float:
        raw_p = float(state.get("social_pressure") or 0.0)
        if raw_p <= 1e-4:
            return 0.0
        updated = to_shanghai(state.get("pressure_updated_at"))
        if updated is None:
            return max(0.0, raw_p)
        dt_h = max(0.0, (now - updated).total_seconds() / 3600.0)
        if dt_h <= 0.0:
            return max(0.0, raw_p)
        decayed = raw_p * (0.5 ** (dt_h / self.half_life_hours))
        return 0.0 if decayed < 0.005 else round(decayed, 4)

    def _path_bucket(self, state: dict[str, Any], path: str) -> dict[str, int]:
        by_path = state.setdefault("by_path", {})
        if not isinstance(by_path, dict):
            by_path = {}
            state["by_path"] = by_path
        bucket = by_path.get(path)
        if not isinstance(bucket, dict):
            bucket = {"fired": 0, "spoke": 0, "silent": 0, "suppressed": 0}
            by_path[path] = bucket
        for k in ("fired", "spoke", "silent", "suppressed"):
            bucket.setdefault(k, 0)
        return bucket

    def _prune_tool_events(self, state: dict[str, Any], now: datetime) -> list[dict[str, str]]:
        raw = state.get("tool_events_24h")
        if not isinstance(raw, list):
            state["tool_events_24h"] = []
            return []
        cutoff = now - timedelta(hours=24.0)
        kept: list[dict[str, str]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            dt = to_shanghai(item.get("at"))
            tool = str(item.get("tool") or "").strip()
            if dt is not None and dt >= cutoff and tool:
                kept.append({"at": dt.isoformat(), "tool": tool})
        state["tool_events_24h"] = kept[-160:]
        return state["tool_events_24h"]

    # -------------------- Counterpart Inbound Reset --------------------
    def on_inbound_message(self, now: datetime) -> None:
        """Release social pressure and reset active silence-span afterglow when counterpart speaks."""
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        state = self._load()
        cur_p = self._decayed_pressure(state, now_cst)
        state["social_pressure"] = round(cur_p * 0.25, 4)
        state["pressure_updated_at"] = now_cst.isoformat()
        state["last_inbound_at"] = now_cst.isoformat()
        # Reset silence-span afterglow progression cleanly
        state["afterglow_anchor_msg_id"] = 0
        state["afterglow_w1_done"] = False
        state["afterglow_w1_spoke"] = False
        state["afterglow_w2_done"] = False
        self._save(state, at=now_cst)

    # -------------------- Background Wakeup Admission --------------------
    def evaluate_wakeup(
        self,
        *,
        wakeup_kind: str,
        now: datetime,
        is_real_world_interaction: bool = False,
        is_irreversible_major: bool = False,
        is_bge_20y_echo: bool = False,
        has_dominant_tide: bool = False,
        anchor_msg_id: int = 0,
        record_suppression: bool = True,
    ) -> GovernorDecision:
        """Evaluate whether an automatic background wakeup should nudge her attention right now."""
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        wk = (wakeup_kind or "").strip().lower()
        tier = classify_wakeup_tier(
            wk,
            is_real_world_interaction=is_real_world_interaction,
            is_irreversible_major=is_irreversible_major,
            is_bge_20y_echo=is_bge_20y_echo,
            has_dominant_tide=has_dominant_tide,
        )
        state = self._load()
        base_p = self._decayed_pressure(state, now_cst)
        recent = self.store.recent_messages(limit=20)
        unanswered_rounds, _last_user = count_trailing_unanswered_rounds(recent)
        unanswered_friction = 1.2 * max(0, unanswered_rounds - 1)
        eff_p = round(base_p + unanswered_friction, 4)

        def _decide(allowed: bool, reason: str) -> GovernorDecision:
            if not allowed and record_suppression:
                b = self._path_bucket(state, wk or "unknown")
                b["suppressed"] = int(b.get("suppressed") or 0) + 1
                self._save(state, at=now_cst)
            return GovernorDecision(
                allowed=allowed,
                tier=tier,
                reason=reason,
                social_pressure=base_p,
                effective_pressure=eff_p,
                unanswered_rounds=unanswered_rounds,
            )

        # Tier 0: Direct counterpart real-world interactions, explicit come_back, scheduled reminders, sleep winddown
        if tier == TIER_DIRECT:
            return _decide(True, "tier0_direct")

        # Tier 3: Routine ambient life ripples (strictest restraint to avoid chatter & wasted tokens)
        if tier == TIER_AMBIENT_RIPPLE:
            last_pro = to_shanghai(state.get("last_proactive_spoke_at"))
            # Never stack another ambient proactive outreach while a previous proactive outreach
            # is still waiting on a reply from the counterpart (she has her own life to live!).
            if (
                unanswered_rounds >= 1
                and last_pro is not None
                and (_last_user is None or last_pro >= _last_user)
            ):
                return _decide(False, f"ambient_unanswered_proactive_wait:{unanswered_rounds}")
            if eff_p >= 0.70:
                return _decide(False, f"ambient_pressure_high:{eff_p:.2f}")
            # Require >= 180m breathing space after an earlier proactive outreach, and >= 60m after
            # the latest regular chat message (skip on empty conversation so unit tests stay clean).
            if last_pro is not None:
                pro_gap_m = (now_cst - last_pro).total_seconds() / 60.0
                if 0.0 <= pro_gap_m < 180.0:
                    return _decide(False, f"ambient_proactive_gap:{pro_gap_m:.1f}m")
            if recent:
                mins_since = (now_cst - recent[-1].at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0
                if 0.0 <= mins_since < 60.0:
                    return _decide(False, f"ambient_recent_chat_gap:{mins_since:.1f}m")
            return _decide(True, "tier3_ambient_clear")

        # Tier 2: High salience (BGE 20y strong echo / irreversible major event / surfaced dominant_tide)
        if tier == TIER_HIGH_SALIENCE:
            # Never punch through a pending unanswered message with a BGE echo / life ripple
            # unless an authentic surfaced dominant_tide is actively driving emotional urgency.
            if unanswered_rounds >= 1 and not has_dominant_tide:
                return _decide(False, f"high_salience_unanswered_wait:{unanswered_rounds}")
            if eff_p >= 1.80:
                return _decide(False, f"high_salience_pressure_cap:{eff_p:.2f}")
            return _decide(True, "tier2_high_salience_clear")

        # Tier 1: Unified Attention Afterglow (Wave 0 / Wave 1 / Hot Lull / Wave 2 / Wave 3)
        if wk == "self_aftermath":
            last_w0 = to_shanghai(state.get("last_aftermath_w0_at"))
            refractory_s = 900.0 if has_dominant_tide else 2700.0  # 15m high-tension vs 45m normal
            if last_w0 is not None and 0.0 <= (now_cst - last_w0).total_seconds() < refractory_s:
                return _decide(False, "afterglow_w0_refractory")
            return _decide(True, "tier1_w0_clear")

        if wk == "hot_lull":
            # Rare (~10% feel) pure-channel unintentional hot-chat drop-off fallback
            if eff_p >= 0.50:
                return _decide(False, f"hot_lull_pressure:{eff_p:.2f}")
            if unanswered_rounds > 1:
                return _decide(False, "hot_lull_unanswered_streak")
            last_lull = to_shanghai(state.get("last_hot_lull_at"))
            if last_lull is not None and 0.0 <= (now_cst - last_lull).total_seconds() < 4.0 * 3600.0:
                return _decide(False, "hot_lull_4h_refractory")
            if anchor_msg_id > 0 and int(state.get("afterglow_anchor_msg_id") or 0) == anchor_msg_id and bool(state.get("afterglow_w1_done")):
                return _decide(False, "hot_lull_w1_already_done")
            return _decide(True, "tier1_hot_lull_clear")

        if wk == "afterglow_w1":
            if eff_p >= 1.60:
                return _decide(False, f"afterglow_w1_pressure:{eff_p:.2f}")
            if anchor_msg_id > 0 and int(state.get("afterglow_anchor_msg_id") or 0) == anchor_msg_id and bool(state.get("afterglow_w1_done")):
                return _decide(False, "afterglow_w1_already_done")
            return _decide(True, "tier1_w1_clear")

        if wk == "afterglow_w2":
            if eff_p >= 1.60:
                return _decide(False, f"afterglow_w2_pressure:{eff_p:.2f}")
            same_anchor = anchor_msg_id > 0 and int(state.get("afterglow_anchor_msg_id") or 0) == anchor_msg_id
            if same_anchor and bool(state.get("afterglow_w2_done")):
                return _decide(False, "afterglow_w2_already_done")
            # Wave 1 -> Wave 2 decay discipline: if Wave 1 already sent a QQ follow-up, skip Wave 2 (no nagging!)
            if same_anchor and bool(state.get("afterglow_w1_spoke")):
                return _decide(False, "afterglow_w1_already_spoke")
            return _decide(True, "tier1_w2_clear")

        # Wave 3 (`quiet_rumination`) or fallback
        if unanswered_rounds >= 2 and not has_dominant_tide:
            return _decide(False, "afterglow_w3_unanswered_streak")
        return _decide(True, "tier1_w3_clear")

    # -------------------- Outcome & Tool Observation (ZERO Censoring!) --------------------
    def record_wakeup_outcome(
        self,
        *,
        wakeup_kind: str,
        now: datetime,
        spoke_qq: bool,
        tier: int | None = None,
        anchor_msg_id: int = 0,
    ) -> None:
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        wk = (wakeup_kind or "unknown").strip().lower()
        resolved_tier = tier if tier is not None else classify_wakeup_tier(wk)
        state = self._load()
        cur_p = self._decayed_pressure(state, now_cst)

        if spoke_qq:
            if wk == "short_continue":
                # Part of an active reply continuation — never penalize ambient outreach or stamp proactive cooldown!
                delta = 0.0
            elif resolved_tier == TIER_DIRECT:
                delta = 0.25
                state["last_proactive_spoke_at"] = now_cst.isoformat()
            elif resolved_tier == TIER_AMBIENT_RIPPLE:
                delta = 1.0
                state["last_proactive_spoke_at"] = now_cst.isoformat()
            else:
                delta = 0.8
                state["last_proactive_spoke_at"] = now_cst.isoformat()
        else:
            # Silent private thought barely nudges pressure (never penalize inner reflection!)
            delta = 0.0 if wk == "short_continue" else 0.15

        state["social_pressure"] = round(min(6.0, cur_p + delta), 4)
        state["pressure_updated_at"] = now_cst.isoformat()

        bucket = self._path_bucket(state, wk)
        bucket["fired"] = int(bucket.get("fired") or 0) + 1
        if spoke_qq:
            bucket["spoke"] = int(bucket.get("spoke") or 0) + 1
        else:
            bucket["silent"] = int(bucket.get("silent") or 0) + 1

        if wk == "self_aftermath":
            state["last_aftermath_w0_at"] = now_cst.isoformat()
        elif wk == "hot_lull":
            state["last_hot_lull_at"] = now_cst.isoformat()
            if anchor_msg_id > 0:
                state["afterglow_anchor_msg_id"] = anchor_msg_id
            state["afterglow_w1_done"] = True
            state["afterglow_w1_spoke"] = bool(spoke_qq)
        elif wk == "afterglow_w1":
            if anchor_msg_id > 0:
                state["afterglow_anchor_msg_id"] = anchor_msg_id
            state["afterglow_w1_done"] = True
            state["afterglow_w1_spoke"] = bool(spoke_qq)
        elif wk == "afterglow_w2":
            if anchor_msg_id > 0:
                state["afterglow_anchor_msg_id"] = anchor_msg_id
            state["afterglow_w2_done"] = True

        self._save(state, at=now_cst)

    def mark_aftermath_w0_scheduled(self, now: datetime) -> None:
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        state = self._load()
        state["last_aftermath_w0_at"] = now_cst.isoformat()
        self._save(state, at=now_cst)

    def record_delivered_tools(
        self,
        delivered_tags: list[str],
        *,
        now: datetime,
        bubble_cadence: str = "",
    ) -> None:
        """Pure observational ledger of delivered expressive toys (NEVER blocks or swallows!)."""
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        state = self._load()
        events = self._prune_tool_events(state, now_cst)

        turn_tools: list[str] = []
        for item in delivered_tags or []:
            tag = str(item or "")
            if tag.startswith("sticker:"):
                turn_tools.append("sticker")
            elif tag == "poke":
                turn_tools.append("poke")
            elif tag.startswith("react:"):
                turn_tools.append("react_emoji")
            elif tag.startswith("recall:"):
                turn_tools.append("recall")
            elif tag.startswith("voice:"):
                turn_tools.append("voice")
            elif tag.startswith("photo:"):
                turn_tools.append("photo")
            elif tag.startswith("micro_followup:"):
                turn_tools.append("micro_followup")
            elif tag.startswith("short_continue:"):
                turn_tools.append("short_continue")
        if bubble_cadence in {"rapid", "escalating"}:
            turn_tools.append("rapid_burst")

        uniq_turn = list(dict.fromkeys(turn_tools))
        for t in uniq_turn:
            events.append({"at": now_cst.isoformat(), "tool": t})
        state["tool_events_24h"] = events[-160:]

        recent_seq = state.get("recent_turn_tools")
        seq = list(recent_seq) if isinstance(recent_seq, list) else []
        seq.append(uniq_turn)
        state["recent_turn_tools"] = seq[-8:]
        self._save(state, at=now_cst)

    def factual_tool_mirror(self, *, now: datetime | None = None) -> list[str]:
        """Return pure neutral factual notes when an expressive toy repeated recently.

        Never prescribes or forbids — simply gives objective self-awareness when she's over-using a toy
        (especially heavy/rare media like live photos or consecutive pokes/voices/reactions).
        """
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        state = self._load()
        notes: list[str] = []
        noted_photo = False

        raw_seq = state.get("recent_turn_tools")
        if isinstance(raw_seq, list) and len(raw_seq) >= 2:
            last2 = [set(x) for x in raw_seq[-2:] if isinstance(x, list)]
            if len(last2) >= 2:
                repeated = last2[0] & last2[1]
                # Skip sticker here because MindCore already has a dedicated 4-msg sticker recency check;
                # surface neutral facts for other expressive toys if used 2 turns in a row.
                for tool in ("poke", "react_emoji", "micro_followup", "short_continue", "recall", "voice", "photo"):
                    if tool in repeated:
                        label = _TOOL_LABELS_ZH.get(tool, tool)
                        notes.append(f"最近连续两轮都用了「{label}」")
                        if tool == "photo":
                            noted_photo = True

        # Pure factual recency mirror for live photos (heaviest real-life gesture; avoids back-to-back photo bursts
        # without ever blocking her if she genuinely wants to snap another photo).
        if not noted_photo:
            events = self._prune_tool_events(state, now_cst)
            photo_times: list[datetime] = []
            for item in events:
                if item.get("tool") != "photo":
                    continue
                at = to_shanghai(item.get("at"))
                if at is not None and at <= now_cst:
                    photo_times.append(at)
            recent_3h = [t for t in photo_times if (now_cst - t).total_seconds() <= 3.0 * 3600.0]
            if recent_3h:
                latest_photo = max(recent_3h)
                mins_ago = int(max(0.0, (now_cst - latest_photo).total_seconds()) // 60)
                if mins_ago <= 45:
                    notes.append(
                        f"大约 {max(1, mins_ago)} 分钟前刚刚发过一张照片"
                        f"（最近 3 小时已发 {len(recent_3h)} 张）"
                    )
                elif len(recent_3h) >= 2:
                    notes.append(
                        f"最近 3 小时已经发过 {len(recent_3h)} 张照片"
                    )

        return notes

    # -------------------- Single-Slot Pending Wake Absorption --------------------
    def absorb_stale_pending_wakes(
        self,
        *,
        exclude_kinds: tuple[str, ...] = ("world_interaction", "come_back"),
    ) -> int:
        """Cancel stale pending low-priority background wakes once she has woken up & seen QQ."""
        cancelled = 0
        for wake in self.store.pending_wakes():
            if wake.kind in exclude_kinds:
                continue
            if wake.kind in {"afterglow_w1", "afterglow_w2", "aftermath", "micro_followup", "short_continue"}:
                self.store.mark_wake_status(wake.wake_id, "cancelled")
                cancelled += 1
        return cancelled

    # -------------------- Continuous Physical Sensory Arrival (Zero Fixed Rules, Zero Mood Bias!) --------------------
    def evaluate_sensory_arrival(
        self,
        *,
        now: datetime,
        activity_absorption: float,
        asleep: bool,
        pending_items: list[dict[str, Any]],
        last_self_reply_at: datetime | None = None,
        step_seconds: float = 5.0,
        rng_sample: float | None = None,
    ) -> SensoryArrivalDecision:
        """Continuous physical sensory-penetration physics (strictly symmetric to social pressure P).

        Models whether unread phone notifications penetrate her current objective physical
        absorption resistance R(t) into conscious awareness. ZERO mood/relationship coupling,
        ZERO hardcoded minute windows, ZERO fixed message-count magic thresholds:
        - `asleep=True`: hard biological sleep isolation (waits until awake).
        - Phone-in-hand continuity: recent reply (<=3m) puts phone in hand (`eff_R = 0`), ramping
          smoothly back to `activity_absorption` over ~14 minutes of idle time so hot-chat never lags.
        - Continuous penetration pressure `S(t)` (half-life 4.0m) + smooth Weibull-like glance hazard
          over `step_seconds` produces organic, non-patterned physical arrival timing.
        """
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        if not pending_items:
            return SensoryArrivalDecision(False, "empty", 0.0, 0.0, 0.0, 0.0)

        oldest_wait_min = 0.0
        penetration_s = 0.0
        for item in pending_items:
            at_dt = to_shanghai(item.get("at")) or now_cst
            age_min = max(0.0, (now_cst - at_dt).total_seconds() / 60.0)
            if age_min > oldest_wait_min:
                oldest_wait_min = age_min
            mod = str(item.get("modality") or "text").strip().lower()
            weight = 0.24 if mod == "poke" else 0.16
            penetration_s += weight * (0.5 ** (age_min / 4.0))
        penetration_s = round(penetration_s, 4)

        if asleep:
            return SensoryArrivalDecision(
                deliver_now=False,
                reason="sleeping",
                effective_resistance=1.0,
                penetration_pressure=penetration_s,
                glance_probability=0.0,
                oldest_wait_minutes=round(oldest_wait_min, 2),
            )

        base_r = max(0.0, min(1.0, float(activity_absorption)))
        hand_scale = 1.0
        if last_self_reply_at is not None:
            idle_min = max(0.0, (now_cst - last_self_reply_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0)
            if idle_min <= 3.0:
                hand_scale = 0.0
            elif idle_min < 17.0:
                hand_scale = ((idle_min - 3.0) / 14.0) ** 1.5
        eff_r = round(max(0.0, min(1.0, base_r * hand_scale)), 4)

        if eff_r <= 0.10:
            return SensoryArrivalDecision(
                deliver_now=True,
                reason="phone_in_hand",
                effective_resistance=eff_r,
                penetration_pressure=penetration_s,
                glance_probability=1.0,
                oldest_wait_minutes=round(oldest_wait_min, 2),
            )

        # Continuous Weibull-like glance hazard (smooth from eff_r=0.10 upward; zero harsh cliff or fixed count!)
        r_excess = max(0.0, eff_r - 0.08)
        tau_base_min = 0.35 + 24.0 * (r_excess ** 1.85)
        tau_eff_min = max(0.35, tau_base_min * math.exp(-1.35 * penetration_s))
        step_min = max(1.0, float(step_seconds)) / 60.0
        time_shape = 0.45 + 1.25 * ((oldest_wait_min / tau_eff_min) ** 0.45)
        hazard = (step_min / tau_eff_min) * time_shape
        if penetration_s > eff_r:
            excess = penetration_s - eff_r
            hazard += (step_min / 0.35) * (1.0 - math.exp(-2.2 * excess))
        p_glance = max(0.0, min(1.0, 1.0 - math.exp(-max(0.0, hazard))))
        sample = (
            max(0.0, min(0.999999, float(rng_sample)))
            if rng_sample is not None
            else (secrets.randbelow(100000) / 100000.0)
        )
        deliver = sample < p_glance
        return SensoryArrivalDecision(
            deliver_now=deliver,
            reason="sensory_penetrated" if deliver else "absorbed_in_activity",
            effective_resistance=eff_r,
            penetration_pressure=penetration_s,
            glance_probability=round(p_glance, 5),
            oldest_wait_minutes=round(oldest_wait_min, 2),
        )

    # -------------------- Observability Snapshot (Health & Gardenia Dashboard) --------------------
    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        state = self._load()
        base_p = self._decayed_pressure(state, now_cst)
        recent = self.store.recent_messages(limit=20)
        unanswered_rounds, _ = count_trailing_unanswered_rounds(recent)
        eff_p = round(base_p + 1.2 * max(0, unanswered_rounds - 1), 4)

        events = self._prune_tool_events(state, now_cst)
        by_tool: dict[str, int] = {}
        for item in events:
            t = item["tool"]
            by_tool[t] = by_tool.get(t, 0) + 1

        by_path_raw = state.get("by_path")
        by_path = dict(by_path_raw) if isinstance(by_path_raw, dict) else {}

        pending = self.store.pending_wakes()
        pending_afterglow = [
            {
                "kind": w.kind,
                "due_at": w.due_at.astimezone(SHANGHAI_TZ).isoformat(),
                "note": w.note[:80],
            }
            for w in pending
            if w.kind in {"aftermath", "afterglow_w1", "afterglow_w2"}
        ]

        return {
            "social_pressure": base_p,
            "effective_pressure": eff_p,
            "half_life_hours": self.half_life_hours,
            "unanswered_rounds": unanswered_rounds,
            "last_proactive_spoke_at": state.get("last_proactive_spoke_at"),
            "last_hot_lull_at": state.get("last_hot_lull_at"),
            "afterglow_state": {
                "anchor_msg_id": int(state.get("afterglow_anchor_msg_id") or 0),
                "w1_done": bool(state.get("afterglow_w1_done")),
                "w1_spoke": bool(state.get("afterglow_w1_spoke")),
                "w2_done": bool(state.get("afterglow_w2_done")),
                "pending": pending_afterglow,
            },
            "by_path": by_path,
            "by_tool_24h": by_tool,
        }


__all__ = [
    "DEFAULT_HALF_LIFE_HOURS",
    "GovernorDecision",
    "OutreachGovernor",
    "SensoryArrivalDecision",
    "TIER_AMBIENT_RIPPLE",
    "TIER_AFTERGLOW",
    "TIER_DIRECT",
    "TIER_HIGH_SALIENCE",
    "classify_wakeup_tier",
    "count_trailing_unanswered_rounds",
]
