"""Shared runtime, telemetry, budget, and transcript-parsing helpers for Mind v3 eval."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import TYPE_CHECKING, Any, Iterator
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

if TYPE_CHECKING:
    from companion_daemon.mind_v3.config import MindV3Config
    from companion_daemon.mind_v3.models import MindAction, WorldEvent
    from companion_daemon.mind_v3.runtime import MindV3Runtime
    from companion_daemon.mind_v3.store import MindV3Store

DATA_EVAL_DIR = REPO_ROOT / "data" / "eval"
REPLAY_DIR = DATA_EVAL_DIR / "replay"
SEEDS_DIR = DATA_EVAL_DIR / "seeds"
RUNS_DIR = DATA_EVAL_DIR / "runs"
LONGITUDINAL_DIR = DATA_EVAL_DIR / "longitudinal"
BLIND_DIR = DATA_EVAL_DIR / "blind"
EPOCH2_DB_PATH = REPO_ROOT / "data" / "companion.epoch2.sqlite"
DEFAULT_SEED_PATH = SEEDS_DIR / "seed_real_world_v1.json"

_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)

_NOT_A_BUT_B_RE = re.compile(r"不是[^，。！？\n]{1,22}[，,]\s*(?:而是|就是|是)")


def load_dotenv_readonly() -> None:
    """Load `.env` into process environment without ever mutating `.env`."""
    from dotenv import load_dotenv

    env_path = REPO_ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)


def cst(y: int, mo: int, d: int, h: int, mi: int = 0, s: int = 0) -> datetime:
    """Construct an Asia/Shanghai CST datetime."""
    return datetime(y, mo, d, h, mi, s, tzinfo=SHANGHAI_TZ)


class BudgetExceededError(RuntimeError):
    """Raised when cumulative CNY spend reaches or exceeds `--max-cny`."""


class BudgetTracker:
    """Thread/async-safe cumulative CNY spend tracker across scenarios and samples."""

    def __init__(self, max_cny: float) -> None:
        self.max_cny = max(0.0, float(max_cny))
        self.completed_cny = 0.0
        self.active_db_cny: dict[str, float] = {}
        self.stopped_due_to_budget = False
        self._lock = asyncio.Lock()

    def current_total(self) -> float:
        return self.completed_cny + sum(self.active_db_cny.values())

    async def update_active(self, key: str, store: MindV3Store) -> float:
        cny = query_store_cost_cny(store)
        async with self._lock:
            self.active_db_cny[key] = cny
            total = self.current_total()
            if self.max_cny > 0 and total >= self.max_cny:
                self.stopped_due_to_budget = True
            return total

    async def finalize_key(self, key: str, store: MindV3Store) -> float:
        cny = query_store_cost_cny(store)
        async with self._lock:
            self.active_db_cny.pop(key, None)
            self.completed_cny += cny
            total = self.current_total()
            if self.max_cny > 0 and total >= self.max_cny:
                self.stopped_due_to_budget = True
            return total

    def check(self) -> None:
        if self.max_cny > 0 and self.current_total() >= self.max_cny:
            self.stopped_due_to_budget = True
            raise BudgetExceededError(
                f"Cumulative cost ¥{self.current_total():.4f} reached budget cap ¥{self.max_cny:.4f}"
            )


def query_store_cost_cny(store: MindV3Store) -> float:
    """Read total recorded CNY cost from a MindV3Store's model_usage table."""
    with store._lock:
        row = store._conn.execute("SELECT COALESCE(SUM(cost_cny), 0.0) FROM model_usage").fetchone()
    return float(row[0] or 0.0) if row else 0.0


def fetch_store_usage_rows(store: MindV3Store) -> list[dict[str, Any]]:
    """Fetch raw model_usage rows in chronological order."""
    with store._lock:
        rows = store._conn.execute(
            "SELECT provider, model, purpose, prompt_tokens, cache_hit_tokens, "
            "completion_tokens, cost_cny, latency_ms, error "
            "FROM model_usage ORDER BY id ASC"
        ).fetchall()
    return [
        {
            "provider": str(r[0] or ""),
            "model": str(r[1] or ""),
            "purpose": str(r[2] or ""),
            "prompt_tokens": int(r[3] or 0),
            "cache_hit_tokens": int(r[4] or 0),
            "completion_tokens": int(r[5] or 0),
            "cost_cny": float(r[6] or 0.0),
            "latency_ms": int(r[7] or 0),
            "error": str(r[8] or ""),
        }
        for r in rows
    ]


def aggregate_usage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate usage rows into provider, purpose, token, KV-hit, and CNY breakdown."""
    by_provider: dict[str, dict[str, Any]] = {}
    by_purpose: dict[str, dict[str, Any]] = {}
    total_cost = 0.0
    total_prompt = 0
    total_hit = 0
    total_completion = 0
    total_errors = 0

    for u in rows:
        cost = float(u.get("cost_cny") or 0.0)
        pt = int(u.get("prompt_tokens") or 0)
        hit = int(u.get("cache_hit_tokens") or 0)
        ct = int(u.get("completion_tokens") or 0)
        err = bool(str(u.get("error") or "").strip())
        prov_key = f"{u.get('provider', '')}/{u.get('model', '')}"
        purp_key = str(u.get("purpose") or "unknown")

        total_cost += cost
        total_prompt += pt
        total_hit += hit
        total_completion += ct
        if err:
            total_errors += 1

        for bucket, key in ((by_provider, prov_key), (by_purpose, purp_key)):
            item = bucket.setdefault(
                key,
                {
                    "calls": 0,
                    "errors": 0,
                    "prompt_tokens": 0,
                    "cache_hit_tokens": 0,
                    "completion_tokens": 0,
                    "cost_cny": 0.0,
                },
            )
            item["calls"] += 1
            if err:
                item["errors"] += 1
            item["prompt_tokens"] += pt
            item["cache_hit_tokens"] += hit
            item["completion_tokens"] += ct
            item["cost_cny"] += cost

    for bucket in (by_provider, by_purpose):
        for item in bucket.values():
            pt_i = item["prompt_tokens"]
            item["cache_hit_pct"] = round(100.0 * item["cache_hit_tokens"] / pt_i, 1) if pt_i else 0.0
            item["cost_cny"] = round(item["cost_cny"], 6)

    return {
        "total_calls": len(rows),
        "total_errors": total_errors,
        "total_prompt_tokens": total_prompt,
        "total_cache_hit_tokens": total_hit,
        "cache_hit_pct": round(100.0 * total_hit / total_prompt, 1) if total_prompt else 0.0,
        "total_completion_tokens": total_completion,
        "total_cost_cny": round(total_cost, 6),
        "by_provider": by_provider,
        "by_purpose": by_purpose,
    }


class WireCapture:
    """In-memory OneBot target capturing every delivered action without network IO."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._seq = 80000

    async def reply(
        self, content: str = "", reply_to_msg_id: str = "", **_kwargs: Any
    ) -> dict[str, Any]:
        self._seq += 1
        self.events.append(
            {
                "kind": "text",
                "content": content,
                "reply_to_msg_id": reply_to_msg_id,
                "msg_id": str(self._seq),
            }
        )
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def send_image(self, image_path: Path | str, **_kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        self.events.append(
            {
                "kind": "sticker/image",
                "path": Path(str(image_path)).name,
                "msg_id": str(self._seq),
            }
        )
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def send_face(self, face_id: str, **_kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        self.events.append(
            {"kind": "qq-face", "face_id": str(face_id), "msg_id": str(self._seq)}
        )
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def send_voice(self, audio_bytes: bytes, **_kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        self.events.append(
            {"kind": "voice", "bytes": len(audio_bytes), "msg_id": str(self._seq)}
        )
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def react_with_emoji(self, msg_id: str, emoji_id: str, **_kwargs: Any) -> dict[str, Any]:
        self.events.append({"kind": "react", "msg_id": str(msg_id), "emoji_id": str(emoji_id)})
        return {"status": "ok", "retcode": 0}

    async def delete_msg(self, message_id: str, **_kwargs: Any) -> dict[str, Any]:
        self.events.append({"kind": "recall", "msg_id": str(message_id)})
        return {"status": "ok", "retcode": 0}

    async def send_poke(self, **_kwargs: Any) -> dict[str, Any]:
        self.events.append({"kind": "poke"})
        return {"status": "ok", "retcode": 0}


class NoopFeeds:
    """Offline ExternalFeedsClient stand-in when `--offline-feeds` is requested."""

    async def fetch_all(self, *_args: Any, **_kwargs: Any) -> list[str]:
        return []

    async def poll_fresh_feeds(self, *_args: Any, **_kwargs: Any) -> list[str]:
        return []

    async def fetch_shanghai_weather(self) -> str:
        return "上海多云，微风 12°C"


def install_eval_media_stubs(rt: MindV3Runtime, media_tmp_dir: Path) -> None:
    """Stub heavy TTS / image-gen APIs onto local temp placeholders without touching `src/`."""
    media_tmp_dir.mkdir(parents=True, exist_ok=True)
    seq = {"photo": 0}

    async def _fake_tts(text: str, **_kwargs: Any) -> bytes | None:
        clean = str(text or "").strip()
        if not clean:
            return None
        return b"RIFF\x24\x00\x00\x00WAVEfmt "

    async def _fake_photo(scene_prompt: str, **_kwargs: Any) -> Path | None:
        clean = str(scene_prompt or "").strip()
        if not clean:
            return None
        seq["photo"] += 1
        out = media_tmp_dir / f"photo-eval-{seq['photo']:03d}.png"
        out.write_bytes(_PNG_1X1)
        return out

    rt.media._photo_dir = media_tmp_dir / "photos"
    rt.media._voice_dir = media_tmp_dir / "voices"
    rt.media.synthesize_voice = _fake_tts  # type: ignore[method-assign]
    rt.media.render_living_photo = _fake_photo  # type: ignore[method-assign]


@contextmanager
def fast_channel_sleep() -> Iterator[None]:
    """Skip wall-clock typing sleeps in channel_qq while preserving pacing computations."""
    from companion_daemon.mind_v3 import channel_qq as channel_qq_mod

    orig_sleep = channel_qq_mod.asyncio.sleep

    async def _fast(_seconds: float) -> None:
        return None

    channel_qq_mod.asyncio.sleep = _fast  # type: ignore[assignment]
    try:
        yield
    finally:
        channel_qq_mod.asyncio.sleep = orig_sleep  # type: ignore[assignment]


def create_eval_runtime(
    tmp_db: Path,
    *,
    media_dir: Path,
    primary_provider: str | None = None,
    counterpart_name: str | None = None,
    pacing_enabled: bool = True,
    offline_feeds: bool = False,
    sim_clock: Any | None = None,
) -> tuple[MindV3Config, MindV3Runtime, WireCapture]:
    """Build an isolated MindV3Runtime solely through `load_mind_v3_config` + `MindV3Runtime`."""
    import inspect

    from companion_daemon.mind_v3.config import load_mind_v3_config
    from companion_daemon.mind_v3.runtime import MindV3Runtime

    load_dotenv_readonly()
    cfg = load_mind_v3_config(db_path=tmp_db, primary_provider=primary_provider)
    overrides: dict[str, Any] = {}
    if counterpart_name:
        overrides["counterpart_name"] = counterpart_name
    if cfg.primary_provider == "tokenhub":
        overrides["tokenhub_reasoning_effort"] = "off"
    if overrides:
        cfg = replace(cfg, **overrides)
    wire = WireCapture()
    rt_kwargs: dict[str, Any] = {
        "config": cfg,
        "feeds": NoopFeeds() if offline_feeds else None,
        "reply_target_factory": lambda: wire,
        "pacing_enabled": pacing_enabled,
    }
    if sim_clock is not None and "clock" in inspect.signature(MindV3Runtime).parameters:
        rt_kwargs["clock"] = sim_clock
    rt = MindV3Runtime(**rt_kwargs)
    install_eval_media_stubs(rt, media_dir)
    return cfg, rt, wire


class EvalSimClock:
    """Thread-safe simulated Asia/Shanghai clock compatible with Mind v3 `Clock` protocol."""

    def __init__(self, initial: datetime | None = None) -> None:
        self._current: datetime = (
            (initial if initial.tzinfo else initial.replace(tzinfo=SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
            if initial is not None
            else datetime.now(SHANGHAI_TZ)
        )

    def now(self) -> datetime:
        return self._current

    def set(self, dt: datetime) -> datetime:
        coerced = dt if dt.tzinfo else dt.replace(tzinfo=SHANGHAI_TZ)
        self._current = coerced.astimezone(SHANGHAI_TZ)
        return self._current


def _cjk_bigrams(text: str) -> set[str]:
    clean = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text or "")
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def thought_similarity(a: str, b: str) -> float:
    ba, bb = _cjk_bigrams(a), _cjk_bigrams(b)
    if not ba or not bb:
        return 0.0
    return round(len(ba & bb) / max(1, min(len(ba), len(bb))), 3)


def count_not_a_but_b(messages: list[str]) -> int:
    return sum(len(_NOT_A_BUT_B_RE.findall(b)) for b in messages)


def xray_prompt(prompt: str) -> dict[str, int]:
    """Measure character sizes of major volatile-tail sections without mutating prompt."""
    out: dict[str, int] = {"total_volatile_chars": len(prompt or "")}
    headers = [
        ("notebook_chars", "【我的内心手账】"),
        ("world_chars", "【此刻现实世界与身体状态】"),
        ("memory_chars", "【记忆与心智边界】"),
        ("latest_msg_chars", "【对方刚刚发来的新消息】"),
        ("wakeup_cue_chars", "【此刻唤醒情境】"),
    ]
    positions: list[tuple[int, str]] = []
    for key, hdr in headers:
        idx = prompt.find(hdr)
        if idx >= 0:
            positions.append((idx, key))
    positions.sort()
    for i, (pos, key) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(prompt)
        out[key] = end - pos
    for key, _ in headers:
        out.setdefault(key, 0)

    sub_markers = [
        ("inner_thread_chars", "近四十五分钟聊天里自己心里还没说完的私下念头："),
        ("pending_thoughts_chars", "刚刚还没归档的内心念头："),
        ("fresh_residue_chars", "刚才自己心里还没散掉的第一人称余波："),
        ("life_arcs_chars", "近期跨周/跨月人生主线与已落定节点："),
        ("life_chapters_chars", "走过的阶段章节记忆"),
        ("undercurrents_chars", "沉在水下的长期心事与观点暗流："),
    ]
    for key, marker in sub_markers:
        m_idx = prompt.find(marker)
        if m_idx < 0:
            out[key] = 0
            continue
        tail = prompt[m_idx:]
        next_break = len(tail)
        for sep in (
            "\n\n",
            "\n【",
            "\n沉在水下",
            "\n长期沉淀",
            "\n近期记住",
            "\n心里还挂着",
            "\n印象里",
            "\n我们之间",
            "\n最近对自己",
            "\n刚才自己",
            "\n刚刚还没",
            "\n近四十五分钟",
            "\n日历与时间",
            "\n前几天尚未",
            "\n今天与近期",
            "\n近 48 小时",
            "\n此刻脑海里",
        ):
            sp = tail.find(sep, len(marker))
            if sp > 0:
                next_break = min(next_break, sp)
        out[key] = next_break

    pre_chars = 0
    sem_chars = 0
    for ln in (prompt or "").splitlines():
        s = ln.strip()
        if s.startswith(("- [过往记忆·", "- [20年过往共鸣")):
            pre_chars += len(s)
        elif s.startswith(("- [脑海里一直留着的个人看法/梗]", "- [之前聊着聊着一起想明白的看法/梗]")):
            sem_chars += len(s)
    out["recalled_prehistory_chars"] = pre_chars
    out["recalled_semantic_chars"] = sem_chars
    return out


def format_dialogue_turn(
    now: datetime,
    user_msgs: list[str],
    act: MindAction | None,
    wire: list[dict[str, Any]],
    *,
    include_date_year: bool = False,
) -> str:
    """Format one raw unedited turn for `dialogue_only.md` (ZERO <想> or telemetry)."""
    fmt = "%Y-%m-%d %H:%M" if include_date_year else "%m-%d %H:%M"
    lines: list[str] = [f"**[{now.strftime(fmt)}]**"]
    for u in user_msgs:
        lines.append(f"- 对方：{u}")
    if act is None:
        lines.append("- 她：*（无回复）*")
        return "\n".join(lines)

    sent_any = False
    for ev in wire:
        k = ev.get("kind")
        if k == "text":
            q = " [引用]" if ev.get("reply_to_msg_id") else ""
            lines.append(f"- 她{q}：{ev.get('content', '')}")
            sent_any = True
        elif k == "react":
            lines.append(f"- 她：[贴表情:{act.react_emoji or ev.get('emoji_id')}]")
            sent_any = True
        elif k in {"sticker/image", "qq-face"}:
            p_name = str(ev.get("path") or "")
            if p_name.startswith("photo-"):
                lines.append(f"- 她：[拍照] {act.photo_scene or p_name}")
            elif k == "qq-face":
                lines.append(f"- 她：[QQ表情:{ev.get('face_id')}]")
            else:
                lines.append(f"- 她：[表情包:{act.sticker or p_name}]")
            sent_any = True
        elif k == "voice":
            lines.append(f"- 她：[语音] {act.voice_text or ''}")
            sent_any = True
        elif k == "poke":
            lines.append("- 她：[拍一拍]")
            sent_any = True
        elif k == "recall":
            lines.append("- 她：[撤回上一条]")
            sent_any = True

    if not sent_any:
        if isinstance(getattr(act, "raw", None), dict) and act.raw.get("explicit_silence"):
            lines.append("- 她：[已读未回]")
        else:
            lines.append("- 她：*（沉默）*")
    return "\n".join(lines)


def extract_action_extras(act: MindAction | None) -> list[str]:
    if act is None:
        return []
    extras: list[str] = []
    if act.reply_to_snippet:
        extras.append(f"[引用回复] {act.reply_to_snippet!r}")
    if act.sticker:
        extras.append(f"[表情包] {act.sticker!r}")
    if act.react_emoji:
        extras.append(f"[贴表情] {act.react_emoji!r}")
    if act.voice_text:
        extras.append(f"[语音] {act.voice_text!r}")
    if act.photo_scene:
        extras.append(f"[拍照] {act.photo_scene!r}")
    if act.poke:
        extras.append("[拍一拍]")
    if act.recall_own_last:
        extras.append("[撤回上一条]")
    if act.continue_seconds:
        extras.append(f"[几秒后接着说] {act.continue_seconds}s｜{act.continue_note or ''}")
    if isinstance(getattr(act, "raw", None), dict) and act.raw.get("explicit_silence"):
        extras.append("[不回]")
    return extras


def format_trace_turn(
    label: str,
    now: datetime,
    user_msgs: list[str],
    act: MindAction | None,
    wire: list[dict[str, Any]],
    *,
    phys: dict[str, Any],
    xray_snap: dict[str, int],
    th_sim: float,
) -> str:
    cur_thought = (act.inner_thought or "").strip() if act is not None else ""
    celia_msgs = list(act.messages or []) if act is not None else []
    extras = extract_action_extras(act)
    return (
        f"#### {label} ({now.strftime('%Y-%m-%d %H:%M')})\n"
        f"- **Physics**: E={phys.get('energy_level', 0.0):.2f}, "
        f"affect=({phys.get('core_affect_valence', 0.0):+.2f}, {phys.get('core_affect_arousal', 0.0):.2f}), "
        f"R={phys.get('activity_absorption', 0.0):.2f}\n"
        f"- **Prompt X-Ray (chars)**: sys={xray_snap.get('effective_system_chars', 0)} | "
        f"total={xray_snap.get('total_volatile_chars', 0)} | "
        f"nb={xray_snap.get('notebook_chars', 0)} (undercurrents={xray_snap.get('undercurrents_chars', 0)}, "
        f"inner_thread={xray_snap.get('inner_thread_chars', 0)}, "
        f"pending={xray_snap.get('pending_thoughts_chars', 0)}, "
        f"residue={xray_snap.get('fresh_residue_chars', 0)}) | "
        f"world={xray_snap.get('world_chars', 0)} (life_arcs={xray_snap.get('life_arcs_chars', 0)}) | "
        f"mem={xray_snap.get('memory_chars', 0)} (pre={xray_snap.get('recalled_prehistory_chars', 0)}, "
        f"sem={xray_snap.get('recalled_semantic_chars', 0)})\n"
        f"- **Thought Self-Overlap vs Prev Turn**: `{th_sim:.2f}`\n"
        f"- **User**: {json.dumps(user_msgs, ensure_ascii=False)}\n"
        f"- **Celia `<想>`**: {json.dumps(cur_thought, ensure_ascii=False)}\n"
        f"- **Celia `<说>`**: {json.dumps(celia_msgs, ensure_ascii=False)}\n"
        f"- **Extras**: {json.dumps(extras, ensure_ascii=False)}\n"
        f"- **Wire**: {json.dumps(wire, ensure_ascii=False)}"
    )


async def apply_world_seed_snapshot(
    rt: MindV3Runtime,
    snap: dict[str, Any],
    *,
    now: datetime,
    include_event: bool = True,
) -> WorldEvent | None:
    """Load a captured WorldEngine snapshot into an isolated runtime DB."""
    from companion_daemon.mind_v3.models import EmbodiedState, WorldEvent
    if isinstance(snap.get("macro_life_horizon"), dict) and snap["macro_life_horizon"]:
        rt.store.save_kv("macro_life_horizon", snap["macro_life_horizon"], at=now)
    if isinstance(snap.get("undercurrents"), list):
        rt.mind.notebook.undercurrents = list(snap["undercurrents"])
        rt.store.save_notebook(rt.mind.notebook, at=now)
    if isinstance(snap.get("embodied"), dict):
        rt.world.save_embodied(EmbodiedState.from_dict(snap["embodied"]))

    ev_obj: WorldEvent | None = None
    if include_event:
        ev_d = snap.get("event")
        if isinstance(ev_d, dict) and str(ev_d.get("summary") or "").strip():
            ev_obj = WorldEvent(
                event_id=str(ev_d.get("event_id") or "we:seed"),
                occurred_at=datetime.fromisoformat(str(ev_d["occurred_at"])),
                causal_weight=str(ev_d.get("causal_weight") or "ambient"),
                summary=str(ev_d["summary"]),
                unknown_boundary=str(ev_d.get("unknown_boundary") or ""),
                involved_npcs=tuple(ev_d.get("involved_npcs") or ()),
                shared_with_user=bool(ev_d.get("shared_with_user", False)),
                irreversible=bool(ev_d.get("irreversible", False)),
            )
            rt.world.add_event(ev_obj)
    sem_tk = snap.get("semantic_takeaway")
    if isinstance(sem_tk, dict) and str(sem_tk.get("takeaway") or "").strip():
        await rt.memory.add_semantic_repertoire(
            takeaway=str(sem_tk["takeaway"]),
            occurred_at=now,
            origin_hint=str(sem_tk.get("origin_hint") or ""),
            known_by={"self"},
            embed=True,
        )
    return ev_obj


def load_seed_file(seed_path: Path | None) -> dict[str, Any]:
    if seed_path is None or not seed_path.is_file():
        return {}
    return json.loads(seed_path.read_text(encoding="utf-8"))


# ==================== Transcript Parsers (Offline Diagnostics & Blinding) ====================

@dataclass(slots=True)
class ParsedTurn:
    scenario_id: str
    sample_idx: int
    turn_index: int
    timestamp: str = ""
    user_bubbles: list[str] = field(default_factory=list)
    inner_thought: str = ""
    reply_bubbles: list[str] = field(default_factory=list)
    modalities: list[str] = field(default_factory=list)
    voice_texts: list[str] = field(default_factory=list)
    explicit_silence: bool = False

    @property
    def is_silent(self) -> bool:
        return (not self.reply_bubbles and not self.modalities) or self.explicit_silence


@dataclass(slots=True)
class ParsedSample:
    scenario_id: str
    scenario_title: str
    sample_idx: int
    raw_markdown: str
    turns: list[ParsedTurn] = field(default_factory=list)


_SCENARIO_HDR_RE = re.compile(r"^##\s+(?:场景[：:]\s*)?(.+?)\s*$")
_SAMPLE_HDR_RE = re.compile(r"^###\s+样本\s*(\d+)\b.*$")
_TURN_TS_RE = re.compile(r"^\*\*\[(.+?)\]\*\*\s*$")
_USER_LINE_RE = re.compile(r"^- 对方[：:]\s*(.*)$")
_SELF_LINE_RE = re.compile(r"^- 她(?:\s*\[引用\]|（[^）]*）)?[：:]\s*(.*)$")
_TRACE_TURN_RE = re.compile(r"^####\s+(.+?)\s*(?:\(([^)]+)\))?\s*$")


def _extract_scenario_id(raw_heading: str) -> str:
    clean = raw_heading.strip().strip("`")
    if "（" in clean:
        clean = clean.split("（", 1)[0].strip()
    if "(" in clean:
        clean = clean.split("(", 1)[0].strip()
    return clean.strip("` ")


def _classify_self_bullet(body: str, turn: ParsedTurn) -> None:
    s = body.strip()
    if not s or s in {"*（沉默）*", "*（无回复）*", "*(沉默)*", "*(无回复)*", "（沉默）", "（无回复）"}:
        return
    if s == "[已读未回]" or s == "[不回]":
        turn.explicit_silence = True
        return
    if s.startswith("[表情包:") or s.startswith("[表情包："):
        turn.modalities.append("sticker")
        return
    if s.startswith("[QQ表情:") or s.startswith("[QQ表情："):
        turn.modalities.append("qq-face")
        return
    if s.startswith("[贴表情:") or s.startswith("[贴表情："):
        turn.modalities.append("react")
        return
    if s.startswith("[语音]"):
        turn.modalities.append("voice")
        vtxt = s[4:].strip()
        if vtxt:
            turn.voice_texts.append(vtxt)
        return
    if s.startswith("[拍照]"):
        turn.modalities.append("photo")
        return
    if s == "[拍一拍]":
        turn.modalities.append("poke")
        return
    if s == "[撤回上一条]":
        turn.modalities.append("recall")
        return
    turn.reply_bubbles.append(s)


def parse_dialogue_markdown(text: str) -> list[ParsedSample]:
    """Parse `dialogue_only.md` (with or without `### 样本 N` headers) into samples & turns."""
    samples: list[ParsedSample] = []
    cur_scenario_id = "default"
    cur_scenario_title = "default"
    cur_sample_idx = 1
    cur_lines: list[str] = []
    cur_turns: list[ParsedTurn] = []
    cur_turn: ParsedTurn | None = None
    saw_sample_hdr_in_scenario = False

    def _flush_turn() -> None:
        nonlocal cur_turn
        if cur_turn is not None:
            if cur_turn.user_bubbles or cur_turn.reply_bubbles or cur_turn.modalities or cur_turn.explicit_silence:
                cur_turns.append(cur_turn)
            cur_turn = None

    def _flush_sample() -> None:
        nonlocal cur_lines, cur_turns
        _flush_turn()
        raw_md = "\n".join(cur_lines).strip()
        if cur_turns or raw_md:
            samples.append(
                ParsedSample(
                    scenario_id=cur_scenario_id,
                    scenario_title=cur_scenario_title,
                    sample_idx=cur_sample_idx,
                    raw_markdown=raw_md,
                    turns=list(cur_turns),
                )
            )
        cur_lines = []
        cur_turns = []

    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("# ") and not stripped.startswith("## "):
            continue
        m_scen = _SCENARIO_HDR_RE.match(stripped)
        if m_scen:
            _flush_sample()
            cur_scenario_title = m_scen.group(1).strip()
            cur_scenario_id = _extract_scenario_id(cur_scenario_title)
            cur_sample_idx = 1
            saw_sample_hdr_in_scenario = False
            continue
        m_samp = _SAMPLE_HDR_RE.match(stripped)
        if m_samp:
            if saw_sample_hdr_in_scenario or cur_turns or cur_lines:
                _flush_sample()
            cur_sample_idx = int(m_samp.group(1))
            saw_sample_hdr_in_scenario = True
            continue
        if stripped == "---":
            _flush_turn()
            continue

        cur_lines.append(line)
        m_ts = _TURN_TS_RE.match(stripped)
        if m_ts:
            _flush_turn()
            cur_turn = ParsedTurn(
                scenario_id=cur_scenario_id,
                sample_idx=cur_sample_idx,
                turn_index=len(cur_turns) + 1,
                timestamp=m_ts.group(1).strip(),
            )
            continue

        m_u = _USER_LINE_RE.match(stripped)
        if m_u:
            if cur_turn is None or (cur_turn.reply_bubbles or cur_turn.modalities or cur_turn.explicit_silence):
                _flush_turn()
                cur_turn = ParsedTurn(
                    scenario_id=cur_scenario_id,
                    sample_idx=cur_sample_idx,
                    turn_index=len(cur_turns) + 1,
                )
            val = m_u.group(1).strip()
            if val:
                cur_turn.user_bubbles.append(val)
            continue

        m_s = _SELF_LINE_RE.match(stripped)
        if m_s:
            if cur_turn is None:
                cur_turn = ParsedTurn(
                    scenario_id=cur_scenario_id,
                    sample_idx=cur_sample_idx,
                    turn_index=len(cur_turns) + 1,
                )
            _classify_self_bullet(m_s.group(1), cur_turn)
            continue

    _flush_sample()
    return samples


def _decode_json_or_literal(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    try:
        return json.loads(s)
    except Exception:
        return s


def parse_trace_markdown(text: str) -> list[ParsedSample]:
    """Parse `full_trace.md` (with `<想>`, `<说>`, and Wire events) into samples & turns."""
    samples: list[ParsedSample] = []
    cur_scenario_id = "default"
    cur_scenario_title = "default"
    cur_sample_idx = 1
    cur_turns: list[ParsedTurn] = []
    cur_turn: ParsedTurn | None = None
    saw_sample_hdr = False

    def _flush_turn() -> None:
        nonlocal cur_turn
        if cur_turn is not None:
            cur_turns.append(cur_turn)
            cur_turn = None

    def _flush_sample() -> None:
        nonlocal cur_turns
        _flush_turn()
        if cur_turns:
            samples.append(
                ParsedSample(
                    scenario_id=cur_scenario_id,
                    scenario_title=cur_scenario_title,
                    sample_idx=cur_sample_idx,
                    raw_markdown="",
                    turns=list(cur_turns),
                )
            )
            cur_turns = []

    for line in (text or "").splitlines():
        stripped = line.strip()
        m_scen = _SCENARIO_HDR_RE.match(stripped)
        if m_scen:
            _flush_sample()
            cur_scenario_title = m_scen.group(1).strip()
            cur_scenario_id = _extract_scenario_id(cur_scenario_title)
            cur_sample_idx = 1
            saw_sample_hdr = False
            continue
        m_samp = _SAMPLE_HDR_RE.match(stripped)
        if m_samp:
            if saw_sample_hdr or cur_turns:
                _flush_sample()
            cur_sample_idx = int(m_samp.group(1))
            saw_sample_hdr = True
            continue
        m_turn = _TRACE_TURN_RE.match(stripped)
        if m_turn:
            _flush_turn()
            cur_turn = ParsedTurn(
                scenario_id=cur_scenario_id,
                sample_idx=cur_sample_idx,
                turn_index=len(cur_turns) + 1,
                timestamp=(m_turn.group(2) or "").strip(),
            )
            continue
        if cur_turn is None:
            continue

        if stripped.startswith("- **User**:"):
            val = _decode_json_or_literal(stripped.split(":", 1)[1])
            if isinstance(val, list):
                cur_turn.user_bubbles = [str(x) for x in val if str(x).strip()]
            elif isinstance(val, str) and val:
                cur_turn.user_bubbles = [val]
        elif stripped.startswith("- **Celia `<想>`**:"):
            val = _decode_json_or_literal(stripped.split(":", 1)[1])
            cur_turn.inner_thought = str(val or "").strip()
        elif stripped.startswith("- **Celia `<说>`**:"):
            val = _decode_json_or_literal(stripped.split(":", 1)[1])
            if isinstance(val, list):
                cur_turn.reply_bubbles = [str(x) for x in val if str(x).strip()]
            elif isinstance(val, str) and val:
                cur_turn.reply_bubbles = [val]
        elif stripped.startswith("- **Extras**:"):
            val = _decode_json_or_literal(stripped.split(":", 1)[1])
            items = val if isinstance(val, list) else [str(val)]
            for item in items:
                it = str(item)
                if "[表情包]" in it:
                    cur_turn.modalities.append("sticker")
                elif "[贴表情]" in it:
                    cur_turn.modalities.append("react")
                elif "[语音]" in it:
                    cur_turn.modalities.append("voice")
                    m_v = re.search(r"\[语音\]\s*(.+)$", it)
                    if m_v:
                        cur_turn.voice_texts.append(m_v.group(1).strip("'\" "))
                elif "[拍照]" in it:
                    cur_turn.modalities.append("photo")
                elif "[拍一拍]" in it:
                    cur_turn.modalities.append("poke")
                elif "[撤回上一条]" in it:
                    cur_turn.modalities.append("recall")
                elif "[不回]" in it:
                    cur_turn.explicit_silence = True
        elif stripped.startswith("- **Wire**:"):
            val = _decode_json_or_literal(stripped.split(":", 1)[1])
            if isinstance(val, list) and not cur_turn.modalities:
                for ev in val:
                    if not isinstance(ev, dict):
                        continue
                    k = ev.get("kind")
                    if k == "sticker/image":
                        p_name = str(ev.get("path") or "")
                        cur_turn.modalities.append("photo" if p_name.startswith("photo-") else "sticker")
                    elif k == "qq-face":
                        cur_turn.modalities.append("qq-face")
                    elif k == "react":
                        cur_turn.modalities.append("react")
                    elif k == "voice":
                        cur_turn.modalities.append("voice")
                    elif k == "poke":
                        cur_turn.modalities.append("poke")

    _flush_sample()
    return samples


def load_eval_samples(target: Path) -> list[ParsedSample]:
    """Load parsed samples from either a run directory or a single `.md` transcript."""
    if target.is_dir():
        dlg_path = target / "dialogue_only.md"
        trace_path = target / "full_trace.md"
        if dlg_path.is_file() and trace_path.is_file():
            dlg_samples = parse_dialogue_markdown(dlg_path.read_text(encoding="utf-8"))
            trace_samples = parse_trace_markdown(trace_path.read_text(encoding="utf-8"))
            trace_map: dict[tuple[str, int], list[ParsedTurn]] = {
                (s.scenario_id, s.sample_idx): s.turns for s in trace_samples
            }
            for samp in dlg_samples:
                t_turns = trace_map.get((samp.scenario_id, samp.sample_idx), [])
                # Align inner_thought sequentially for turns that match (ignoring short_continue splits if extra)
                idx_t = 0
                for d_turn in samp.turns:
                    if idx_t < len(t_turns):
                        d_turn.inner_thought = t_turns[idx_t].inner_thought
                        idx_t += 1
            return dlg_samples
        if dlg_path.is_file():
            return parse_dialogue_markdown(dlg_path.read_text(encoding="utf-8"))
        if trace_path.is_file():
            return parse_trace_markdown(trace_path.read_text(encoding="utf-8"))
        raise FileNotFoundError(f"No dialogue_only.md or full_trace.md found in {target}")

    if not target.is_file():
        raise FileNotFoundError(f"Eval input not found: {target}")
    raw = target.read_text(encoding="utf-8")
    if "- **Celia `<想>`**:" in raw or "#### " in raw:
        return parse_trace_markdown(raw)
    return parse_dialogue_markdown(raw)


def open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    """Open SQLite strictly read-only via URI `?mode=ro`."""
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)
