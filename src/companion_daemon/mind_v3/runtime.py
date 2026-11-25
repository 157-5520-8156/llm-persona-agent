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
from datetime import datetime
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any

from .channel_qq import _BILIBILI_BV_RE, QQChannelPlugin
from .config import MindV3Config, load_mind_v3_config
from .media_plugin import MediaPlugin
from .memory_river import _cjk_bigrams
from .models import SHANGHAI_TZ, ChatMessage, MindAction, WorldEvent, now_shanghai
from .store import MindV3Store

if TYPE_CHECKING:
    from .external_feeds import ExternalFeedsClient
    from .llm_client import UnifiedLLMClient
    from .memory_river import MemoryRiver
    from .mind_core import MindCore
    from .world_engine import WorldEngine

logger = logging.getLogger(__name__)


class MindV3Runtime:
    """Async runtime coordinating Mind v3 ingress, wakes, world ticks, and living check-ins."""

    def __init__(
        self,
        config: MindV3Config | None = None,
        *,
        store: MindV3Store | None = None,
        memory: "MemoryRiver | Any | None" = None,
        llm: "UnifiedLLMClient | Any | None" = None,
        feeds: "ExternalFeedsClient | Any | None" = None,
        world: "WorldEngine | Any | None" = None,
        media: MediaPlugin | None = None,
        qq: QQChannelPlugin | None = None,
        mind: "MindCore | Any | None" = None,
        reply_target_factory: Callable[..., Any] | None = None,
        pacing_enabled: bool = True,
    ) -> None:
        self.config = config if config is not None else load_mind_v3_config()
        self._owns_store = store is None
        self.store = store if store is not None else MindV3Store(self.config.db_path)

        if llm is None:
            from .llm_client import UnifiedLLMClient

            llm = UnifiedLLMClient(self.config, store=self.store)
        self.llm = llm

        if memory is None:
            from .memory_river import MemoryRiver

            memory = MemoryRiver(self.config, self.store)
        self.memory = memory

        if feeds is None:
            from .external_feeds import ExternalFeedsClient

            feeds = ExternalFeedsClient(self.config)
        self.feeds = feeds

        if world is None:
            from .world_engine import WorldEngine

            world = WorldEngine(self.config, self.store, llm=self.llm, feeds=self.feeds)
        self.world = world

        self.media = media if media is not None else MediaPlugin(self.config, self.store)
        self.qq = (
            qq
            if qq is not None
            else QQChannelPlugin(
                self.config,
                self.store,
                self.media,
                reply_target_factory=reply_target_factory,
                pacing_enabled=pacing_enabled,
            )
        )

        if mind is None:
            from .mind_core import MindCore

            mind = MindCore(self.config, self.store, self.memory, self.llm)
        self.mind = mind

        self._turn_lock = asyncio.Lock()
        self._ingress_buffer: list[ChatMessage] = []
        self._coalesce_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._scheduler_task: asyncio.Task[None] | None = None

        self._started_at: datetime | None = None
        self._last_wake_check_at: datetime | None = None
        self._last_world_tick_at: datetime | None = None
        self._last_checkin_at: datetime | None = None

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

            # User interjected: deterministically cancel any pending 10-45s micro_followup wakes.
            self.store.cancel_pending_micro_followups()
            self.store.add_message(msg)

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

    def _schedule_coalesce_flush(self) -> None:
        if self._coalesce_task is not None and not self._coalesce_task.done():
            self._coalesce_task.cancel()
        delay = max(0.0, float(self.config.ingress_coalesce_seconds))
        self._coalesce_task = asyncio.create_task(self._coalesce_and_dispatch(delay))

    async def _coalesce_and_dispatch(self, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            burst = list(self._ingress_buffer)
            self._ingress_buffer.clear()
            if not burst:
                return
            await self.handle_inbound_burst(burst)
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
        if not burst:
            return None
        return await self.handle_inbound_burst(burst)

    # -------------------- Core Inbound / Check-in / Wake Handlers --------------------
    async def handle_inbound_burst(
        self,
        messages: list[ChatMessage],
        *,
        now: datetime | None = None,
        image_data_urls: list[str] | None = None,
    ) -> MindAction:
        """Process a coalesced burst of inbound user messages into a single MindCore turn."""
        if not messages:
            return MindAction()

        turn_now = (now or now_shanghai()).astimezone(SHANGHAI_TZ)
        async with self._turn_lock:
            # Ensure all burst messages exist in SQLite store and cancel pending micro-followups.
            self.store.cancel_pending_micro_followups()
            for m in messages:
                if m.id is None:
                    self.store.add_message(m)

            # Prepare native multimodal image data URLs (zero vision approval detour!).
            resolved_images: list[str] = [u for u in (image_data_urls or []) if u]
            latest_user_attachment = resolved_images[-1] if resolved_images else ""

            if not resolved_images:
                for m in messages:
                    if m.recalled and not m.seen_before_recall:
                        continue
                    for att in m.attachments or []:
                        if att.get("kind") == "image" and len(resolved_images) < 4:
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

            # Resolve Bilibili video title asynchronously (best-effort, 3s timeout, never blocks!)
            for m in reversed(messages):
                if m.recalled and not m.seen_before_recall:
                    continue
                bvids = _BILIBILI_BV_RE.findall(m.text or "")
                if bvids:
                    bvid = bvids[0]
                    title = await self._fetch_bilibili_title(bvid)
                    desc = f"B站视频《{title}》（{bvid}）" if title else f"B站视频 {bvid}"
                    self.qq.set_shared_copresence(desc, at=turn_now)
                    break

            world_block = self.world.render_present_world(turn_now)
            qq_feed_block = self.qq.render_sensory_feed(turn_now, is_inbound=True)
            query_hint = " ".join(
                m.text
                for m in messages
                if m.text and not (m.recalled and not m.seen_before_recall)
            ).strip()

            action, _tel = await self.mind.think(
                now=turn_now,
                wakeup_kind="inbound_qq",
                world_block=world_block,
                qq_feed_block=qq_feed_block,
                query_hint=query_hint,
                image_data_urls=resolved_images or None,
                web_search_result="",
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
                )

            # Mark these user messages as honestly read before any future recall notices.
            max_seen_id = max((m.id or 0) for m in messages)
            prev_seen_id = int(self.store.load_kv("last_processed_user_msg_id", 0) or 0)
            if max_seen_id > prev_seen_id:
                self.store.save_kv("last_processed_user_msg_id", max_seen_id, at=turn_now)

            reply_to_platform_id = next(
                (m.platform_msg_id for m in reversed(messages) if m.platform_msg_id),
                "",
            )
            embodied = self.world.load_embodied()
            await self.qq.deliver_action(
                action,
                now=turn_now,
                reply_to_platform_id=reply_to_platform_id,
                latest_user_attachment=latest_user_attachment,
                embodied=embodied,
            )
            self._sync_shared_events_from_outbound(action)
            await self._reconcile_world_from_action(action, now=turn_now)
            return action

    async def run_living_checkin(
        self,
        *,
        now: datetime | None = None,
        hint: str = "",
        wakeup_kind: str = "living_checkin",
    ) -> MindAction | None:
        """Periodic / come_back / world_event living wakeup; silently skipped while asleep."""
        turn_now = (now or now_shanghai()).astimezone(SHANGHAI_TZ)
        async with self._turn_lock:
            embodied = self.world.load_embodied()
            if embodied.asleep:
                return None

            world_block = self.world.render_present_world(turn_now)
            qq_feed_block = self.qq.render_sensory_feed(turn_now, is_inbound=False)

            action, _tel = await self.mind.think(
                now=turn_now,
                wakeup_kind=wakeup_kind,
                world_block=world_block,
                qq_feed_block=qq_feed_block,
                query_hint=hint,
                image_data_urls=None,
                web_search_result="",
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
                )

            has_outbound = bool(
                action.messages
                or action.sticker
                or action.voice_text
                or action.photo_scene
                or action.poke
                or action.come_back_minutes
                or action.micro_followup
            )
            if has_outbound:
                await self.qq.deliver_action(
                    action,
                    now=turn_now,
                    embodied=embodied,
                )
                self._sync_shared_events_from_outbound(action)

            await self._reconcile_world_from_action(action, now=turn_now)
            self._last_checkin_at = turn_now
            return action

    async def run_world_tick(self, *, now: datetime | None = None) -> WorldEvent | None:
        """Run one independent WorldEngine tick and close the World -> MemoryRiver -> Mind loop."""
        turn_now = (now or now_shanghai()).astimezone(SHANGHAI_TZ)
        ev = await self.world.tick(now=turn_now)
        self._last_world_tick_at = turn_now
        if ev is None:
            return None

        # Wire #3: Persist causal / NPC-involved life events into long-term MemoryRiver (ToM protected!)
        if ev.causal_weight == "causal" or bool(ev.involved_npcs):
            if hasattr(self.memory, "add_episodic"):
                try:
                    await self.memory.add_episodic(
                        kind="episodic_world",
                        text=ev.summary,
                        occurred_at=ev.occurred_at,
                        known_by={"self"},
                        embed=True,
                    )
                except Exception as exc:
                    logger.warning("Failed persisting WorldEvent into MemoryRiver: %s", exc)

        # Wire #4: Immediately wake MindCore to digest causal external events while awake
        if ev.causal_weight == "causal" and not self.world.load_embodied().asleep:
            try:
                await self.run_living_checkin(
                    now=turn_now,
                    hint=ev.summary,
                    wakeup_kind="world_event",
                )
            except Exception as exc:
                logger.warning("Immediate world_event digest failed: %s", exc)

        return ev

    async def process_due_wakes(self, *, now: datetime | None = None) -> int:
        """Fire due micro_followup and come_back wakes deterministically."""
        turn_now = (now or now_shanghai()).astimezone(SHANGHAI_TZ)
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
            elif wake.kind == "come_back":
                if self.world.load_embodied().asleep:
                    # Wait until she is awake before firing deferred come_back thoughts.
                    continue
                self.store.mark_wake_status(wake.wake_id, "fired")
                await self.run_living_checkin(
                    now=turn_now,
                    hint=wake.note,
                    wakeup_kind="come_back",
                )
                fired += 1
            else:
                self.store.mark_wake_status(wake.wake_id, "cancelled")

        return fired

    @staticmethod
    async def _fetch_bilibili_title(bvid: str) -> str:
        try:
            from companion_daemon.onebot_adapter import _fetch_bilibili_card_meta

            title, _desc, _pic = await asyncio.wait_for(_fetch_bilibili_card_meta(bvid), timeout=3.0)
            return str(title or "").strip()
        except Exception:
            return ""

    def _sync_shared_events_from_outbound(self, action: MindAction) -> None:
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
            if mem.kind != "episodic_world" or "user" in mem.known_by:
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
                self.store.save_notebook(nb, at=now_shanghai())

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

    # -------------------- Background Scheduler Lifecycle --------------------
    async def start(self) -> None:
        """Start the background asyncio scheduler loop (idempotent)."""
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        self._stop_event.clear()
        self._started_at = now_shanghai()
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())

    async def stop(self) -> None:
        """Stop background scheduler and cancel pending coalesce timers cleanly."""
        self._stop_event.set()
        if self._coalesce_task is not None and not self._coalesce_task.done():
            self._coalesce_task.cancel()
            try:
                await self._coalesce_task
            except asyncio.CancelledError:
                pass
        self._coalesce_task = None

        if self._scheduler_task is not None and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass
        self._scheduler_task = None

    async def aclose(self) -> None:
        await self.stop()
        if hasattr(self.llm, "aclose"):
            try:
                res = self.llm.aclose()
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("llm.aclose failed: %s", exc)
        if self._owns_store:
            self.store.close()

    async def _scheduler_loop(self) -> None:
        # Warm up initial weather & embodied world state on the first 5s beat instead of waiting 10m.
        last_world_tick = 0.0
        last_checkin = time.monotonic()
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                break
            except TimeoutError:
                pass

            now = now_shanghai()
            mono = time.monotonic()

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

            if mono - last_checkin >= float(self.config.living_checkin_interval_seconds):
                last_checkin = mono
                try:
                    await self.run_living_checkin(now=now)
                except Exception:
                    logger.exception("Scheduler run_living_checkin error")

    # -------------------- Observability Snapshots --------------------
    def health_snapshot(self) -> dict[str, Any]:
        """Return structured health status for GET /health."""
        embodied = self.world.load_embodied()
        nb = self.store.load_notebook()
        default_model = (
            self.config.deepseek_model
            if self.config.primary_provider == "deepseek"
            else self.config.gemini_model
        )
        return {
            "status": "ok",
            "engine": "mind_v3",
            "provider": str(getattr(self.llm, "provider", self.config.primary_provider)),
            "model": str(getattr(self.llm, "model", default_model)),
            "bge_prehistory_matched": int(getattr(self.memory, "bge_matched_count", 0) or 0),
            "scheduler": {
                "running": bool(self._scheduler_task is not None and not self._scheduler_task.done()),
                "started_at": self._started_at.isoformat() if self._started_at else None,
                "last_wake_check_at": self._last_wake_check_at.isoformat() if self._last_wake_check_at else None,
                "last_world_tick_at": self._last_world_tick_at.isoformat() if self._last_world_tick_at else None,
                "last_checkin_at": self._last_checkin_at.isoformat() if self._last_checkin_at else None,
                "pending_wakes": len(self.store.pending_wakes()),
            },
            "usage_24h": self.store.usage_summary(hours=24.0),
            "embodied": embodied.to_dict(),
            "notebook_mood": nb.current_mood,
            "writable": True,
        }

    def state_snapshot(self) -> dict[str, Any]:
        """Return read-only observability state for loopback GET /mind-v3/snapshot."""
        nb = self.store.load_notebook()
        embodied = self.world.load_embodied()
        msgs = self.store.recent_messages(30)
        events = self.store.recent_world_events(20)
        npcs = self.store.all_npcs()
        wakes = self.store.pending_wakes()
        return {
            "now": now_shanghai().isoformat(),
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
            "usage_24h": self.store.usage_summary(hours=24.0),
        }
