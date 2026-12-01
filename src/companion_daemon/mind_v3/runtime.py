"""Mind v3 — Ring 3 Runtime Orchestrator & Background Scheduler.

Wires Ring 1 (MemoryRiver, UnifiedLLMClient, MindCore), Ring 2 (ExternalFeedsClient, WorldEngine),
and Ring 3 (MediaPlugin, QQChannelPlugin) with:
- Multi-bubble ingress coalescing & deterministic micro_followup cancellation on interjection,
- Native multimodal image passthrough (zero vision-approval detour),
- Single-retry seamless 2-step web search (preserving up to 1,600 chars),
- Pure mechanical wake / world-tick / living-checkin asyncio scheduler (zero behavioral lockouts).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import hashlib
import inspect
import logging
import re
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .channel_qq import _BILIBILI_BV_RE, _BILIBILI_SHORT_RE, QQChannelPlugin
from .clock import Clock, resolve_clock
from .config import MindV3Config, load_mind_v3_config
from .interactions import (
    INTERACTION_KINDS,
    INTERACTION_PRESETS,
    build_interaction_world_event,
    build_receive_feedback_world_event,
    compute_eta_progress,
    create_interaction,
    get_interaction,
    list_interactions,
    update_interaction,
)
from .media_plugin import MediaPlugin
from .memory_river import (
    ACUTE_TENSION_AFFECT_DIMS,
    _cjk_bigrams,
    extract_prospective_datetime,
    infer_active_affect_dims,
)
from .mind_core import compute_stimulus_salience
from .models import (
    SHANGHAI_TZ,
    ChatMessage,
    MindAction,
    ScheduledWake,
    WorldEvent,
    to_shanghai,
)
from .outreach_governor import (
    TIER_DIRECT,
    OutreachGovernor,
)
from .store import MindV3Store

if TYPE_CHECKING:
    from .external_feeds import ExternalFeedsClient
    from .llm_client import UnifiedLLMClient
    from .memory_river import MemoryRiver
    from .mind_core import MindCore
    from .world_engine import WorldEngine

logger = logging.getLogger(__name__)

# Conversational cliffhangers / lead-ins where counterpart is likely still typing the next bubble
_INCOMPLETE_LEADIN_RE = re.compile(
    r"^(?:(?:诶|哎|唉|哎呀|对了|话说|那个)[\s，,]*){0,2}"
    r"(?:诶|哎|唉|哎呀|对了|话说|跟你说|跟你说个事|给你看|等等|等下|等会儿|等我一下|先别|先等|你猜|猜猜|你猜怎么着|"
    r"卧槽|我靠|不是|刚刚|我刚|听我说|有个事|我有个事|然后|而且|不过|但是|可是|结果|还有|另外|主要是|关键是|就是说|怎么说呢)"
    r"[\s!！?？~～…\.。]*$"
)
_TRAILING_CLIFFHANGER_SUFFIXES = ("…", "...", "——", "—", "，", "、", ":", "：")


class MindV3Runtime:
    """Async runtime coordinating Mind v3 ingress, wakes, world ticks, and living check-ins."""

    def __init__(
        self,
        config: MindV3Config | None = None,
        *,
        store: MindV3Store | None = None,
        memory: "MemoryRiver | Any | None" = None,
        llm: "UnifiedLLMClient | Any | None" = None,
        background_llm: "UnifiedLLMClient | Any | None" = None,
        feeds: "ExternalFeedsClient | Any | None" = None,
        world: "WorldEngine | Any | None" = None,
        media: MediaPlugin | None = None,
        qq: QQChannelPlugin | None = None,
        mind: "MindCore | Any | None" = None,
        reply_target_factory: Callable[..., Any] | None = None,
        pacing_enabled: bool = True,
        clock: Clock | None = None,
    ) -> None:
        self.config = config if config is not None else load_mind_v3_config()
        self._clock: Clock = resolve_clock(clock)
        self.clock: Clock = self._clock
        self._owns_store = store is None
        self.store = store if store is not None else MindV3Store(self.config.db_path, clock=self._clock)

        owns_default_llm = llm is None
        if llm is None:
            from .llm_client import UnifiedLLMClient

            llm = UnifiedLLMClient(self.config, store=self.store, clock=self._clock)
        self.llm = llm

        # Separate DeepSeek JSON Cold-Writer for background bookkeeping / world_engine / consolidation
        # when primary voice runs on OpenRouter (keeps foreground pure-text and background strict-JSON).
        if background_llm is not None:
            self.background_llm = background_llm
            self._owns_background_llm = False
        elif (
            owns_default_llm
            and self.config.primary_provider in {"openrouter", "tokenhub"}
            and bool(self.config.deepseek_api_key)
        ):
            from .llm_client import UnifiedLLMClient

            self.background_llm = UnifiedLLMClient(
                self.config, store=self.store, provider_override="deepseek", clock=self._clock
            )
            self._owns_background_llm = True
        elif (
            owns_default_llm
            and self.config.primary_provider == "deepseek"
            and "pro" in (self.config.deepseek_model or "").lower()
            and bool(self.config.deepseek_api_key)
        ):
            from dataclasses import replace as _dc_replace

            from .llm_client import UnifiedLLMClient

            bg_cfg = _dc_replace(self.config, deepseek_model="deepseek-flash")
            self.background_llm = UnifiedLLMClient(
                bg_cfg, store=self.store, provider_override="deepseek", clock=self._clock
            )
            self._owns_background_llm = True
        else:
            self.background_llm = self.llm
            self._owns_background_llm = False

        if memory is None:
            from .memory_river import MemoryRiver

            memory = MemoryRiver(self.config, self.store, clock=self._clock)
        self.memory = memory

        if feeds is None:
            from .external_feeds import ExternalFeedsClient

            feeds = ExternalFeedsClient(self.config, wall_clock=self._clock)
        self.feeds = feeds

        if world is None:
            from .world_engine import WorldEngine

            world = WorldEngine(
                self.config,
                self.store,
                llm=self.background_llm,
                feeds=self.feeds,
                memory=self.memory,
                clock=self._clock,
            )
        self.world = world

        self.media = (
            media
            if media is not None
            else MediaPlugin(self.config, self.store, clock=self._clock)
        )
        self.qq = (
            qq
            if qq is not None
            else QQChannelPlugin(
                self.config,
                self.store,
                self.media,
                reply_target_factory=reply_target_factory,
                pacing_enabled=pacing_enabled,
                clock=self._clock,
            )
        )

        if mind is None:
            from .mind_core import MindCore

            mind = MindCore(
                self.config,
                self.store,
                self.memory,
                self.llm,
                bookkeeper_llm=self.background_llm,
                clock=self._clock,
            )
        self.mind = mind
        self.governor = OutreachGovernor(self.store, clock=self._clock)

        self._turn_lock = asyncio.Lock()
        self._bookkeep_lock = asyncio.Lock()
        self._sensory_lock = asyncio.Lock()
        self._pending_bookkeep_turns: list[dict[str, Any]] = []
        self._bookkeep_timer_task: asyncio.Task[None] | None = None
        self._ingress_buffer: list[ChatMessage] = []
        self._pending_sensory_wait_minutes: float = 0.0
        self._ingress_epoch: int = 0
        self._coalesce_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._scheduler_task: asyncio.Task[None] | None = None

        self._started_at: datetime | None = None
        self._last_wake_check_at: datetime | None = None
        self._last_world_tick_at: datetime | None = None
        self._last_checkin_at: datetime | None = None
        self._last_organic_trigger_at: datetime | None = None
        self._last_bookkeep_at: datetime | None = None
        self._last_backfill_report: dict[str, Any] | None = None
        self._backfill_task: asyncio.Task[None] | None = None

    def _record_turn_studio(
        self,
        *,
        at: datetime,
        wakeup_kind: str,
        user_text: str,
        action: MindAction,
    ) -> None:
        """Persist bounded last-40 turn studio entries (`<想>` + bubbles) for Dashboard Inner Voice."""
        raw = self.store.load_kv("recent_turn_studio", [])
        items = list(raw) if isinstance(raw, list) else []
        items.append(
            {
                "at": at.astimezone(SHANGHAI_TZ).isoformat(),
                "wakeup_kind": wakeup_kind,
                "user_text": str(user_text or "")[:320],
                "inner_thought": str(action.inner_thought or "")[:600],
                "self_messages": [str(m)[:320] for m in (action.messages or [])][:8],
                "voice_text": str(action.voice_text or "")[:240],
                "sticker": str(action.sticker or "")[:60],
                "photo_scene": str(action.photo_scene or "")[:240],
                "life_intention": str(action.life_intention or "")[:160],
            }
        )
        self.store.save_kv("recent_turn_studio", items[-40:], at=at)

    def _live_physiology(self, now: datetime) -> dict[str, float | bool]:
        if hasattr(self.world, "live_physiology_snapshot"):
            try:
                return dict(self.world.live_physiology_snapshot(now))
            except Exception:
                pass
        emb = self.world.load_embodied()
        return {
            "asleep": bool(getattr(emb, "asleep", False)),
            "awake_hours": float(getattr(emb, "awake_hours", 4.0)),
            "sleep_debt_hours": float(getattr(emb, "sleep_debt_hours", 0.0)),
            "energy_level": float(getattr(emb, "energy_level", 0.78)),
            "core_affect_valence": float(getattr(emb, "core_affect_valence", 0.0)),
            "core_affect_arousal": float(getattr(emb, "core_affect_arousal", 0.0)),
            "activity_absorption": float(getattr(emb, "activity_absorption", 0.10)),
        }

    def _last_self_reply_at(self) -> datetime | None:
        own = self.store.recent_own_messages(1)
        msg_at = to_shanghai(own[-1].at) if own else None
        kv_at = to_shanghai(self.store.load_kv("last_phone_interaction_at"))
        if msg_at is not None and kv_at is not None:
            return msg_at if msg_at >= kv_at else kv_at
        return msg_at or kv_at

    def _record_phone_interaction(self, at: datetime) -> None:
        self.store.save_kv("last_phone_interaction_at", at.astimezone(SHANGHAI_TZ).isoformat(), at=at)

    def _load_sensory_inbox(self) -> list[dict[str, Any]]:
        raw = self.store.load_kv("pending_sensory_inbox")
        if isinstance(raw, list):
            return [dict(x) for x in raw if isinstance(x, dict) and x.get("id")]
        return []

    def _save_sensory_inbox(self, items: list[dict[str, Any]], *, at: datetime) -> None:
        self.store.save_kv("pending_sensory_inbox", items[-200:], at=at)

    def _resolve_sensory_messages(self, items: list[dict[str, Any]]) -> list[ChatMessage]:
        wanted_ids = {int(it["id"]) for it in items if it.get("id") is not None}
        if not wanted_ids:
            return []
        last_seen = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
        if hasattr(self.store, "messages_by_ids"):
            rows = self.store.messages_by_ids(wanted_ids)
        else:
            rows = self.store.recent_messages(limit=250)
        out = [
            m
            for m in rows
            if m.id is not None
            and m.id in wanted_ids
            and m.id > last_seen
            and not (m.recalled and not m.seen_before_recall)
        ]
        out.sort(key=lambda m: (m.at, m.id or 0))
        return out

    async def poll_sensory_inbox(
        self,
        *,
        now: datetime | None = None,
        rng_sample: float | None = None,
        step_seconds: float = 5.0,
    ) -> MindAction | None:
        """Evaluate continuous physical sensory-arrival pressure on unread phone notifications."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        async with self._sensory_lock:
            pending = self._load_sensory_inbox()
            if not pending:
                return None
            # Prune any items already recalled unseen before evaluating penetration pressure!
            visible_msgs = self._resolve_sensory_messages(pending)
            visible_id_set = {m.id for m in visible_msgs if m.id is not None}
            cleaned_pending = [it for it in pending if int(it["id"]) in visible_id_set]
            if len(cleaned_pending) != len(pending):
                self._save_sensory_inbox(cleaned_pending, at=turn_now)
            if not cleaned_pending:
                return None

            phys = self._live_physiology(turn_now)
            dec = self.governor.evaluate_sensory_arrival(
                now=turn_now,
                activity_absorption=float(phys["activity_absorption"]),
                asleep=bool(phys["asleep"]),
                pending_items=cleaned_pending,
                last_self_reply_at=self._last_self_reply_at(),
                step_seconds=step_seconds,
                rng_sample=rng_sample,
            )
            if not dec.deliver_now:
                return None
            popped_items = list(cleaned_pending)
            popped_ids = {int(it["id"]) for it in popped_items}
            remaining = [it for it in self._load_sensory_inbox() if int(it["id"]) not in popped_ids]
            self._save_sensory_inbox(remaining, at=turn_now)
            wait_min = dec.oldest_wait_minutes

        if not visible_msgs:
            return None

        # Only fire conscious-perception side effects at the exact moment messages enter awareness!
        self._ingress_epoch += 1
        self.store.cancel_pending_micro_followups()
        self.governor.absorb_stale_pending_wakes()
        self.governor.on_inbound_message(turn_now)
        try:
            action = await self.handle_inbound_burst(
                visible_msgs,
                now=turn_now,
                sensory_wait_minutes=wait_min,
            )
        except Exception:
            # Restore unprocessed items so crash/network error NEVER silently drops overnight messages!
            last_seen = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
            unproc = [it for it in popped_items if int(it["id"]) > last_seen]
            if unproc:
                async with self._sensory_lock:
                    cur = self._load_sensory_inbox()
                    cur_ids = {int(it["id"]) for it in cur}
                    merged = [*unproc, *[it for it in cur if int(it["id"]) not in {int(u["id"]) for u in unproc}]]
                    if cur_ids != {int(it["id"]) for it in merged}:
                        self._save_sensory_inbox(merged, at=turn_now)
            raise
        # If aborted mid-flight by preemption before marking processed, restore any still-unprocessed IDs!
        last_seen_after = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
        still_unproc = [it for it in popped_items if int(it["id"]) > last_seen_after]
        if still_unproc:
            async with self._sensory_lock:
                cur = self._load_sensory_inbox()
                cur_ids = {int(it["id"]) for it in cur}
                to_restore = [it for it in still_unproc if int(it["id"]) not in cur_ids]
                if to_restore:
                    self._save_sensory_inbox([*to_restore, *cur], at=turn_now)
        return action

    # -------------------- OneBot Event Ingress & Coalescing --------------------
    async def ingest_onebot_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Accept a raw OneBot webhook payload without blocking the HTTP response on LLM turns."""
        parsed = self.qq.parse_onebot_event(payload)
        if parsed is None:
            return {"accepted": False, "reason": "ignored"}

        kind = str(parsed.get("kind") or "")
        if kind == "friend_recall":
            recalled_pid = str(parsed.get("platform_msg_id") or "")
            seen = bool(parsed.get("seen_before_recall", False))
            if recalled_pid:
                for buffered in self._ingress_buffer:
                    if buffered.platform_msg_id == recalled_pid:
                        buffered.recalled = True
                        buffered.seen_before_recall = seen
                if not seen:
                    async with self._sensory_lock:
                        pending = self._load_sensory_inbox()
                        if pending:
                            kept = [
                                it
                                for it in pending
                                if str(it.get("platform_msg_id") or "") != recalled_pid
                            ]
                            if len(kept) != len(pending):
                                self._save_sensory_inbox(
                                    kept,
                                    at=to_shanghai(parsed.get("at")) or self._clock.now(),
                                )
            return {
                "accepted": True,
                "kind": "friend_recall",
                "platform_msg_id": recalled_pid,
                "seen_before_recall": seen,
            }

        if kind in {"message", "poke"}:
            msg: ChatMessage = parsed["message"]
            if msg.platform_msg_id and self.store.message_exists_by_platform_id(msg.platform_msg_id):
                return {"accepted": False, "reason": "duplicate", "platform_msg_id": msg.platform_msg_id}

            self.store.add_message(msg)

            # Continuous physical sensory-arrival physics (live pacing mode only; ZERO mood/relationship bias!)
            # Checked BEFORE firing conscious side-effects so deferred unread messages NEVER preempt or leak!
            if self.qq.pacing_enabled:
                async with self._sensory_lock:
                    raw_pending = self._load_sensory_inbox()
                    # Prune any already-processed or unseen-recalled stale items BEFORE computing wait/pressure!
                    prior_msgs = self._resolve_sensory_messages(raw_pending) if raw_pending else []
                    valid_prior_ids = {m.id for m in prior_msgs if m.id is not None}
                    pending = [it for it in raw_pending if int(it["id"]) in valid_prior_ids]
                    entry = {
                        "id": msg.id,
                        "platform_msg_id": msg.platform_msg_id,
                        "at": msg.at.astimezone(SHANGHAI_TZ).isoformat(),
                        "modality": msg.modality,
                    }
                    combined = [*pending, entry]
                    phys = self._live_physiology(msg.at)
                    dec = self.governor.evaluate_sensory_arrival(
                        now=msg.at,
                        activity_absorption=float(phys["activity_absorption"]),
                        asleep=bool(phys["asleep"]),
                        pending_items=combined,
                        last_self_reply_at=self._last_self_reply_at(),
                        step_seconds=5.0,
                    )
                    if not dec.deliver_now:
                        self._save_sensory_inbox(combined, at=msg.at)
                        return {
                            "accepted": True,
                            "kind": kind,
                            "message_id": msg.id,
                            "platform_msg_id": msg.platform_msg_id,
                            "sensory_deferred": dec.reason,
                        }
                    if prior_msgs:
                        seen_buf_ids = {m.id for m in self._ingress_buffer if m.id is not None}
                        for pm in prior_msgs:
                            if pm.id not in seen_buf_ids:
                                self._ingress_buffer.append(pm)
                                seen_buf_ids.add(pm.id)
                        self._pending_sensory_wait_minutes = max(
                            self._pending_sensory_wait_minutes, dec.oldest_wait_minutes
                        )
                    if raw_pending:
                        self._save_sensory_inbox([], at=msg.at)

            # Message has consciously reached her phone screen: now bump epoch & cancel stale wakes!
            self._ingress_epoch += 1
            self.store.cancel_pending_micro_followups()
            self.governor.absorb_stale_pending_wakes()
            self.governor.on_inbound_message(msg.at)

            bvids = parsed.get("bilibili_bvids") or []
            if bvids:
                self.qq.set_shared_copresence(f"B站视频 {', '.join(bvids)}", at=msg.at)

            self._ingress_buffer.append(msg)
            self._schedule_coalesce_flush()
            return {
                "accepted": True,
                "kind": kind,
                "message_id": msg.id,
                "platform_msg_id": msg.platform_msg_id,
            }

        return {"accepted": False, "reason": "unsupported_kind"}

    def _compute_coalesce_delay(self, burst: list[ChatMessage]) -> float:
        """Adaptive wait-for-more debounce: wait longer on lead-ins, cliffhangers, or captionless images."""
        base = max(0.0, float(self.config.ingress_coalesce_seconds))
        wait_more = max(base, float(getattr(self.config, "ingress_wait_more_seconds", 4.5)))
        if not burst or base <= 0.0:
            return base
        last = burst[-1]
        text = (last.text or "").strip()
        if not text:
            return wait_more
        if last.modality in {"image", "sticker"} and text in {"[发来一张图片]", "[发来一个表情包]"}:
            return wait_more
        if _INCOMPLETE_LEADIN_RE.match(text):
            return wait_more
        if text.endswith(_TRAILING_CLIFFHANGER_SUFFIXES) and len(text) <= 36:
            return wait_more
        return base

    def _schedule_coalesce_flush(self) -> None:
        if self._coalesce_task is not None and not self._coalesce_task.done():
            self._coalesce_task.cancel()
        delay = self._compute_coalesce_delay(self._ingress_buffer)
        self._coalesce_task = asyncio.create_task(self._coalesce_and_dispatch(delay))

    async def _coalesce_and_dispatch(self, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            burst = list(self._ingress_buffer)
            self._ingress_buffer.clear()
            wait_min = self._pending_sensory_wait_minutes
            self._pending_sensory_wait_minutes = 0.0
            if not burst:
                return
            await self.handle_inbound_burst(burst, sensory_wait_minutes=wait_min)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error flushing coalesced inbound burst")

    async def flush_ingress_now(self) -> MindAction | None:
        """Immediately flush buffered ingress messages (primarily for tests / graceful shutdown)."""
        if self._coalesce_task is not None and not self._coalesce_task.done():
            self._coalesce_task.cancel()
            try:
                await self._coalesce_task
            except asyncio.CancelledError:
                pass
        burst = list(self._ingress_buffer)
        self._ingress_buffer.clear()
        wait_min = self._pending_sensory_wait_minutes
        self._pending_sensory_wait_minutes = 0.0
        if not burst:
            return None
        return await self.handle_inbound_burst(burst, sensory_wait_minutes=wait_min)

    # -------------------- Core Inbound / Check-in / Wake Handlers --------------------
    async def handle_inbound_burst(
        self,
        messages: list[ChatMessage],
        *,
        now: datetime | None = None,
        image_data_urls: list[str] | None = None,
        sensory_wait_minutes: float = 0.0,
    ) -> MindAction:
        """Process a coalesced burst of inbound user messages into a single MindCore turn."""
        if not messages:
            return MindAction()

        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        async with self._turn_lock:
            turn_epoch = self._ingress_epoch
            # Ensure all burst messages exist in SQLite store and cancel pending ephemeral wakes.
            self.store.cancel_pending_micro_followups()
            self.governor.absorb_stale_pending_wakes()
            self.governor.on_inbound_message(turn_now)
            prev_seen_id_start = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
            fresh_messages: list[ChatMessage] = []
            for m in messages:
                if m.id is None:
                    self.store.add_message(m)
                if m.recalled and not m.seen_before_recall:
                    continue
                if m.id is not None and m.id <= prev_seen_id_start:
                    continue
                fresh_messages.append(m)
            if not fresh_messages:
                return MindAction()
            messages = fresh_messages

            # Prepare native multimodal image data URLs (zero vision approval detour!).
            resolved_images: list[str] = [u for u in (image_data_urls or []) if u]
            latest_user_attachment = resolved_images[-1] if resolved_images else ""
            load_images_from_atts = not resolved_images

            for m in messages:
                if m.recalled and not m.seen_before_recall:
                    continue
                for att in m.attachments or []:
                    if load_images_from_atts and att.get("kind") == "image" and len(resolved_images) < 4:
                        candidate = str(att.get("url") or att.get("path") or att.get("file") or "").strip()
                        if candidate:
                            data_url = await self.media.load_image_as_data_url(
                                candidate,
                                onebot_api_url=self.config.onebot_api_url,
                                access_token=self.config.onebot_access_token,
                            )
                            if data_url:
                                resolved_images.append(data_url)
                                latest_user_attachment = data_url
                            elif not latest_user_attachment:
                                latest_user_attachment = candidate
                    elif att.get("kind") == "record":
                        transcript = await self.media.transcribe_inbound_voice(
                            att,
                            onebot_api_url=self.config.onebot_api_url,
                            access_token=self.config.onebot_access_token,
                        )
                        if transcript:
                            m.text = transcript
                            if m.id:
                                self.store.update_message_text(m.id, transcript)
                rich_atts = [
                    a
                    for a in (m.attachments or [])
                    if isinstance(a, dict) and a.get("kind") in {"video", "forward", "file"}
                ]
                if rich_atts and hasattr(self.media, "enrich_inbound_rich_attachments"):
                    try:
                        enriched_rich = await asyncio.wait_for(
                            self.media.enrich_inbound_rich_attachments(
                                text=m.text or "",
                                attachments=rich_atts,
                                onebot_api_url=self.config.onebot_api_url,
                                access_token=self.config.onebot_access_token,
                            ),
                            timeout=18.0,
                        )
                        if enriched_rich:
                            m.text = enriched_rich
                            if m.id:
                                self.store.update_message_text(m.id, enriched_rich)
                    except Exception as exc:
                        logger.warning("Inbound rich attachment enrichment skipped: %s", exc)

            # Resolve & watch inbound Bilibili video (BV1... or b23.tv shortlink; fail-open, bounded timeout)
            for m in reversed(messages):
                if m.recalled and not m.seen_before_recall:
                    continue
                msg_text = m.text or ""
                bvids = _BILIBILI_BV_RE.findall(msg_text)
                has_shortlink = bool(_BILIBILI_SHORT_RE.search(msg_text))
                if bvids or has_shortlink:
                    bvid = bvids[0] if bvids else ""
                    summary = ""
                    if hasattr(self.media, "enrich_inbound_bilibili"):
                        try:
                            bili_res = await asyncio.wait_for(
                                self.media.enrich_inbound_bilibili(msg_text),
                                timeout=18.0,
                            )
                            if bili_res is not None:
                                bvid = bili_res[0] or bvid
                                summary = bili_res[1] or ""
                        except Exception as exc:
                            logger.warning("Inbound Bilibili watch skipped: %s", exc)
                    if summary and "【对方分享的B站视频实看：" not in msg_text:
                        updated_txt = f"{msg_text}\n【对方分享的B站视频实看：{summary}】"[:4000]
                        m.text = updated_txt
                        if m.id:
                            self.store.update_message_text(m.id, updated_txt)
                    if bvid:
                        title = "" if summary else await self._fetch_bilibili_title(bvid)
                        desc = (
                            f"B站视频（{bvid}）"
                            if summary
                            else (f"B站视频《{title}》（{bvid}）" if title else f"B站视频 {bvid}")
                        )
                        self.qq.set_shared_copresence(desc, at=turn_now)
                    break

            query_hint = " ".join(
                m.text
                for m in messages
                if m.text and not (m.recalled and not m.seen_before_recall)
            ).strip()
            phys = self._live_physiology(turn_now)
            prospective_cues = (
                self.memory.prospective_countdown_cues(turn_now)
                if hasattr(self.memory, "prospective_countdown_cues")
                else []
            )
            nb_live = self.store.load_notebook()
            open_arcs = (
                self.world._active_open_causal_events(turn_now, limit=6)
                if hasattr(self.world, "_active_open_causal_events")
                else self.store.open_causal_events(limit=6)
            )
            open_arc_sums = [e.summary for e in open_arcs]
            recent_chain_msgs = self.store.recent_messages(limit=24)
            visible_chain_msgs = [
                m
                for m in recent_chain_msgs
                if m.modality in {"text", "voice"}
                and not (m.recalled and not m.seen_before_recall)
                and (m.text or "").strip()
            ]
            if hasattr(self.mind, "_collect_logical_chat_turns"):
                logical_rt = self.mind._collect_logical_chat_turns(visible_chain_msgs, now_cst=turn_now)
                user_rt = [txt for _, spk, txt in logical_rt if spk == "user"]
                chain_texts = [txt for _, _, txt in logical_rt] if len(user_rt) >= 2 else user_rt
            else:
                chain_texts = [
                    m.text.strip()
                    for m in visible_chain_msgs
                    if m.speaker == "user"
                    and 0.0 <= (turn_now - m.at.astimezone(SHANGHAI_TZ)).total_seconds() <= 1500.0
                ]
            live_affect_dims = infer_active_affect_dims(nb_live.current_mood, nb_live.dominant_tide)
            has_acute_aff = any(d in ACUTE_TENSION_AFFECT_DIMS for d in live_affect_dims)
            inbound_gap_h = (
                self.mind._compute_silence_gap_hours(turn_now, is_inbound=True)
                if hasattr(self.mind, "_compute_silence_gap_hours")
                else self._silence_gap_hours(turn_now)
            )
            phasic_jolt, _van_reason = compute_stimulus_salience(
                query_hint,
                prospective_cues=prospective_cues,
                concrete_anchors=nb_live.concrete_anchors,
                open_causal_summaries=open_arc_sums,
                chain_texts=chain_texts,
                burst_count=len(messages),
                wakeup_kind="inbound_qq",
                has_dominant_tide=bool((nb_live.dominant_tide or "").strip()),
                has_active_affect=has_acute_aff,
                silence_gap_hours=inbound_gap_h,
            )
            rpw_params = inspect.signature(self.world.render_present_world).parameters
            rpw_kw: dict[str, Any] = {}
            if "compact_inbound" in rpw_params:
                rpw_kw["compact_inbound"] = True
            if "query_hint" in rpw_params:
                rpw_kw["query_hint"] = query_hint
            if "phasic_jolt" in rpw_params:
                rpw_kw["phasic_jolt"] = phasic_jolt
            world_block = self.world.render_present_world(turn_now, **rpw_kw)
            qq_feed_block = self.qq.render_sensory_feed(turn_now, is_inbound=True)
            sensory_arrival_note = ""
            if sensory_wait_minutes >= 2.0:
                w_mins = max(2, int(round(sensory_wait_minutes)))
                w_span = f"约 {w_mins // 60} 小时" if w_mins >= 90 else f"约 {w_mins} 分钟"
                sensory_arrival_note = f"（刚腾出手或醒来拿起手机，看到 {w_span} 前发来的未读消息）"
            prev_inner_thread = self.store.load_kv("active_inner_thread")

            think_params = inspect.signature(self.mind.think).parameters
            think_extra: dict[str, Any] = {}
            if "energy_level" in think_params:
                think_extra["energy_level"] = float(phys["energy_level"])
            if "phasic_jolt" in think_params:
                think_extra["phasic_jolt"] = phasic_jolt
            if "sensory_arrival_note" in think_params:
                think_extra["sensory_arrival_note"] = sensory_arrival_note
            elif sensory_arrival_note:
                qq_feed_block = f"{sensory_arrival_note}\n{qq_feed_block}"

            action, _tel = await self.mind.think(
                now=turn_now,
                wakeup_kind="inbound_qq",
                world_block=world_block,
                qq_feed_block=qq_feed_block,
                query_hint=query_hint,
                image_data_urls=resolved_images or None,
                web_search_result="",
                **think_extra,
            )

            # Seamless 2-step web search (runs at most ONCE; preserves full up to 1,600 chars!)
            if action.web_search_query and action.web_search_query.strip():
                search_result = await self.media.search_web(action.web_search_query.strip())
                action, _tel_search = await self.mind.think(
                    now=turn_now,
                    wakeup_kind="inbound_qq",
                    world_block=world_block,
                    qq_feed_block=qq_feed_block,
                    query_hint=query_hint,
                    image_data_urls=resolved_images or None,
                    web_search_result=search_result,
                    **think_extra,
                )

            # Mid-turn preemption: if counterpart sent newer messages while LLM was thinking, drop stale reply
            # BEFORE marking messages processed AND roll back any `active_inner_thread` written by aborted turn!
            if self._ingress_epoch > turn_epoch:
                self.store.save_kv(
                    "active_inner_thread",
                    prev_inner_thread if isinstance(prev_inner_thread, list) else [],
                    at=turn_now,
                )
                logger.info(
                    "Preempted stale outbound turn (epoch %d -> %d); yielding to newer inbound messages",
                    turn_epoch,
                    self._ingress_epoch,
                )
                return action

            # Mark these user messages as honestly read only once this turn is not preempted.
            max_seen_id = max((m.id or 0) for m in messages)
            prev_seen_id = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
            if max_seen_id > prev_seen_id:
                self.store.save_kv("last_processed_user_msg_id", max_seen_id, at=turn_now)

            # Explicit yield (`wait_for_more`): actively staring at chat waiting for his next bubble -> phone in hand!
            if (
                action.wait_for_more
                and not action.messages
                and not action.voice_text
                and not action.sticker
                and not action.photo_scene
            ):
                self._record_phone_interaction(turn_now)
                await self._reconcile_world_from_action(action, now=turn_now)
                return action

            reply_to_platform_id = next(
                (m.platform_msg_id for m in reversed(messages) if m.platform_msg_id),
                "",
            )
            embodied = self.world.load_embodied()
            da_params = inspect.signature(self.qq.deliver_action).parameters
            da_extra: dict[str, Any] = {}
            if "energy_level_override" in da_params:
                da_extra["energy_level_override"] = float(phys["energy_level"])
            delivered = await self.qq.deliver_action(
                action,
                now=turn_now,
                reply_to_platform_id=reply_to_platform_id,
                latest_user_attachment=latest_user_attachment,
                embodied=embodied,
                should_preempt=lambda: self._ingress_epoch > turn_epoch,
                **da_extra,
            )
            if delivered:
                self._record_phone_interaction(turn_now)
            self.governor.record_delivered_tools(
                delivered,
                now=turn_now,
                bubble_cadence=str(getattr(self.qq, "last_bubble_cadence", "")),
            )
            if delivered:
                if self._ingress_epoch == turn_epoch:
                    self._sync_shared_events_from_outbound(action, now=turn_now)
                else:
                    sent_bubbles = [
                        item.split(":", 2)[2]
                        for item in delivered
                        if item.startswith("message:") and item.count(":") >= 2
                    ]
                    if sent_bubbles:
                        self._sync_shared_events_from_outbound(MindAction(messages=sent_bubbles), now=turn_now)
            await self._reconcile_world_from_action(action, now=turn_now)
            if (
                delivered
                and hasattr(self.world, "stall_active_personal_threads")
                and (
                    phasic_jolt
                    or has_acute_aff
                    or (len(chain_texts) >= 3 and len("".join(action.messages or [])) >= 36)
                )
            ):
                self.world.stall_active_personal_threads(
                    now=turn_now,
                    reason="刚才专心回QQ消息去了，先搁在一边",
                )
            self._record_turn_studio(
                at=turn_now,
                wakeup_kind="inbound_qq",
                user_text=query_hint,
                action=action,
            )
            self._enqueue_bookkeep_turn(
                at=turn_now,
                wakeup_kind="inbound_qq",
                user_text=query_hint,
                action=action,
                delivered_msg_id=self.store.latest_message_id(),
            )
            return action

    async def run_living_checkin(
        self,
        *,
        now: datetime | None = None,
        hint: str = "",
        wakeup_kind: str = "living_checkin",
        governor_tier: int | None = None,
        anchor_msg_id: int = 0,
    ) -> MindAction | None:
        """Periodic / come_back / world_event / afterglow wakeup; silently skipped while asleep."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        async with self._turn_lock:
            turn_epoch = self._ingress_epoch
            embodied = self.world.load_embodied()
            if embodied.asleep:
                return None
            # Post-lock TOCTOU check: if counterpart sent any newer message before this continuation ran, abort!
            if (
                wakeup_kind in {"short_continue", "self_aftermath"}
                and anchor_msg_id > 0
                and self.store.latest_message_id() != anchor_msg_id
            ):
                return None

            # Single-slot absorption: she is awake & checking QQ now, so cancel older lower-tier pending wakes.
            self.governor.absorb_stale_pending_wakes()

            phys = self._live_physiology(turn_now)
            nb_ck = self.store.load_notebook()
            prosp_ck = (
                self.memory.prospective_countdown_cues(turn_now)
                if hasattr(self.memory, "prospective_countdown_cues")
                else []
            )
            _acute_ck = {"hurt", "sadness", "loneliness", "anger", "resentment", "anxiety"}
            ck_aff_dims = infer_active_affect_dims(nb_ck.current_mood, nb_ck.dominant_tide)
            phasic_jolt, _ = compute_stimulus_salience(
                hint,
                prospective_cues=prosp_ck,
                concrete_anchors=nb_ck.concrete_anchors,
                wakeup_kind=wakeup_kind,
                has_dominant_tide=bool((nb_ck.dominant_tide or "").strip()),
                has_active_affect=any(d in _acute_ck for d in ck_aff_dims),
            )
            rpw_params = inspect.signature(self.world.render_present_world).parameters
            rpw_kw: dict[str, Any] = {}
            if "compact_inbound" in rpw_params and wakeup_kind == "solitary_spillover":
                rpw_kw["compact_inbound"] = True
                rpw_kw["query_hint"] = ""
            if "phasic_jolt" in rpw_params:
                rpw_kw["phasic_jolt"] = phasic_jolt
            world_block = self.world.render_present_world(turn_now, **rpw_kw)
            qq_feed_block = self.qq.render_sensory_feed(turn_now, is_inbound=False)

            think_params = inspect.signature(self.mind.think).parameters
            think_extra: dict[str, Any] = {}
            if "energy_level" in think_params:
                think_extra["energy_level"] = float(phys["energy_level"])
            if "phasic_jolt" in think_params:
                think_extra["phasic_jolt"] = phasic_jolt

            action, _tel = await self.mind.think(
                now=turn_now,
                wakeup_kind=wakeup_kind,
                world_block=world_block,
                qq_feed_block=qq_feed_block,
                query_hint=hint,
                image_data_urls=None,
                web_search_result="",
                **think_extra,
            )

            if action.web_search_query and action.web_search_query.strip():
                search_result = await self.media.search_web(action.web_search_query.strip())
                action, _ = await self.mind.think(
                    now=turn_now,
                    wakeup_kind=wakeup_kind,
                    world_block=world_block,
                    qq_feed_block=qq_feed_block,
                    query_hint=hint,
                    image_data_urls=None,
                    web_search_result=search_result,
                    **think_extra,
                )

            # Mid-flight counterpart interjection preemption for short_continue / self_aftermath!
            if wakeup_kind in {"short_continue", "self_aftermath"} and (
                self._ingress_epoch > turn_epoch
                or (anchor_msg_id > 0 and self.store.latest_message_id() != anchor_msg_id)
            ):
                logger.info(
                    "Preempted stale %s wakeup (epoch %d -> %d); counterpart interjected",
                    wakeup_kind,
                    turn_epoch,
                    self._ingress_epoch,
                )
                return None

            # Hard anti-loop guard: short_continue / self_aftermath wakeups must never re-chain themselves!
            if wakeup_kind in {"short_continue", "self_aftermath"}:
                action.continue_seconds = None
                action.continue_note = None
                action.aftermath_seconds = None
                action.micro_followup = None
                action.micro_followup_seconds = None

            has_outbound = bool(
                action.messages
                or action.sticker
                or action.voice_text
                or action.photo_scene
                or action.react_emoji
                or action.poke
                or action.recall_own_last
                or action.come_back_minutes
                or action.micro_followup
                or action.aftermath_seconds
                or action.continue_seconds
            )
            delivered: list[str] = []
            if has_outbound:
                da_params = inspect.signature(self.qq.deliver_action).parameters
                da_extra: dict[str, Any] = {}
                if "energy_level_override" in da_params:
                    da_extra["energy_level_override"] = float(phys["energy_level"])
                delivered = await self.qq.deliver_action(
                    action,
                    now=turn_now,
                    embodied=embodied,
                    should_preempt=lambda: self._ingress_epoch > turn_epoch,
                    **da_extra,
                )
                if delivered:
                    self._record_phone_interaction(turn_now)
                self.governor.record_delivered_tools(
                    delivered,
                    now=turn_now,
                    bubble_cadence=str(getattr(self.qq, "last_bubble_cadence", "")),
                )
                if delivered:
                    self._sync_shared_events_from_outbound(action, now=turn_now)

            spoke_qq = any(
                str(d).startswith(("message:", "voice:", "sticker:", "photo:")) or d == "poke"
                for d in delivered
            )
            self.governor.record_wakeup_outcome(
                wakeup_kind=wakeup_kind,
                now=turn_now,
                spoke_qq=spoke_qq,
                tier=governor_tier,
                anchor_msg_id=anchor_msg_id,
            )

            await self._reconcile_world_from_action(action, now=turn_now)
            self._record_turn_studio(
                at=turn_now,
                wakeup_kind=wakeup_kind,
                user_text=hint,
                action=action,
            )
            self._enqueue_bookkeep_turn(
                at=turn_now,
                wakeup_kind=wakeup_kind,
                user_text=hint,
                action=action,
                delivered_msg_id=self.store.latest_message_id(),
            )
            self._last_checkin_at = turn_now
            return action

    # -------------------- Endogenous Organic Triggers (Replaces Hourly Polling!) --------------------
    def _claim_organic_dedupe(self, key: str, *, now: datetime, ttl_hours: float = 24.0) -> bool:
        """Atomically record a trigger dedupe key in kv_state; returns False if recently fired."""
        raw = self.store.load_kv("organic_wake_dedupe")
        table: dict[str, str] = dict(raw) if isinstance(raw, dict) else {}
        cutoff = now - timedelta(hours=36.0)
        cleaned: dict[str, str] = {}
        for k, ts_raw in table.items():
            dt = to_shanghai(ts_raw)
            if dt is not None and dt >= cutoff:
                cleaned[str(k)] = dt.isoformat()
        prev = to_shanghai(cleaned.get(key))
        if prev is not None and (now - prev).total_seconds() < ttl_hours * 3600.0:
            return False
        cleaned[key] = now.astimezone(SHANGHAI_TZ).isoformat()
        if len(cleaned) > 120:
            ordered = sorted(cleaned.items(), key=lambda kv: kv[1])
            cleaned = dict(ordered[-120:])
        self.store.save_kv("organic_wake_dedupe", cleaned, at=now)
        return True

    def _silence_gap_hours(self, now: datetime) -> float:
        recent = self.store.recent_messages(limit=3)
        if not recent:
            return 0.0
        prior = [m for m in recent if m.at <= now]
        if not prior:
            return 0.0
        return max(0.0, (now - prior[-1].at).total_seconds() / 3600.0)

    def _has_unanswered_self_streak(self, *, count: int = 2) -> bool:
        """Human common-sense guard: avoid piling 3+ consecutive unprompted messages onto silence."""
        recent = self.store.recent_messages(limit=max(1, count))
        if len(recent) < count:
            return False
        return all(m.speaker == "self" for m in recent[-count:])

    def _is_cold_start_private(self, nb: Any | None = None) -> bool:
        """Single source of truth for cold-start 0-QQ privacy.

        Strictly requires at least one real counterpart message OR established shared idioculture.
        NEVER lets her own private `dominant_tide` (written by solitary_reflect) punch a hole in
        cold-start privacy!
        """
        has_user_chat = (
            self.store.has_user_message()
            if hasattr(self.store, "has_user_message")
            else True
        )
        if has_user_chat:
            return False
        nb_cur = nb if nb is not None else self.store.load_notebook()
        return not bool(getattr(nb_cur, "idioculture", None))

    async def _persist_world_semantic_takeaway(
        self,
        world_sem: dict[str, Any] | None,
        *,
        occurred_at: datetime,
    ) -> None:
        if not isinstance(world_sem, dict):
            return
        tk = str(world_sem.get("takeaway") or "").strip()
        if not tk or not hasattr(self.memory, "add_semantic_repertoire"):
            return
        try:
            await self.memory.add_semantic_repertoire(
                takeaway=tk,
                occurred_at=occurred_at,
                origin_hint=str(world_sem.get("origin_hint") or ""),
                replaces_keyword=str(world_sem.get("replaces") or ""),
                embed=True,
            )
        except Exception as exc:
            logger.warning("Failed persisting world semantic_takeaway: %s", exc)

    async def run_world_tick(self, *, now: datetime | None = None) -> WorldEvent | None:
        """Run one independent WorldEngine tick and close the World -> MemoryRiver -> Mind loop."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        meta_before = self.store.load_kv("world_meta")
        prev_woke_at = (
            str(meta_before.get("last_woke_up_at") or "")
            if isinstance(meta_before, dict)
            else ""
        )
        ev = await self.world.tick(now=turn_now)
        self._last_world_tick_at = turn_now
        raw_res_idx = list(getattr(self.world, "last_resolved_lingering_indices", []) or [])
        raw_res_map = dict(getattr(self.world, "last_resolved_lingering_map", {}) or {})
        if hasattr(self.world, "last_resolved_lingering_indices"):
            self.world.last_resolved_lingering_indices = []
        if hasattr(self.world, "last_resolved_lingering_map"):
            self.world.last_resolved_lingering_map = {}
        if raw_res_idx and hasattr(self.mind, "resolve_lingering_by_indices"):
            try:
                self.mind.resolve_lingering_by_indices(
                    raw_res_idx,
                    expected_texts=raw_res_map or None,
                    now=turn_now,
                )
            except Exception as exc:
                logger.warning("Failed resolving world-completed lingering thoughts: %s", exc)
        raw_res_cues = list(getattr(self.world, "last_resolved_cues", []) or [])
        if hasattr(self.world, "last_resolved_cues"):
            self.world.last_resolved_cues = []
        if raw_res_cues and getattr(self.world, "memory", None) is None and hasattr(self.memory, "complete_matching_prospective"):
            try:
                self.memory.complete_matching_prospective(raw_res_cues, now=turn_now)
            except Exception as exc:
                logger.warning("Failed clearing world-resolved prospective cues: %s", exc)
        raw_world_sem = getattr(self.world, "last_semantic_takeaway", None)
        pending_world_sem: dict[str, Any] | None = (
            dict(raw_world_sem)
            if isinstance(raw_world_sem, dict) and str(raw_world_sem.get("takeaway") or "").strip()
            else None
        )
        if pending_world_sem is not None:
            self.world.last_semantic_takeaway = None
        meta_after = self.store.load_kv("world_meta")
        new_woke_at = (
            str(meta_after.get("last_woke_up_at") or "")
            if isinstance(meta_after, dict)
            else ""
        )
        if new_woke_at and new_woke_at != prev_woke_at:
            if hasattr(self.mind, "apply_sleep_homeostasis"):
                try:
                    self.mind.apply_sleep_homeostasis(
                        now=turn_now,
                        slept_well=bool(self.world.load_embodied().slept_well),
                    )
                except Exception as exc:
                    logger.warning("Sleep homeostasis reset skipped: %s", exc)
            # Deliver any overnight unread phone notifications naturally upon waking!
            try:
                await self.poll_sensory_inbox(now=turn_now)
            except Exception as exc:
                logger.warning("Post-wake sensory inbox drain skipped: %s", exc)

        # Defer `world_sem` on awake `causal` ticks that will immediately run first-person
        # `solitary_reflect` so third-person `world_sem` never prematurely supersedes her old
        # schema before she gets to reflect on it first-person!
        will_reflect_causal = bool(
            ev is not None
            and ev.causal_weight == "causal"
            and not self.world.load_embodied().asleep
            and hasattr(self.mind, "solitary_reflect")
        )
        if pending_world_sem is not None and not will_reflect_causal:
            await self._persist_world_semantic_takeaway(pending_world_sem, occurred_at=turn_now)
            pending_world_sem = None

        if ev is None:
            return None

        # Wire #3: Persist ONLY genuine `causal` life events into long-term `episodic_world` (ToM protected!).
        # Routine `ambient` ticks (even when mentioning a roommate/parent) already update `npcs` and any
        # worthy angle/joke flows through `semantic_takeaway`, so they never flood foreground chat cards!
        if ev.causal_weight == "causal":
            if hasattr(self.memory, "add_episodic"):
                try:
                    ev_prosp = extract_prospective_datetime(ev.summary, ev.occurred_at)
                    await self.memory.add_episodic(
                        kind="episodic_world",
                        text=ev.summary,
                        occurred_at=ev.occurred_at,
                        known_by={"self"},
                        prospective_at=ev_prosp,
                        embed=True,
                    )
                except Exception as exc:
                    logger.warning("Failed persisting WorldEvent into MemoryRiver: %s", exc)

        if self.world.load_embodied().asleep:
            return ev

        # Hard cold-start life privacy invariant (strictly ZERO QQ wakeups until counterpart breaks ice;
        # private `dominant_tide` NEVER bypasses this lock!). Private `solitary_reflect` still runs!
        nb_now = self.store.load_notebook()
        if self._is_cold_start_private(nb_now):
            if ev.causal_weight == "causal" and hasattr(self.mind, "solitary_reflect"):
                cold_bge: dict[str, Any] | None = None
                if hasattr(self.memory, "match_bge_prehistory_resonance"):
                    try:
                        cand_c = await self.memory.match_bge_prehistory_resonance(ev.summary, threshold=0.65)
                        if cand_c and self._claim_organic_dedupe(str(cand_c["dedupe_key"]), now=turn_now, ttl_hours=48.0):
                            cold_bge = cand_c
                    except Exception as exc:
                        logger.warning("Cold-start BGE prehistory resonance check failed: %s", exc)
                sol_res: dict[str, Any] | None = None
                try:
                    sol_res = await self.run_solitary_reflection(
                        now=turn_now,
                        force=True,
                        reason_hint=str(cold_bge["spark"]) if cold_bge else ev.summary,
                        event_id=ev.event_id,
                    )
                except Exception as exc:
                    logger.warning("Cold-start private solitary reflection failed: %s", exc)
                if pending_world_sem is not None and not (isinstance(sol_res, dict) and sol_res.get("semantic_takeaway")):
                    await self._persist_world_semantic_takeaway(pending_world_sem, occurred_at=turn_now)
            else:
                logger.info(
                    "Cold-start life privacy: deferred QQ wakeup for world tick until counterpart breaks the ice"
                )
            return ev

        # Lever 1: Zero-LLM local BGE-M3 high-precision 20-year memory echo (cos >= 0.65, 48h dedupe)
        bge_spark: dict[str, Any] | None = None
        if hasattr(self.memory, "match_bge_prehistory_resonance"):
            try:
                cand = await self.memory.match_bge_prehistory_resonance(ev.summary, threshold=0.65)
                if cand and self._claim_organic_dedupe(str(cand["dedupe_key"]), now=turn_now, ttl_hours=48.0):
                    bge_spark = cand
            except Exception as exc:
                logger.warning("BGE prehistory resonance check failed (non-blocking): %s", exc)

        # Wire #4a: Inner-first digestion for causal external events (prevents raw "news broadcaster" QQ feel!).
        # She experiences & digests the event privately via `solitary_reflect` first; ONLY if her own inner mind
        # organically emits `[想找他]` does `run_solitary_reflection` bridge into Tier 2 `solitary_spillover` QQ outreach.
        if ev.causal_weight == "causal":
            if hasattr(self.mind, "solitary_reflect"):
                sol_res_open: dict[str, Any] | None = None
                try:
                    sol_res_open = await self.run_solitary_reflection(
                        now=turn_now,
                        force=True,
                        reason_hint=str(bge_spark["spark"]) if bge_spark else ev.summary,
                        event_id=ev.event_id,
                    )
                except Exception as exc:
                    logger.warning("Inner-first causal solitary reflection failed: %s", exc)
                if pending_world_sem is not None and not (
                    isinstance(sol_res_open, dict) and sol_res_open.get("semantic_takeaway")
                ):
                    await self._persist_world_semantic_takeaway(pending_world_sem, occurred_at=turn_now)
            else:
                wk_kind = "spontaneous_resonance" if bge_spark else "world_event"
                dec = self.governor.evaluate_wakeup(
                    wakeup_kind=wk_kind,
                    now=turn_now,
                    is_irreversible_major=bool(ev.irreversible),
                    is_bge_20y_echo=bool(bge_spark),
                    has_dominant_tide=bool((nb_now.dominant_tide or "").strip()),
                )
                if dec.allowed:
                    try:
                        await self.run_living_checkin(
                            now=turn_now,
                            hint=str(bge_spark["spark"]) if bge_spark else ev.summary,
                            wakeup_kind=wk_kind,
                            governor_tier=dec.tier,
                        )
                    except Exception as exc:
                        logger.warning("Immediate world_event digest failed: %s", exc)
                else:
                    logger.info("OutreachGovernor deferred %s (%s)", wk_kind, dec.reason)
            return ev

        # Skip low-priority ambient resonance spam if she already sent >=2 unanswered messages in a row
        if self._has_unanswered_self_streak(count=2):
            return ev

        # Wire #4b: High-precision BGE 20y echo on ambient sensory events (post-icebreak, governed by OutreachGovernor)
        if bge_spark:
            dec_bge = self.governor.evaluate_wakeup(
                wakeup_kind="spontaneous_resonance",
                now=turn_now,
                is_bge_20y_echo=True,
            )
            if dec_bge.allowed:
                try:
                    await self.run_living_checkin(
                        now=turn_now,
                        hint=str(bge_spark["spark"]),
                        wakeup_kind="spontaneous_resonance",
                        governor_tier=dec_bge.tier,
                    )
                except Exception as exc:
                    logger.warning("Ambient BGE 20y resonance wakeup failed: %s", exc)
            return ev

        # Wire #4c: 0ms equal-treatment 6D CCRT / idioculture / counterpart_threads / private & shared memory resonance!
        if hasattr(self.memory, "detect_organic_resonance"):
            nb = self.store.load_notebook()
            res_sig = inspect.signature(self.memory.detect_organic_resonance)
            res_kw: dict[str, Any] = {
                "now": turn_now,
                "silence_gap_hours": self._silence_gap_hours(turn_now),
                "lingering_thoughts": nb.lingering_thoughts,
                "idioculture": nb.idioculture,
            }
            if "counterpart_threads" in res_sig.parameters:
                res_kw["counterpart_threads"] = nb.counterpart_threads
            if "active_affect_dims" in res_sig.parameters:
                res_kw["active_affect_dims"] = infer_active_affect_dims(nb.current_mood, nb.dominant_tide)
            spark = self.memory.detect_organic_resonance(ev.summary, **res_kw)
            if spark:
                if spark.get("source") in {"counterpart_thread", "private_memory"} and hasattr(
                    self.mind, "solitary_reflect"
                ):
                    if self._claim_organic_dedupe(str(spark["dedupe_key"]), now=turn_now, ttl_hours=18.0):
                        try:
                            await self.run_solitary_reflection(
                                now=turn_now,
                                force=True,
                                reason_hint=str(spark["spark"]),
                                event_id=ev.event_id,
                            )
                        except Exception as exc:
                            logger.warning("Private/counterpart resonance reflection failed: %s", exc)
                elif spark.get("source") != "private_memory":
                    dec_amb = self.governor.evaluate_wakeup(
                        wakeup_kind="spontaneous_resonance",
                        now=turn_now,
                        has_dominant_tide=bool((nb.dominant_tide or "").strip()),
                    )
                    if dec_amb.allowed and self._claim_organic_dedupe(str(spark["dedupe_key"]), now=turn_now, ttl_hours=12.0):
                        try:
                            await self.run_living_checkin(
                                now=turn_now,
                                hint=str(spark["spark"]),
                                wakeup_kind="spontaneous_resonance",
                                governor_tier=dec_amb.tier,
                            )
                        except Exception as exc:
                            logger.warning("Ambient organic resonance wakeup failed: %s", exc)

        return ev

    async def run_organic_triggers(self, *, now: datetime | None = None) -> str | None:
        """0ms pure-CPU endogenous wakeup scanner (replaces blind hourly living_checkin polling).

        Wakes MindCore ONLY when a genuine human motivation fires:
        1. Morning circadian wake transition (once per calendar morning)
        2. Prospective countdown entering pre-event (15-75m) or post-event (20-120m) window
        3. Fresh unseen passive feed item hitting 6D CCRT / idioculture / lingering-thought / shared chat
        4. Late-night drowsiness transition (once per night so she winds down/sleeps organically)
        5. Prolonged unresolved silence (>=18h) triggering 6D CCRT rumination
        """
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        self._last_organic_trigger_at = turn_now
        embodied = self.world.load_embodied()
        if embodied.asleep:
            return None

        # 0. Slow-cycle equal-treatment life & Tier-1 identity consolidation (0ms check when not due!)
        # Guard with `_bookkeep_lock` so concurrent background bookkeeper writes cannot race with consolidation.
        if hasattr(self.mind, "consolidate_long_term_memory"):
            try:
                async with self._bookkeep_lock:
                    await self.mind.consolidate_long_term_memory(now=turn_now)
            except Exception as exc:
                logger.warning("Long-term memory consolidation failed (non-blocking): %s", exc)

        # 1. Morning wake transition (once per calendar day within 90m of waking; skip if she already spoke after waking)
        world_meta = self.store.load_kv("world_meta")
        if isinstance(world_meta, dict):
            woke_at = to_shanghai(world_meta.get("last_woke_up_at"))
            if woke_at is not None and 0.0 <= (turn_now - woke_at).total_seconds() <= 5400.0:
                wake_key = f"circadian_wake:{turn_now.date().isoformat()}"
                if self._claim_organic_dedupe(wake_key, now=turn_now, ttl_hours=18.0):
                    has_user_chat = (
                        self.store.has_user_message()
                        if hasattr(self.store, "has_user_message")
                        else True
                    )
                    if not has_user_chat:
                        logger.info("Cold-start life privacy: skipped circadian_wake before counterpart first message")
                    else:
                        recent_after_wake = self.store.recent_messages(limit=6)
                        already_spoke = any(
                            m.speaker == "self" and m.at >= (woke_at - timedelta(minutes=15))
                            for m in recent_after_wake
                        )
                        if not already_spoke:
                            dec_wake = self.governor.evaluate_wakeup(
                                wakeup_kind="circadian_wake",
                                now=turn_now,
                            )
                            if dec_wake.allowed:
                                await self.run_living_checkin(
                                    now=turn_now,
                                    hint="早上刚醒来，新的一天刚开始。",
                                    wakeup_kind="circadian_wake",
                                    governor_tier=dec_wake.tier,
                                )
                                return "circadian_wake"

        # 2. Prospective countdown triggers (equal-treatment: private -> solitary_reflect; shared -> QQ check-in!)
        if hasattr(self.memory, "prospective_trigger_candidates"):
            phys_org = self._live_physiology(turn_now)
            pt_params = inspect.signature(self.memory.prospective_trigger_candidates).parameters
            if "energy_level" in pt_params:
                prosp_cands = self.memory.prospective_trigger_candidates(
                    turn_now,
                    energy_level=float(phys_org["energy_level"]),
                )
            else:
                prosp_cands = self.memory.prospective_trigger_candidates(turn_now)
            for cand in prosp_cands:
                is_priv_prosp = bool(cand.get("is_private", False))
                slot_key = str(cand.get("slot_key") or cand["dedupe_key"])
                if is_priv_prosp:
                    if hasattr(self.mind, "solitary_reflect") and self._claim_organic_dedupe(
                        cand["dedupe_key"], now=turn_now, ttl_hours=24.0
                    ):
                        self._claim_organic_dedupe(slot_key, now=turn_now, ttl_hours=6.0)
                        await self.run_solitary_reflection(
                            now=turn_now,
                            force=True,
                            reason_hint=str(cand["hint"]),
                        )
                        return "solitary_reflection"
                    continue
                # Never stack multiple prospective reminders back-to-back when user hasn't replied yet
                if self._has_unanswered_self_streak(count=2):
                    continue
                if cand.get("phase") == "post" and self._has_unanswered_self_streak(count=1):
                    dedupe_map = self.store.load_kv("organic_wake_dedupe") or {}
                    if isinstance(dedupe_map, dict) and slot_key in dedupe_map:
                        continue
                if self._claim_organic_dedupe(cand["dedupe_key"], now=turn_now, ttl_hours=24.0):
                    self._claim_organic_dedupe(slot_key, now=turn_now, ttl_hours=6.0)
                    await self.run_living_checkin(
                        now=turn_now,
                        hint=str(cand["hint"]),
                        wakeup_kind="prospective_reminder",
                    )
                    return "prospective_reminder"

        nb = self.store.load_notebook()
        silence_h = self._silence_gap_hours(turn_now)

        # 3. Fresh unseen passive feed items -> 0ms 6D CCRT & shared-memory 触景生情 scan
        if (
            not self._has_unanswered_self_streak(count=2)
            and hasattr(self.memory, "detect_organic_resonance")
            and hasattr(self.world, "get_passive_feed")
        ):
            feed_items = self.world.get_passive_feed()
            if feed_items:
                scanned_raw = self.store.load_kv("scanned_passive_feed")
                scanned = list(scanned_raw) if isinstance(scanned_raw, list) else []
                scanned_set = set(scanned)
                best_spark: dict[str, Any] | None = None
                newly_scanned: list[str] = []
                res_feed_sig = inspect.signature(self.memory.detect_organic_resonance)
                for item in feed_items[:12]:
                    h = hashlib.sha1(item.encode("utf-8")).hexdigest()[:12]
                    if h in scanned_set:
                        continue
                    newly_scanned.append(h)
                    feed_res_kw: dict[str, Any] = {
                        "now": turn_now,
                        "silence_gap_hours": silence_h,
                        "lingering_thoughts": nb.lingering_thoughts,
                        "idioculture": nb.idioculture,
                        "allow_6d_ccrt": False,
                    }
                    if "counterpart_threads" in res_feed_sig.parameters:
                        feed_res_kw["counterpart_threads"] = nb.counterpart_threads
                    if "active_affect_dims" in res_feed_sig.parameters:
                        feed_res_kw["active_affect_dims"] = infer_active_affect_dims(
                            nb.current_mood, nb.dominant_tide
                        )
                    spark = self.memory.detect_organic_resonance(item, **feed_res_kw)
                    if spark and (best_spark is None or int(spark["score"]) > int(best_spark["score"])):
                        best_spark = spark
                if newly_scanned:
                    self.store.save_kv("scanned_passive_feed", (scanned + newly_scanned)[-80:], at=turn_now)
                if best_spark:
                    is_cold_feed = self._is_cold_start_private(nb)
                    private_feed_route = is_cold_feed or (
                        best_spark.get("source") in {"counterpart_thread", "private_memory"}
                    )
                    if private_feed_route and hasattr(self.mind, "solitary_reflect"):
                        if self._claim_organic_dedupe(str(best_spark["dedupe_key"]), now=turn_now, ttl_hours=18.0):
                            await self.run_solitary_reflection(
                                now=turn_now,
                                force=True,
                                reason_hint=str(best_spark["spark"]),
                            )
                            return "solitary_reflection"
                    elif (not is_cold_feed) and best_spark.get("source") != "private_memory":
                        dec_feed = self.governor.evaluate_wakeup(
                            wakeup_kind="spontaneous_resonance",
                            now=turn_now,
                            has_dominant_tide=bool((nb.dominant_tide or "").strip()),
                        )
                        if dec_feed.allowed and self._claim_organic_dedupe(
                            str(best_spark["dedupe_key"]), now=turn_now, ttl_hours=18.0
                        ):
                            await self.run_living_checkin(
                                now=turn_now,
                                hint=str(best_spark["spark"]),
                                wakeup_kind="spontaneous_resonance",
                                governor_tier=dec_feed.tier,
                            )
                            return "spontaneous_resonance"

        # 4. Late-night drowsiness transition (ONLY during genuine late-night hours 22:00-03:59, never at 10 AM!)
        live_awake_now = float(self._live_physiology(turn_now)["awake_hours"])
        is_night_window = turn_now.hour >= 22 or turn_now.hour < 4
        is_late_drowsy = is_night_window and (
            live_awake_now >= 15.5
            or ((turn_now.hour >= 23 or turn_now.hour < 4) and live_awake_now >= 13.0)
        )
        if is_late_drowsy:
            is_cold_start_late = self._is_cold_start_private(nb)
            # Skip circadian_winddown if cold-start private, or she already spoke within 45m,
            # or already exchanged goodnight this evening without any new conversation since.
            recent_tail = self.store.recent_messages(limit=4)
            recent_self_late = [m for m in recent_tail if m.speaker == "self"]
            recently_spoke_late = any(
                abs((turn_now - m.at.astimezone(SHANGHAI_TZ)).total_seconds()) < 2700.0
                for m in recent_self_late
            )
            already_goodnight_tonight = bool(recent_tail) and any(
                abs((turn_now - m.at.astimezone(SHANGHAI_TZ)).total_seconds()) <= 5.0 * 3600.0
                and bool(re.search(r"(?:晚安|先睡了|去睡了|睡觉去|洗漱睡觉)", m.text or ""))
                for m in recent_tail[-3:]
            )
            night_date = (
                (turn_now - timedelta(days=1)).date().isoformat()
                if turn_now.hour < 6
                else turn_now.date().isoformat()
            )
            wind_key = f"circadian_winddown:{night_date}"
            if (
                not is_cold_start_late
                and not recently_spoke_late
                and not already_goodnight_tonight
                and self._claim_organic_dedupe(wind_key, now=turn_now, ttl_hours=18.0)
            ):
                await self.run_living_checkin(
                    now=turn_now,
                    hint="夜深了有点犯困，准备慢慢收尾这一天。",
                    wakeup_kind="circadian_winddown",
                    governor_tier=TIER_DIRECT,
                )
                return "circadian_winddown"

        # 4b. Rare (~10% feel) unintentional hot-chat drop-off fallback (pure Ring 3 channel observation)
        if hasattr(self.qq, "observe_chat_cadence"):
            cad = self.qq.observe_chat_cadence(turn_now)
            gap_s = cad.get("gap_seconds")
            last_mid = int(cad.get("last_msg_id") or 0)
            has_pending_ag = any(
                w.kind in {"afterglow_w1", "afterglow_w2", "aftermath"}
                for w in self.store.pending_wakes()
            )
            if (
                cad.get("was_hot_before_silence")
                and cad.get("last_speaker") == "self"
                and isinstance(gap_s, (int, float))
                and 720.0 <= float(gap_s) <= 1500.0  # 12m - 25m sudden hot-chat silence
                and last_mid > 0
                and not has_pending_ag
            ):
                dec_lull = self.governor.evaluate_wakeup(
                    wakeup_kind="hot_lull",
                    now=turn_now,
                    anchor_msg_id=last_mid,
                )
                if dec_lull.allowed and self._claim_organic_dedupe(
                    f"hot_lull:{last_mid}", now=turn_now, ttl_hours=12.0
                ):
                    mins_txt = f"{max(1, int(round(float(gap_s) / 60.0)))} 分钟"
                    await self.run_living_checkin(
                        now=turn_now,
                        hint=mins_txt,
                        wakeup_kind="hot_lull",
                        governor_tier=dec_lull.tier,
                        anchor_msg_id=last_mid,
                    )
                    return "hot_lull"

        # 5. Prolonged unresolved silence (>=18h) -> 6D CCRT resonance or quiet inner rumination
        if silence_h >= 18.0 and (nb.lingering_thoughts or nb.dominant_tide) and not self._is_cold_start_private(nb):
            if nb.lingering_thoughts and hasattr(self.memory, "detect_organic_resonance"):
                res_sil_sig = inspect.signature(self.memory.detect_organic_resonance)
                sil_kw: dict[str, Any] = {
                    "now": turn_now,
                    "silence_gap_hours": silence_h,
                    "lingering_thoughts": nb.lingering_thoughts,
                    "idioculture": nb.idioculture,
                }
                if "active_affect_dims" in res_sil_sig.parameters:
                    sil_kw["active_affect_dims"] = infer_active_affect_dims(
                        nb.current_mood, nb.dominant_tide
                    )
                spark = self.memory.detect_organic_resonance("", **sil_kw)
                if spark and self._claim_organic_dedupe(str(spark["dedupe_key"]), now=turn_now, ttl_hours=12.0):
                    await self.run_living_checkin(
                        now=turn_now,
                        hint=str(spark["spark"]),
                        wakeup_kind="spontaneous_resonance",
                    )
                    return "spontaneous_resonance"
            if not self._has_unanswered_self_streak(count=2):
                rum_key = f"quiet_rumination:{turn_now.date().isoformat()}"
                if self._claim_organic_dedupe(rum_key, now=turn_now, ttl_hours=20.0):
                    hint = (
                        nb.dominant_tide
                        or (nb.lingering_thoughts[-1] if nb.lingering_thoughts else "")
                    )
                    await self.run_living_checkin(
                        now=turn_now,
                        hint=hint,
                        wakeup_kind="quiet_rumination",
                    )
                    return "quiet_rumination"

        # 6. State-driven pure private solitary reflection (100% FOR HERSELF — ZERO QQ messages!)
        if hasattr(self.mind, "solitary_reflect"):
            ref = await self.run_solitary_reflection(now=turn_now)
            if ref is not None:
                return "solitary_reflection"

        return None

    # Minimum physical anti-loop debounce between two private reflections (NO fixed daily count cap!).
    SOLITARY_ANTI_LOOP_DEBOUNCE_MINUTES: float = 40.0

    def _load_pending_solitary_echoes(self) -> list[dict[str, Any]]:
        """Load per-source pending solitary echoes (seamlessly normalizes legacy single-dict format)."""
        raw = self.store.load_kv("solitary_pending_echo")
        items: list[dict[str, Any]] = []
        if isinstance(raw, list):
            items = [dict(x) for x in raw if isinstance(x, dict) and x.get("due_at")]
        elif isinstance(raw, dict) and raw.get("due_at"):
            items = [dict(raw)]
        items.sort(key=lambda it: str(it.get("due_at") or ""))
        return items

    def evaluate_organic_solitary_trigger(self, *, now: datetime) -> tuple[str, str, str] | None:
        """Organically decide whether a private solitary reflection is naturally due right now.

        Zero hardcoded daily caps and zero rigid timer ladders! Driven purely by:
        1. `self_echo`: she herself left a `[还没放下]` mental return point (up to 3 days) when last reflecting;
        2. `chat_aftermath`: a recent emotionally/relationally weighted chat ended and went quiet;
        3. `event_salience`: an undigested `causal` real-world life event occurred >=20m ago;
        4. `quiet_evening`: optional gentle end-of-day wind-down drift (21:30-23:30) ONLY if she
           lived through real events today and hasn't paused to think privately yet today.

        Returns `(source, reason_hint, dedupe_token)` or `None`.
        """
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        meta_raw = self.store.load_kv("solitary_reflection_meta")
        meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}

        # Physical anti-loop debounce only (prevents runaway loops without capping turbulent days!)
        last_at = to_shanghai(meta.get("last_at"))
        if last_at is not None:
            gap_min = (turn_now - last_at).total_seconds() / 60.0
            if 0.0 <= gap_min < self.SOLITARY_ANTI_LOOP_DEBOUNCE_MINUTES:
                return None

        # Never interrupt active live chatting (wait at least 18m after latest message)
        recent_chat = self.store.recent_messages(limit=1)
        chat_quiet_min = 9999.0
        if recent_chat:
            chat_quiet_min = (turn_now - recent_chat[-1].at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0
            if 0.0 <= chat_quiet_min < 18.0:
                return None

        # Pathway 1 & 2: Pending self-scheduled `[还没放下]` echo (1-3d Rimé delayed digestion)
        # OR post-chat emotional aftermath (isolated per-source so chat_aftermath NEVER clobbers self_echo!)
        for item in self._load_pending_solitary_echoes():
            due_dt = to_shanghai(item.get("due_at"))
            if due_dt is not None and turn_now >= due_dt:
                src = str(item.get("source") or "self_echo")
                note = str(item.get("note") or "").strip()
                token = str(item.get("token") or f"{src}:{due_dt.isoformat()}")
                return src, note, token

        # Pathway 3: Undigested real-world `causal` event (>=20m old, <=36h old)
        digested_ids = set(str(x) for x in (meta.get("digested_event_ids") or []) if x)
        recent_evs = self.store.recent_world_events(limit=8)
        causal_evs = (
            self.store.recent_world_events_by_weight(causal_weight="causal", limit=8)
            if hasattr(self.store, "recent_world_events_by_weight")
            else recent_evs
        )
        for ev in reversed(causal_evs):
            if ev.causal_weight != "causal" or ev.event_id in digested_ids:
                continue
            age_min = (turn_now - ev.occurred_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0
            if 20.0 <= age_min <= 36.0 * 60.0:
                return "event_salience", ev.summary[:140], f"event:{ev.event_id}"

        # Pathway 4: Gentle quiet-evening natural drift (21:30-23:30) ONLY if she had real events
        # today, chat has been quiet >=45m, and she hasn't reflected privately yet today.
        if (
            ((turn_now.hour == 21 and turn_now.minute >= 30) or turn_now.hour in {22, 23})
            and chat_quiet_min >= 45.0
            and recent_evs
        ):
            today_str = turn_now.date().isoformat()
            has_today_event = any(
                ev.occurred_at.astimezone(SHANGHAI_TZ).date().isoformat() == today_str
                for ev in recent_evs
            )
            already_today = (
                last_at is not None
                and last_at.astimezone(SHANGHAI_TZ).date().isoformat() == today_str
            )
            if has_today_event and not already_today:
                nb = self.store.load_notebook()
                hint = (
                    (nb.dominant_tide or "").strip()
                    or (nb.lingering_thoughts[-1] if nb.lingering_thoughts else "")
                    or (nb.undercurrents[-1] if nb.undercurrents else "夜深安静下来，随手回味一下今天")
                )
                return "quiet_evening", hint, f"evening:{today_str}"

        return None

    def schedule_solitary_echo(
        self,
        *,
        source: str,
        due_at: datetime,
        note: str,
        token: str = "",
        now: datetime | None = None,
    ) -> None:
        """Persist a per-source bounded queue (max 3) of organic solitary echoes so `chat_aftermath`
        NEVER clobbers a multi-day Rimé `[还没放下]` `self_echo`.
        """
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        src = (source or "self_echo").strip()
        existing: list[dict[str, Any]] = []
        for it in self._load_pending_solitary_echoes():
            if str(it.get("source") or "") == src:
                continue
            # Keep ALL future echoes from other sources, AND keep multi-day Rimé delayed echoes
            # (>=12h scheduled span) that came due while asleep/chatting (<36h overdue); retire only
            # short same-day echoes already missed before this new scheduling moment.
            it_due = to_shanghai(it.get("due_at"))
            it_sched = to_shanghai(it.get("scheduled_at"))
            if it_due is not None and it_due <= turn_now:
                is_multiday_echo = (
                    it_sched is not None and (it_due - it_sched).total_seconds() >= 12.0 * 3600.0
                )
                overdue_hours = (turn_now - it_due).total_seconds() / 3600.0
                if not (is_multiday_echo and overdue_hours < 36.0):
                    continue
            existing.append(it)
        existing.append(
            {
                "source": src,
                "due_at": due_at.astimezone(SHANGHAI_TZ).isoformat(),
                "note": (note or "").strip()[:140],
                "token": token or f"{src}:{due_at.astimezone(SHANGHAI_TZ).isoformat()}",
                "scheduled_at": turn_now.isoformat(),
            }
        )
        existing.sort(key=lambda it: str(it.get("due_at") or ""))
        self.store.save_kv("solitary_pending_echo", existing[:3], at=turn_now)

    async def run_solitary_reflection(
        self,
        *,
        now: datetime | None = None,
        force: bool = False,
        reason_hint: str = "",
        event_id: str = "",
    ) -> dict[str, Any] | None:
        """Run one organic purely private solitary reflection (guaranteed 0 QQ messages)."""
        if not hasattr(self.mind, "solitary_reflect"):
            return None
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        embodied = self.world.load_embodied()
        if embodied.asleep and not force:
            return None

        source = "forced"
        auto_hint = ""
        dedupe_token = ""
        if not force:
            trig = self.evaluate_organic_solitary_trigger(now=turn_now)
            if trig is None:
                return None
            source, auto_hint, dedupe_token = trig

        resolved_event_id = str(event_id or "").strip()
        if not resolved_event_id and dedupe_token.startswith("event:"):
            resolved_event_id = dedupe_token.split(":", 1)[1].strip()

        world_block = self.world.render_present_world(turn_now)
        hint = (reason_hint or "").strip() or auto_hint
        sol_params = inspect.signature(self.mind.solitary_reflect).parameters
        sol_kw: dict[str, Any] = {}
        if resolved_event_id and "event_id" in sol_params:
            sol_kw["event_id"] = resolved_event_id
        async with self._turn_lock:
            result = await self.mind.solitary_reflect(
                now=turn_now,
                world_block=world_block,
                reason_hint=hint,
                **sol_kw,
            )
            if result.get("life_intention") and hasattr(self.world, "apply_self_intention"):
                self.world.apply_self_intention(str(result["life_intention"]), now=turn_now)

        # Clear ONLY the consumed pending echo (NEVER wipe an unrelated multi-day `self_echo`!)
        if source in {"self_echo", "chat_aftermath"}:
            pending_list = self._load_pending_solitary_echoes()
            remaining = [
                it
                for it in pending_list
                if not (
                    (dedupe_token and str(it.get("token") or "") == dedupe_token)
                    or (not dedupe_token and str(it.get("source") or "") == source)
                )
            ]
            if len(remaining) != len(pending_list):
                self.store.save_kv("solitary_pending_echo", remaining, at=turn_now)

        meta_raw = self.store.load_kv("solitary_reflection_meta")
        meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
        digested_ids = [str(x) for x in (meta.get("digested_event_ids") or []) if x]
        if resolved_event_id and resolved_event_id not in digested_ids:
            digested_ids.append(resolved_event_id)
        # Also mark recent causal events seen in this reflection as digested so they don't re-fire
        recent_causal_sol = (
            self.store.recent_world_events_by_weight(causal_weight="causal", limit=4)
            if hasattr(self.store, "recent_world_events_by_weight")
            else self.store.recent_world_events(limit=4)
        )
        for ev in recent_causal_sol:
            if (
                ev.causal_weight == "causal"
                and (turn_now - ev.occurred_at.astimezone(SHANGHAI_TZ)).total_seconds() >= 0
                and ev.event_id not in digested_ids
            ):
                digested_ids.append(ev.event_id)

        self.store.save_kv(
            "solitary_reflection_meta",
            {
                "last_at": turn_now.isoformat(),
                "last_source": source,
                "digested_event_ids": digested_ids[-40:],
            },
            at=turn_now,
        )

        # Equal-treatment Zillmann autonomic perturbation from solitary reflection
        sol_aff = result.get("affect_delta")
        if isinstance(sol_aff, dict) and hasattr(self.world, "perturb_core_affect"):
            try:
                self.world.perturb_core_affect(
                    valence_delta=float(sol_aff.get("valence") or 0.0),
                    arousal_delta=float(sol_aff.get("arousal") or 0.0),
                    now=turn_now,
                )
            except Exception as exc:
                logger.warning("Solitary affect perturbation skipped: %s", exc)

        # Pathway 1: If HER OWN MIND felt `[还没放下]`, schedule her self-chosen revisit point!
        rv_mins = result.get("revisit_minutes")
        if isinstance(rv_mins, int) and rv_mins >= 45:
            self.schedule_solitary_echo(
                source="self_echo",
                due_at=turn_now + timedelta(minutes=rv_mins),
                note=str(result.get("revisit_note") or hint or "心里还有点放不下"),
                now=turn_now,
            )

        # Goldilocks inner-first spillover: ONLY when her own private digestion naturally sparks
        # `[想找他]` (and cold-start privacy is cleared + awake), bridge into Tier 2 `solitary_spillover`!
        reach_impulse = str(result.get("reach_out_impulse") or "").strip()
        result["spillover_triggered"] = False
        result["spillover_reason"] = ""
        if reach_impulse and not self.world.load_embodied().asleep:
            nb_post = self.store.load_notebook()
            if not self._is_cold_start_private(nb_post):
                dec_sp = self.governor.evaluate_wakeup(
                    wakeup_kind="solitary_spillover",
                    now=turn_now,
                    has_dominant_tide=bool((nb_post.dominant_tide or "").strip()),
                )
                result["spillover_reason"] = dec_sp.reason
                if dec_sp.allowed:
                    try:
                        sp_act = await self.run_living_checkin(
                            now=turn_now,
                            hint=reach_impulse,
                            wakeup_kind="solitary_spillover",
                            governor_tier=dec_sp.tier,
                        )
                        result["spillover_triggered"] = True
                        result["spillover_action"] = sp_act
                    except Exception as exc:
                        logger.warning("Solitary spillover wakeup failed: %s", exc)
            else:
                result["spillover_reason"] = "cold_start_private"

        return result

    async def process_due_wakes(self, *, now: datetime | None = None) -> int:
        """Fire due micro_followup and come_back wakes deterministically."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        self._last_wake_check_at = turn_now
        due = self.store.due_wakes(turn_now)
        fired = 0

        for wake in due:
            if wake.kind == "micro_followup":
                if self.store.latest_message_id() != wake.created_after_msg_id:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                if wake.messages:
                    async with self._turn_lock:
                        # Re-check under turn_lock in case a message arrived concurrently.
                        if self.store.latest_message_id() != wake.created_after_msg_id:
                            self.store.mark_wake_status(wake.wake_id, "cancelled")
                            continue
                        await self.qq.deliver_action(
                            MindAction(messages=list(wake.messages)),
                            now=turn_now,
                        )
                        self.store.mark_wake_status(wake.wake_id, "fired")
                        fired += 1
                else:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
            elif wake.kind == "short_continue":
                if self.store.latest_message_id() != wake.created_after_msg_id:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                if self.world.load_embodied().asleep:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.run_living_checkin(
                    now=turn_now,
                    hint=wake.note,
                    wakeup_kind="short_continue",
                    anchor_msg_id=wake.created_after_msg_id,
                )
                fired += 1
            elif wake.kind == "aftermath":
                if self.store.latest_message_id() != wake.created_after_msg_id:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                if self.world.load_embodied().asleep:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.run_living_checkin(
                    now=turn_now,
                    hint=wake.note,
                    wakeup_kind="self_aftermath",
                    anchor_msg_id=wake.created_after_msg_id,
                )
                fired += 1
            elif wake.kind in {"afterglow_w1", "afterglow_w2"}:
                if self.store.latest_message_id() != wake.created_after_msg_id:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                if self.world.load_embodied().asleep:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                dec_ag = self.governor.evaluate_wakeup(
                    wakeup_kind=wake.kind,
                    now=turn_now,
                    anchor_msg_id=wake.created_after_msg_id,
                )
                if not dec_ag.allowed:
                    self.store.mark_wake_status(wake.wake_id, "cancelled")
                    continue
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.run_living_checkin(
                    now=turn_now,
                    hint=wake.note,
                    wakeup_kind=wake.kind,
                    governor_tier=dec_ag.tier,
                    anchor_msg_id=wake.created_after_msg_id,
                )
                fired += 1
            elif wake.kind == "come_back":
                if self.world.load_embodied().asleep:
                    # Wait until she is awake before firing deferred come_back thoughts.
                    continue
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.run_living_checkin(
                    now=turn_now,
                    hint=wake.note,
                    wakeup_kind="come_back",
                    governor_tier=TIER_DIRECT,
                )
                fired += 1
            elif wake.kind == "world_interaction":
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.deliver_real_world_interaction(wake.note, now=turn_now)
                fired += 1
            else:
                self.store.mark_wake_status(wake.wake_id, "cancelled")

        return fired

    # -------------------- Real-World Interactions (Transfer / Takeaway / Parcel / Custom) --------------------
    async def dispatch_real_world_interaction(
        self,
        *,
        kind: str,
        title: str,
        detail: str = "",
        sender_note: str = "",
        target_place: str = "",
        amount_cny: float | str | None = None,
        eta_minutes: int = 0,
        now: datetime | None = None,
        deliver_immediately_in_background: bool = False,
    ) -> dict[str, Any]:
        """Create a real-world interaction; deliver immediately if eta_minutes == 0."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        rec = create_interaction(
            self.store,
            kind=kind,
            title=title,
            detail=detail,
            sender_note=sender_note,
            target_place=target_place,
            amount_cny=amount_cny,
            eta_minutes=eta_minutes,
            now=turn_now,
        )
        if int(rec.get("eta_minutes") or 0) <= 0:
            if deliver_immediately_in_background:
                asyncio.create_task(self.deliver_real_world_interaction(rec["interaction_id"]))
            else:
                delivered = await self.deliver_real_world_interaction(rec["interaction_id"], now=turn_now)
                if delivered is not None:
                    return delivered
        return compute_eta_progress(rec, now=turn_now)

    async def deliver_real_world_interaction(
        self,
        interaction_id: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Settle arrival of a real-world interaction into WorldEngine + MemoryRiver + MindCore."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        item = get_interaction(self.store, interaction_id)
        if item is None:
            return None
        if item.get("status") in {"delivered", "received"}:
            return compute_eta_progress(item, now=turn_now)

        # Cancel any still-pending scheduled wake for this interaction
        self.store.mark_wake_status(f"wix-{interaction_id}", "fired")

        ev = build_interaction_world_event(
            item,
            counterpart_name=self.config.counterpart_name,
            now=turn_now,
        )
        if hasattr(self.world, "add_event"):
            self.world.add_event(ev)
        else:
            self.store.add_world_event(ev)
        if hasattr(self.memory, "add_episodic"):
            try:
                await self.memory.add_episodic(
                    kind="episodic_world",
                    text=ev.summary,
                    occurred_at=ev.occurred_at,
                    known_by={"self", "user"},
                    embed=True,
                )
            except Exception as exc:
                logger.warning("Failed persisting interaction WorldEvent to MemoryRiver: %s", exc)

        updated = update_interaction(
            self.store,
            interaction_id,
            {
                "status": "delivered",
                "delivered_at": turn_now.isoformat(),
                "world_event_id": ev.event_id,
            },
            now=turn_now,
        )

        # Wake MindCore organically (Tier 0 direct counterpart interaction — never suppressed while awake!)
        reaction_summary = ""
        try:
            action = await self.run_living_checkin(
                now=turn_now,
                hint=ev.summary,
                wakeup_kind="world_interaction",
                governor_tier=TIER_DIRECT,
            )
            if action is not None:
                if action.messages:
                    reaction_summary = " / ".join(action.messages)
                elif action.voice_text:
                    reaction_summary = f"[语音] {action.voice_text}"
                elif action.inner_thought:
                    reaction_summary = f"（默记在心）{action.inner_thought}"
        except Exception as exc:
            logger.warning("Interaction delivery wakeup failed: %s", exc)

        if reaction_summary:
            updated = update_interaction(
                self.store,
                interaction_id,
                {"character_reaction": reaction_summary[:320]},
                now=turn_now,
            )
        return compute_eta_progress(updated or item, now=turn_now)

    async def receive_companion_interaction(
        self,
        interaction_id: str,
        *,
        receiver_note: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Record counterpart's unboxing/receipt of a companion-sent parcel and wake her."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        item = get_interaction(self.store, interaction_id)
        if item is None:
            return None
        ev = build_receive_feedback_world_event(
            item,
            counterpart_name=self.config.counterpart_name,
            receiver_note=receiver_note,
            now=turn_now,
        )
        if hasattr(self.world, "add_event"):
            self.world.add_event(ev)
        else:
            self.store.add_world_event(ev)
        updated = update_interaction(
            self.store,
            interaction_id,
            {
                "status": "received",
                "received_at": turn_now.isoformat(),
                "receiver_note": str(receiver_note or "").strip()[:180],
                "world_event_id": ev.event_id,
            },
            now=turn_now,
        )
        try:
            action = await self.run_living_checkin(
                now=turn_now,
                hint=ev.summary,
                wakeup_kind="world_interaction",
                governor_tier=TIER_DIRECT,
            )
            if action is not None and (action.messages or action.inner_thought):
                reaction = " / ".join(action.messages) if action.messages else action.inner_thought
                updated = update_interaction(
                    self.store,
                    interaction_id,
                    {"character_reaction": reaction[:320]},
                    now=turn_now,
                )
        except Exception as exc:
            logger.warning("Companion parcel receive wakeup failed: %s", exc)
        return compute_eta_progress(updated or item, now=turn_now)

    # -------------------- Startup QQ History Backfill (Downtime Recovery) --------------------
    async def backfill_missed_qq_messages(
        self,
        *,
        count: int = 20,
        window_hours: float = 48.0,
        now: datetime | None = None,
        history_fetcher: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """Recover private QQ messages missed during daemon downtime/sleep without replaying pre-save history."""
        turn_now = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        target_uid = (self.config.target_user_id or "").strip()
        if not target_uid and history_fetcher is None:
            report = {"status": "skipped", "reason": "no_target_user_id", "fetched": 0, "replayed": 0}
            self._last_backfill_report = report
            return report

        latest_msg_at = (
            self.store.latest_message_at() if hasattr(self.store, "latest_message_at") else None
        )
        anchor_raw = self.store.load_kv("last_backfill_anchor_at")
        anchor_at = to_shanghai(anchor_raw) if anchor_raw else None

        # Brand-new empty save: record anchor cleanly and NEVER replay old pre-save QQ chats!
        if latest_msg_at is None and anchor_at is None:
            self.store.save_kv("last_backfill_anchor_at", turn_now.isoformat(), at=turn_now)
            report = {"status": "fresh_anchor_set", "fetched": 0, "replayed": 0}
            self._last_backfill_report = report
            return report

        baseline_at = latest_msg_at or anchor_at
        window_cutoff = turn_now - timedelta(hours=max(1.0, float(window_hours)))
        cutoff = max(window_cutoff, baseline_at) if baseline_at is not None else window_cutoff

        try:
            if history_fetcher is not None:
                raw_msgs = await history_fetcher()
            else:
                from companion_daemon.onebot_adapter import get_onebot_friend_msg_history

                raw_msgs = await asyncio.wait_for(
                    get_onebot_friend_msg_history(
                        self.config.onebot_api_url,
                        user_id=target_uid,
                        count=count,
                        access_token=self.config.onebot_access_token,
                    ),
                    timeout=8.0,
                )
        except Exception as exc:
            logger.info("QQ history backfill unavailable (%s); continuing live push only", type(exc).__name__)
            report = {"status": "unavailable", "error": type(exc).__name__, "fetched": 0, "replayed": 0}
            self._last_backfill_report = report
            return report

        from companion_daemon.world_v2.qq_history_backfill import history_message_to_onebot_event

        ordered = sorted(
            [m for m in (raw_msgs or []) if isinstance(m, dict)],
            key=lambda item: float(item.get("time") or 0.0),
        )
        missed: list[ChatMessage] = []
        deduped = 0
        skipped = 0
        for raw in ordered:
            ev = history_message_to_onebot_event(raw, recipient_id=target_uid)
            if ev is None:
                skipped += 1
                continue
            parsed = self.qq.parse_onebot_event(ev)
            if parsed is None or parsed.get("kind") != "message":
                skipped += 1
                continue
            chat_msg: ChatMessage = parsed["message"]
            if chat_msg.at <= cutoff:
                skipped += 1
                continue
            if chat_msg.platform_msg_id and self.store.message_exists_by_platform_id(chat_msg.platform_msg_id):
                deduped += 1
                continue
            self.store.add_message(chat_msg)
            missed.append(chat_msg)

        self.store.save_kv("last_backfill_anchor_at", turn_now.isoformat(), at=turn_now)
        if missed:
            if self.qq.pacing_enabled and self.world.load_embodied().asleep:
                async with self._sensory_lock:
                    cur_in = self._load_sensory_inbox()
                    cur_ids = {int(it["id"]) for it in cur_in}
                    for cm in missed:
                        if cm.id is not None and cm.id not in cur_ids:
                            cur_in.append(
                                {
                                    "id": cm.id,
                                    "platform_msg_id": cm.platform_msg_id,
                                    "at": cm.at.astimezone(SHANGHAI_TZ).isoformat(),
                                    "modality": cm.modality,
                                }
                            )
                            cur_ids.add(cm.id)
                    self._save_sensory_inbox(cur_in, at=turn_now)
                logger.info("QQ history backfill deferred %d missed message(s) while asleep", len(missed))
            else:
                logger.info("QQ history backfill recovered %d missed message(s); dispatching coalesced burst", len(missed))
                await self.handle_inbound_burst(missed, now=turn_now)

        report = {
            "status": "ok",
            "fetched": len(ordered),
            "replayed": len(missed),
            "deduplicated": deduped,
            "skipped": skipped,
            "at": turn_now.isoformat(),
        }
        self._last_backfill_report = report
        return report

    @staticmethod
    async def _fetch_bilibili_title(bvid: str) -> str:
        try:
            from companion_daemon.onebot_adapter import _fetch_bilibili_card_meta

            title, _desc, _pic = await asyncio.wait_for(_fetch_bilibili_card_meta(bvid), timeout=3.0)
            return str(title or "").strip()
        except Exception:
            return ""

    def _sync_shared_events_from_outbound(
        self,
        action: MindAction,
        *,
        now: datetime | None = None,
    ) -> None:
        """Close ToM/shared_with_user boundary once she actually talks about a life event on QQ."""
        spoken = " ".join(
            part.strip()
            for part in (*(action.messages or ()), action.voice_text or "")
            if part and part.strip()
        )
        if len(spoken) < 4:
            return
        spoken_bi = _cjk_bigrams(spoken)
        if not spoken_bi:
            return

        for ev in self.store.recent_world_events(limit=8):
            if ev.shared_with_user:
                continue
            ev_bi = _cjk_bigrams(ev.summary)
            ov = len(spoken_bi & ev_bi)
            npc_hit = any(name and name in spoken for name in ev.involved_npcs)
            if ov >= 4 or (npc_hit and ov >= 2):
                self.store.mark_world_event_shared(ev.event_id)

        for mem in self.store.all_active_memories(limit=60):
            if mem.kind not in {"episodic_world", "episodic_self"} or "user" in mem.known_by:
                continue
            m_bi = _cjk_bigrams(mem.text)
            if len(spoken_bi & m_bi) >= 4:
                self.store.mark_memory_known_by_user(mem.mem_id)

        # Also clear `·私下未提` tag on LivingNotebook anchors once actually shared on QQ
        nb = getattr(self.mind, "notebook", None)
        if nb is not None and nb.concrete_anchors:
            changed = False
            updated_anchors: list[str] = []
            for entry in nb.concrete_anchors:
                if "·私下未提]" in entry and len(spoken_bi & _cjk_bigrams(entry)) >= 4:
                    updated_anchors.append(entry.replace("·私下未提]", "]"))
                    changed = True
                else:
                    updated_anchors.append(entry)
            if changed:
                nb.concrete_anchors = updated_anchors
                self.store.save_notebook(nb, at=to_shanghai(now) or self._clock.now())

    async def _reconcile_world_from_action(self, action: MindAction, *, now: datetime) -> None:
        # Wire #1: Character's own chosen life action flows directly back to her body & world
        if action.life_intention and action.life_intention.strip() and hasattr(self.world, "apply_self_intention"):
            try:
                res = self.world.apply_self_intention(action.life_intention.strip(), now=now)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("world.apply_self_intention failed: %s", exc)

        nb_upd = action.notebook_update
        if not isinstance(nb_upd, dict) or not nb_upd:
            return

        # User-mentioned leads for Ring 2 world engine
        leads = nb_upd.get("world_lead_from_user")
        if isinstance(leads, str) and leads.strip() and leads.strip().lower() not in {"null", "none"}:
            leads = [leads.strip()]
        elif isinstance(leads, str):
            leads = []
        if isinstance(leads, list):
            for lead in leads:
                text = str(lead or "").strip()
                if text and text.lower() not in {"null", "none"} and hasattr(self.world, "record_user_lead"):
                    try:
                        res = self.world.record_user_lead(text)
                        if inspect.isawaitable(res):
                            await res
                    except Exception as exc:
                        logger.warning("world.record_user_lead failed: %s", exc)

        # Speech reconciliation for external unknowns
        ext_check = nb_upd.get("external_unknown_check")
        if ext_check and hasattr(self.world, "async_reconcile_from_speech"):
            note = ""
            npc_name = ""
            if isinstance(ext_check, str):
                candidate = ext_check.strip()
                if candidate.lower() not in {"null", "none"}:
                    note = candidate
            elif isinstance(ext_check, dict):
                candidate = str(ext_check.get("note") or ext_check.get("summary") or "").strip()
                if candidate.lower() not in {"null", "none"}:
                    note = candidate
                npc_name = str(ext_check.get("npc_name") or ext_check.get("npc") or "").strip()
            if note:
                try:
                    res = self.world.async_reconcile_from_speech(
                        note=note,
                        npc_name=npc_name,
                        at=now,
                    )
                    if inspect.isawaitable(res):
                        await res
                except Exception as exc:
                    logger.warning("world.async_reconcile_from_speech failed: %s", exc)

    # -------------------- Debounced Single-Flight Serial Async Bookkeeper --------------------
    def _enqueue_bookkeep_turn(
        self,
        *,
        at: datetime,
        wakeup_kind: str,
        user_text: str,
        action: MindAction,
        delivered_msg_id: int,
    ) -> None:
        """Buffer plain-tag turn for debounced single-flight JSON bookkeeping (0ms reply latency)."""
        if getattr(self.mind, "output_mode", "json") != "plain_tags":
            return
        if not hasattr(self.mind, "bookkeep_turns"):
            return
        self._pending_bookkeep_turns.append(
            {
                "at": at,
                "wakeup_kind": wakeup_kind,
                "user_text": user_text,
                "inner_thought": action.inner_thought,
                "self_messages": list(action.messages),
                "voice_text": action.voice_text,
                "sticker": action.sticker,
                "react_emoji": action.react_emoji,
                "poke": bool(action.poke),
                "photo_scene": action.photo_scene,
                "had_life_intention": bool(action.life_intention),
                "had_aftermath": action.aftermath_seconds is not None,
                "delivered_msg_id": delivered_msg_id,
            }
        )

        if self._bookkeep_timer_task is not None and not self._bookkeep_timer_task.done():
            self._bookkeep_timer_task.cancel()
        max_pending = max(1, int(getattr(self.config, "bookkeeper_max_pending_turns", 4)))
        debounce_s = max(0.0, float(getattr(self.config, "bookkeeper_debounce_seconds", 15.0)))
        delay = 0.0 if len(self._pending_bookkeep_turns) >= max_pending else debounce_s
        try:
            self._bookkeep_timer_task = asyncio.create_task(self._debounced_bookkeep_runner(delay))
        except RuntimeError:
            # No running loop (pure sync caller); leave buffered until explicit flush_bookkeeper_now()
            self._bookkeep_timer_task = None

    async def _debounced_bookkeep_runner(self, delay: float) -> None:
        try:
            if delay > 0.0:
                await asyncio.sleep(delay)
            await self.flush_bookkeeper_now()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background async bookkeeper failed")

    async def flush_bookkeeper_now(self) -> bool:
        """Drain buffered plain-tag turns into strict-JSON LivingNotebook under a single-flight lock."""
        if not hasattr(self.mind, "bookkeep_turns"):
            return False
        async with self._bookkeep_lock:
            if not self._pending_bookkeep_turns:
                return False
            batch = list(self._pending_bookkeep_turns)
            self._pending_bookkeep_turns.clear()
            try:
                batch_now = to_shanghai(batch[-1].get("at")) or self._clock.now()
                cadence_hint = ""
                if hasattr(self.qq, "observe_chat_cadence"):
                    cadence_hint = str(
                        self.qq.observe_chat_cadence(batch_now).get("summary") or ""
                    )
                bk_sig = inspect.signature(self.mind.bookkeep_turns)
                if "channel_cadence_hint" in bk_sig.parameters:
                    res = await self.mind.bookkeep_turns(batch, channel_cadence_hint=cadence_hint)
                else:
                    res = await self.mind.bookkeep_turns(batch)
            except Exception:
                logger.exception("mind.bookkeep_turns failed for %d turn(s)", len(batch))
                return False
            if not isinstance(res, dict) or not res:
                return False

            last_t = batch[-1]
            now_cst = to_shanghai(res.get("now_cst") or last_t.get("at")) or self._clock.now()
            synth_action: MindAction | None = res.get("action")
            if isinstance(synth_action, MindAction):
                # Avoid duplicating life_intention if foreground already applied one for the latest turn
                if last_t.get("had_life_intention"):
                    synth_action = MindAction(
                        notebook_update=synth_action.notebook_update,
                        aftermath_seconds=synth_action.aftermath_seconds,
                    )
                await self._reconcile_world_from_action(synth_action, now=now_cst)

            raw_emb_prop = res.get("embodied_proposal")
            if raw_emb_prop is not None and hasattr(self.world, "apply_state_proposal"):
                try:
                    prop_res = self.world.apply_state_proposal(raw_emb_prop, now=now_cst)
                    if inspect.isawaitable(prop_res):
                        await prop_res
                except Exception as exc:
                    logger.warning("world.apply_state_proposal failed: %s", exc)

            # Equal-treatment Zillmann autonomic core-affect perturbation from bookkeeper
            raw_aff_bk = res.get("affect_delta")
            if isinstance(raw_aff_bk, dict) and hasattr(self.world, "perturb_core_affect"):
                try:
                    self.world.perturb_core_affect(
                        valence_delta=float(raw_aff_bk.get("valence") or 0.0),
                        arousal_delta=float(raw_aff_bk.get("arousal") or 0.0),
                        now=now_cst,
                    )
                except Exception as exc:
                    logger.warning("Autonomic affect perturbation skipped: %s", exc)

            # Wave 0 (25-110s post-send high-tension/regret glance) gated cleanly by OutreachGovernor.
            aft_s = res.get("aftermath_seconds")
            last_msgs = last_t.get("self_messages") or []
            last_voice = last_t.get("voice_text") or ""
            last_wk = str(last_t.get("wakeup_kind") or "")
            delivered_id = int(last_t.get("delivered_msg_id") or 0)
            now_real = self._clock.now()
            nb_latest = self.store.load_notebook()
            has_tide = bool((nb_latest.dominant_tide or "").strip())
            if (
                aft_s is not None
                and last_wk not in {"short_continue", "self_aftermath", "afterglow_w1", "afterglow_w2", "hot_lull"}
                and not last_t.get("had_aftermath")
                and (last_msgs or last_voice)
                and delivered_id > 0
                and self.store.latest_message_id() == delivered_id
            ):
                dec_w0 = self.governor.evaluate_wakeup(
                    wakeup_kind="self_aftermath",
                    now=now_real,
                    has_dominant_tide=has_tide,
                )
                if dec_w0.allowed:
                    clamped = max(25, min(110, int(aft_s)))
                    due_at = (to_shanghai(last_t.get("at")) or now_cst) + timedelta(seconds=clamped)
                    if due_at > now_real:
                        last_note = str(last_msgs[-1] if last_msgs else last_voice).strip()[:80]
                        self.store.schedule_wake(
                            ScheduledWake(
                                wake_id=f"aft-{uuid4().hex[:10]}",
                                kind="aftermath",
                                due_at=due_at,
                                note=last_note,
                                messages=[],
                                created_after_msg_id=delivered_id,
                                status="pending",
                            )
                        )
                        self.governor.mark_aftermath_w0_scheduled(now_real)

            # Unified 2-stage mid-range Attention Afterglow (Wave 1: 5-30m -> Wave 2: 45-150m)
            raw_ag = res.get("afterglow")
            if (
                isinstance(raw_ag, dict)
                and last_wk != "afterglow_w2"
                and delivered_id > 0
                and self.store.latest_message_id() == delivered_id
            ):
                ag_mins = int(raw_ag.get("wait_minutes") or 0)
                ag_thought = str(raw_ag.get("thought") or "").strip()[:80]
                raw_stage = int(raw_ag.get("stage") or (2 if ag_mins >= 45 else 1))
                # Wave 1 -> Wave 2 decay discipline: after Wave 1 / hot_lull, ONLY allow Wave 2
                # if she stayed silent on Wave 1 (never nag twice on QQ!).
                if last_wk in {"afterglow_w1", "hot_lull"}:
                    if last_msgs or last_voice:
                        ag_kind = ""
                    else:
                        ag_kind = "afterglow_w2"
                        ag_mins = max(55, min(150, ag_mins or 75))
                else:
                    ag_kind = "afterglow_w2" if raw_stage == 2 else "afterglow_w1"
                    ag_mins = (
                        max(45, min(150, ag_mins))
                        if ag_kind == "afterglow_w2"
                        else max(5, min(30, ag_mins))
                    )
                if ag_kind and ag_thought and ag_mins > 0:
                    dec_ag = self.governor.evaluate_wakeup(
                        wakeup_kind=ag_kind,
                        now=now_real,
                        has_dominant_tide=has_tide,
                        anchor_msg_id=delivered_id,
                    )
                    if dec_ag.allowed:
                        base_at = to_shanghai(last_t.get("at")) or now_cst
                        due_ag = max(base_at + timedelta(minutes=ag_mins), now_real + timedelta(minutes=2))
                        # Replace any older pending afterglow wake (single-slot invariant)
                        for old_w in self.store.pending_wakes():
                            if old_w.kind in {"afterglow_w1", "afterglow_w2"}:
                                self.store.mark_wake_status(old_w.wake_id, "cancelled")
                        self.store.schedule_wake(
                            ScheduledWake(
                                wake_id=f"ag-{uuid4().hex[:10]}",
                                kind=ag_kind,
                                due_at=due_ag,
                                note=ag_thought,
                                messages=[],
                                created_after_msg_id=delivered_id,
                                status="pending",
                            )
                        )

            # Pathway 2 (Organic Post-Chat Private Reflection): when a real inbound chat stirred
            # emotional/relational weight (relational_feel, dominant_tide, lingering thought, or
            # undercurrent), schedule a purely private reflection ~25m after the phone goes quiet.
            nb_upd_bk = res.get("notebook_update") if isinstance(res.get("notebook_update"), dict) else {}
            had_inbound_in_batch = any(
                "inbound" in str(t.get("wakeup_kind") or "").lower() for t in batch
            )
            weight_note = str(
                nb_upd_bk.get("dominant_tide")
                or nb_upd_bk.get("relational_feel")
                or nb_upd_bk.get("add_lingering_thought")
                or nb_upd_bk.get("update_undercurrent")
                or nb_upd_bk.get("update_counterpart_thread")
                or ""
            ).strip()
            if had_inbound_in_batch and weight_note:
                base_chat_at = to_shanghai(last_t.get("at")) or now_cst
                self.schedule_solitary_echo(
                    source="chat_aftermath",
                    due_at=base_chat_at + timedelta(minutes=25),
                    note=f"刚才那段聊天放下手机后的余味：{weight_note[:90]}",
                    token=f"chat_aftermath:{delivered_id or base_chat_at.isoformat()}",
                    now=now_cst,
                )

            self._last_bookkeep_at = self._clock.now()
            return True

    # -------------------- Background Scheduler Lifecycle --------------------
    async def start(self) -> None:
        """Start the background asyncio scheduler loop & best-effort QQ downtime backfill (idempotent)."""
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        self._stop_event.clear()
        self._started_at = self._clock.now()
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        if (self.config.target_user_id or "").strip():
            self._backfill_task = asyncio.create_task(self._run_startup_backfill())

    async def _run_startup_backfill(self) -> None:
        try:
            await asyncio.sleep(2.0)
            if not self._stop_event.is_set():
                await self.backfill_missed_qq_messages()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Startup QQ history backfill failed (non-blocking)")

    async def stop(self) -> None:
        """Stop background scheduler, cancel pending timers, and flush pending bookkeeper turns cleanly."""
        self._stop_event.set()
        if self._coalesce_task is not None and not self._coalesce_task.done():
            self._coalesce_task.cancel()
            try:
                await self._coalesce_task
            except asyncio.CancelledError:
                pass
        self._coalesce_task = None

        if self._bookkeep_timer_task is not None and not self._bookkeep_timer_task.done():
            self._bookkeep_timer_task.cancel()
            try:
                await self._bookkeep_timer_task
            except asyncio.CancelledError:
                pass
        self._bookkeep_timer_task = None
        if self._pending_bookkeep_turns:
            try:
                await asyncio.wait_for(self.flush_bookkeeper_now(), timeout=8.0)
            except Exception as exc:
                logger.warning("Shutdown bookkeeper flush failed: %s", exc)

        if self._scheduler_task is not None and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass
        self._scheduler_task = None
        if self._backfill_task is not None and not self._backfill_task.done():
            self._backfill_task.cancel()
            try:
                await self._backfill_task
            except asyncio.CancelledError:
                pass
        self._backfill_task = None

    async def aclose(self) -> None:
        await self.stop()
        if hasattr(self.llm, "aclose"):
            try:
                res = self.llm.aclose()
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("llm.aclose failed: %s", exc)
        if self._owns_background_llm and self.background_llm is not self.llm and hasattr(self.background_llm, "aclose"):
            try:
                res = self.background_llm.aclose()
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("background_llm.aclose failed: %s", exc)
        if self._owns_store:
            self.store.close()

    async def _scheduler_loop(self) -> None:
        # Warm up initial weather & embodied world state on the first 5s beat, but do NOT burst-scan stale
        # passive feeds immediately on daemon restart.
        last_world_tick = 0.0
        last_organic_scan = time.monotonic()
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                break
            except TimeoutError:
                pass

            now = self._clock.now()
            mono = time.monotonic()

            try:
                await self.poll_sensory_inbox(now=now)
            except Exception:
                logger.exception("Scheduler poll_sensory_inbox error")

            try:
                await self.process_due_wakes(now=now)
            except Exception:
                logger.exception("Scheduler process_due_wakes error")

            if mono - last_world_tick >= float(self.config.world_tick_interval_seconds):
                last_world_tick = mono
                try:
                    await self.run_world_tick(now=now)
                except Exception:
                    logger.exception("Scheduler run_world_tick error")

            # Endogenous 0ms trigger scan replaces blind hourly living_checkin polling!
            if mono - last_organic_scan >= float(self.config.organic_trigger_interval_seconds):
                last_organic_scan = mono
                try:
                    await self.run_organic_triggers(now=now)
                except Exception:
                    logger.exception("Scheduler run_organic_triggers error")

    # -------------------- Observability Snapshots --------------------
    def health_snapshot(self) -> dict[str, Any]:
        """Return structured health status for GET /health."""
        embodied = self.world.load_embodied()
        nb = self.store.load_notebook()
        default_model = (
            self.config.tokenhub_model
            if self.config.primary_provider == "tokenhub"
            else (
                self.config.openrouter_model
                if self.config.primary_provider == "openrouter"
                else (
                    self.config.deepseek_model
                    if self.config.primary_provider == "deepseek"
                    else self.config.gemini_model
                )
            )
        )
        return {
            "status": "ok",
            "engine": "mind_v3",
            "provider": str(getattr(self.llm, "provider", self.config.primary_provider)),
            "model": str(getattr(self.llm, "model", default_model)),
            "output_mode": str(getattr(self.mind, "output_mode", self.config.mind_output_mode)),
            "bookkeeper_provider": str(getattr(self.background_llm, "provider", self.config.primary_provider)),
            "bookkeeper_model": str(getattr(self.background_llm, "model", default_model)),
            "pending_bookkeep_turns": len(self._pending_bookkeep_turns),
            "bge_prehistory_matched": int(getattr(self.memory, "bge_matched_count", 0) or 0),
            "scheduler": {
                "running": bool(self._scheduler_task is not None and not self._scheduler_task.done()),
                "started_at": self._started_at.isoformat() if self._started_at else None,
                "last_wake_check_at": self._last_wake_check_at.isoformat() if self._last_wake_check_at else None,
                "last_world_tick_at": self._last_world_tick_at.isoformat() if self._last_world_tick_at else None,
                "last_checkin_at": self._last_checkin_at.isoformat() if self._last_checkin_at else None,
                "last_organic_trigger_at": (
                    self._last_organic_trigger_at.isoformat() if self._last_organic_trigger_at else None
                ),
                "hourly_polling_disabled": True,
                "pending_wakes": len(self.store.pending_wakes()),
            },
            "usage_24h": self.store.usage_summary(hours=24.0, now=self._clock.now()),
            "outreach_governor": self.governor.snapshot(now=self._clock.now()),
            "embodied": embodied.to_dict(),
            "notebook_mood": nb.current_mood,
            "writable": True,
        }

    def state_snapshot(self) -> dict[str, Any]:
        """Return read-only observability state for loopback GET /mind-v3/snapshot."""
        now_cst = self._clock.now()
        nb = self.store.load_notebook()
        embodied = self.world.load_embodied()
        msgs = self.store.recent_messages(30)
        events = self.store.recent_world_events(20)
        npcs = self.store.all_npcs()
        wakes = self.store.pending_wakes()
        return {
            "now": now_cst.isoformat(),
            "notebook": nb.to_dict(),
            "embodied": embodied.to_dict(),
            "recent_messages": [
                {
                    "id": m.id,
                    "speaker": m.speaker,
                    "text": m.text if (not m.recalled or m.seen_before_recall) else "[撤回未读]",
                    "at": m.at.isoformat(),
                    "modality": m.modality,
                    "platform_msg_id": m.platform_msg_id,
                    "recalled": m.recalled,
                    "seen_before_recall": m.seen_before_recall,
                }
                for m in msgs
            ],
            "world_events": [
                {
                    "event_id": ev.event_id,
                    "occurred_at": ev.occurred_at.isoformat(),
                    "causal_weight": ev.causal_weight,
                    "summary": ev.summary,
                    "unknown_boundary": ev.unknown_boundary,
                    "involved_npcs": list(ev.involved_npcs),
                    "shared_with_user": ev.shared_with_user,
                    "irreversible": ev.irreversible,
                }
                for ev in events
            ],
            "npcs": [
                {
                    "npc_id": npc.npc_id,
                    "name": npc.name,
                    "relation": npc.relation,
                    "recent_state": npc.recent_state,
                    "open_notes": list(npc.open_notes),
                    "last_updated_at": npc.last_updated_at.isoformat() if npc.last_updated_at else None,
                }
                for npc in npcs
            ],
            "pending_wakes": [
                {
                    "wake_id": w.wake_id,
                    "kind": w.kind,
                    "due_at": w.due_at.isoformat(),
                    "note": w.note,
                    "messages": list(w.messages),
                    "created_after_msg_id": w.created_after_msg_id,
                    "status": w.status,
                }
                for w in wakes
            ],
            "usage_24h": self.store.usage_summary(hours=24.0, now=now_cst),
        }

    def dashboard_snapshot(self) -> dict[str, Any]:
        """Rich loopback read model powering the Midnight-Aurora Gardenia Mind v3 Dashboard."""
        now_cst = self._clock.now()
        base = self.state_snapshot()
        health = self.health_snapshot()
        turn_studio = self.store.load_kv("recent_turn_studio", [])
        macro_horizon = (
            self.world.load_macro_horizon() if hasattr(self.world, "load_macro_horizon") else {}
        )
        passive_feed = (
            self.world.get_passive_feed() if hasattr(self.world, "get_passive_feed") else []
        )
        chapters = (
            self.memory.recent_chapters(now_cst, limit=10)
            if hasattr(self.memory, "recent_chapters")
            else []
        )
        photos = (
            self.store.recent_media_assets(limit=18, kind="living_photo")
            if hasattr(self.store, "recent_media_assets")
            else []
        )
        # Discover delivered voice files safely
        voice_items: list[dict[str, Any]] = []
        vdir = getattr(self.media, "_voice_dir", None)
        if vdir is not None and vdir.is_dir():
            audio_files = sorted(
                (p for p in vdir.iterdir() if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".ogg"}),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:12]
            for p in audio_files:
                voice_items.append(
                    {
                        "filename": p.name,
                        "url": f"/mind-v3/voice/{p.name}",
                        "size_kb": round(p.stat().st_size / 1024.0, 1),
                        "modified_at": datetime.fromtimestamp(p.stat().st_mtime, tz=SHANGHAI_TZ).isoformat(),
                    }
                )

        raw_interactions = list_interactions(self.store)
        interactions = [compute_eta_progress(it, now=now_cst) for it in raw_interactions]

        from .world_engine import compute_biographical_stage

        bio = compute_biographical_stage(now_cst)
        usage_7d = (
            self.store.usage_breakdown(hours=168.0, recent_limit=24, now=now_cst)
            if hasattr(self.store, "usage_breakdown")
            else {}
        )
        return {
            **base,
            "health": health,
            "counterpart_name": self.config.counterpart_name,
            "bio": bio,
            "turn_studio": list(turn_studio)[-30:] if isinstance(turn_studio, list) else [],
            "macro_horizon": macro_horizon if isinstance(macro_horizon, dict) else {},
            "life_chapters": chapters,
            "passive_feed": list(passive_feed)[:12],
            "photos": [
                {
                    "asset_id": p["asset_id"],
                    "caption": p["caption"],
                    "track": (p.get("metadata") or {}).get("track", "sfw_everyday"),
                    "created_at": p["created_at"],
                    "url": f"/mind-v3/media/{p['asset_id']}",
                }
                for p in photos
            ],
            "voices": voice_items,
            "interactions": interactions,
            "interaction_kinds": INTERACTION_KINDS,
            "interaction_presets": list(INTERACTION_PRESETS),
            "usage_7d": usage_7d,
            "outreach_governor": self.governor.snapshot(now_cst),
            "backfill": self._last_backfill_report,
        }
