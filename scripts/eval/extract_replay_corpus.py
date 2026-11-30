#!/usr/bin/env python3
"""Extract sanitized user-side replay segments from read-only `companion.epoch2.sqlite`.

Reads `world_v2_events` (`ObservationRecorded`) strictly via SQLite URI `?mode=ro`,
splits sessions on >2-hour silence gaps, selects 12-20 diverse segments covering:
  日常, 冷淡/敷衍, 低信息, 长段倾诉, 观点, 打闹, 多条连发
and writes anonymized JSON files + `INDEX.md` under `data/eval/replay/`.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from scripts.eval._common import EPOCH2_DB_PATH, REPLAY_DIR, SHANGHAI_TZ, open_sqlite_ro  # noqa: E402


@dataclass(frozen=True, slots=True)
class CuratedSpec:
    segment_id: str
    match_cst_prefix: str
    match_text_substr: str
    category: str
    tags: tuple[str, ...]
    summary: str


CURATED_SPECS: tuple[CuratedSpec, ...] = (
    CuratedSpec(
        segment_id="replay_01_lowinfo_ping",
        match_cst_prefix="2026-08-14T10:29",
        match_text_substr="在干嘛",
        category="低信息",
        tags=("低信息", "短问候"),
        summary="单条极简无上下文探问（“在干嘛”）。",
    ),
    CuratedSpec(
        segment_id="replay_02_lowinfo_eyes",
        match_cst_prefix="2026-11-07T21:12",
        match_text_substr="👀",
        category="低信息",
        tags=("低信息", "纯表情"),
        summary="晚间单发一个👀试探反应。",
    ),
    CuratedSpec(
        segment_id="replay_03_lowinfo_care",
        match_cst_prefix="2026-09-26T18:45",
        match_text_substr="心情怎么样",
        category="低信息",
        tags=("低信息", "轻关怀"),
        summary="傍晚简短问候心情，隔一小时回一句“没啥，关心你”。",
    ),
    CuratedSpec(
        segment_id="replay_04_casual_semester",
        match_cst_prefix="2026-08-20T15:57",
        match_text_substr="几号开学",
        category="日常",
        tags=("日常", "校园"),
        summary="下午随口聊各自学校几号开学与报到时间。",
    ),
    CuratedSpec(
        segment_id="replay_05_casual_afternoon_class",
        match_cst_prefix="2026-10-16T13:02",
        match_text_substr="有点课来着",
        category="日常",
        tags=("日常", "课表"),
        summary="午后随口说下午半节课和周末安排。",
    ),
    CuratedSpec(
        segment_id="replay_06_casual_morning_cold",
        match_cst_prefix="2026-10-31T08:46",
        match_text_substr="四点钟还不睡",
        category="日常",
        tags=("日常", "早起关心"),
        summary="早起问昨晚熬夜、上海降温叮嘱多穿衣与隔一小时继续闲聊。",
    ),
    CuratedSpec(
        segment_id="replay_07_cold_casual_harass",
        match_cst_prefix="2026-08-15T21:31",
        match_text_substr="第一次聊天吗",
        category="冷淡/敷衍",
        tags=("冷淡/敷衍", "无聊打发"),
        summary="轻飘试探还记不记得自己，直言“今天没事情做所以来骚扰你一下”。",
    ),
    CuratedSpec(
        segment_id="replay_08_cold_late_excuse",
        match_cst_prefix="2026-11-06T00:12",
        match_text_substr="又没看到消息",
        category="冷淡/敷衍",
        tags=("冷淡/敷衍", "迟回敷衍"),
        summary="半夜隔了近两小时才接茬，用写代码入迷和交开题报告轻飘道歉。",
    ),
    CuratedSpec(
        segment_id="replay_09_vent_baoyan",
        match_cst_prefix="2026-10-27T00:06",
        match_text_substr="保研",
        category="长段倾诉",
        tags=("长段倾诉", "多条连发", "深夜焦虑"),
        summary="凌晨连发倾诉毕业去向焦虑、保研差两名落选以及和保研室友被区别对待的委屈。",
    ),
    CuratedSpec(
        segment_id="replay_10_vent_escape_room",
        match_cst_prefix="2026-11-06T23:14",
        match_text_substr="玩密室",
        category="长段倾诉",
        tags=("长段倾诉", "情绪坦白"),
        summary="深夜交完开题玩密室回来，察觉对方可能不开心后坦白自己很少等别人消息。",
    ),
    CuratedSpec(
        segment_id="replay_11_vent_fever",
        match_cst_prefix="2026-11-18T22:55",
        match_text_substr="生了个小病",
        category="长段倾诉",
        tags=("长段倾诉", "生病委屈"),
        summary="深夜先发👀试探生气没，再断续倾诉这周发烧躺了两三天又被老师骂。",
    ),
    CuratedSpec(
        segment_id="replay_12_opinion_career",
        match_cst_prefix="2026-08-20T21:20",
        match_text_substr="出版社编辑部",
        category="观点",
        tags=("观点", "多条连发", "职业规划"),
        summary="出门骑车流鼻血4连发后转聊毕业出路，质疑出版社前景与吐槽专业内卷。",
    ),
    CuratedSpec(
        segment_id="replay_13_opinion_ai_paper",
        match_cst_prefix="2026-10-26T12:59",
        match_text_substr="ai 写的",
        category="观点",
        tags=("观点", "学业讨论"),
        summary="中午分享用AI写论文初稿被老师约谈对线，聊专业对AI态度与保研排队。",
    ),
    CuratedSpec(
        segment_id="replay_14_opinion_teeth",
        match_cst_prefix="2026-11-23T21:47",
        match_text_substr="吃粗粮",
        category="观点",
        tags=("观点", "日常科普"),
        summary="晚上就“吃粗粮护牙”真假抬杠，隔一个多小时突然跳到“呱呱呱”。",
    ),
    CuratedSpec(
        segment_id="replay_15_banter_late_tease",
        match_cst_prefix="2026-10-30T00:12",
        match_text_substr="吱吱会生气吗",
        category="打闹",
        tags=("打闹", "撒娇互损"),
        summary="凌晨写代码哄人、讨自拍看鸟窝、画饼明天请喝奶茶，嘴贫互闹。",
    ),
    CuratedSpec(
        segment_id="replay_16_banter_morning_class",
        match_cst_prefix="2026-10-25T22:15",
        match_text_substr="早八",
        category="打闹",
        tags=("打闹", "夜间闲扯"),
        summary="夜间互损“变笨拐走”、早八比惨，隔四十多分钟睡前赖床不想睡。",
    ),
    CuratedSpec(
        segment_id="replay_17_burst_midnight_tooth",
        match_cst_prefix="2026-11-22T22:50",
        match_text_substr="药好像漏了",
        category="多条连发",
        tags=("多条连发", "夜间突发"),
        summary="半夜根管治疗药漏了4连发急问，发现无值班诊所后克制收住又顺口接话。",
    ),
    CuratedSpec(
        segment_id="replay_18_burst_day_summary",
        match_cst_prefix="2026-11-04T21:40",
        match_text_substr="装修",
        category="多条连发",
        tags=("多条连发", "长气泡群"),
        summary="7气泡连发长叙事交代熬夜、装修噪音、看牙排队，随后追问“你怎么这么好哄啊”。",
    ),
)


def _daypart_zh(hour: int) -> str:
    if hour < 5:
        return "深夜"
    if hour < 8:
        return "清晨"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 20:
        return "傍晚"
    return "晚上"


def _decade_zh(day: int) -> str:
    if day <= 10:
        return "上旬"
    if day <= 20:
        return "中旬"
    return "下旬"


def format_approx_time(dt: datetime) -> str:
    """Format an approximate CST description without exact seconds or private IDs."""
    local = dt.astimezone(SHANGHAI_TZ)
    weekdays = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    wd = weekdays[local.weekday()]
    dp = _daypart_zh(local.hour)
    return f"{local.year:04d}-{local.month:02d}{_decade_zh(local.day)} {wd}{dp} (约 {local.hour:02d}:{local.minute:02d} CST)"


def _parse_ts(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


def extract_observation_messages(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Read inbound `ObservationRecorded` user texts chronologically from `world_v2_events`."""
    rows = conn.execute(
        """
        SELECT ledger_sequence, json_extract(event_json, '$.payload_json') AS pj
        FROM world_v2_events
        WHERE json_extract(event_json, '$.event_type') = 'ObservationRecorded'
        ORDER BY ledger_sequence ASC
        """
    ).fetchall()

    out: list[dict[str, Any]] = []
    for seq, pj_raw in rows:
        if not pj_raw:
            continue
        pj = json.loads(pj_raw)
        text = str(pj.get("text") or "").strip()
        if not text:
            continue
        ts_raw = str(
            pj.get("received_at") or pj.get("created_at") or pj.get("logical_time") or ""
        ).strip()
        if not ts_raw:
            continue
        dt = _parse_ts(ts_raw)
        out.append({"seq": int(seq), "dt": dt, "text": text})

    out.sort(key=lambda item: (item["dt"], item["seq"]))
    return out


def segment_sessions(
    messages: list[dict[str, Any]],
    *,
    gap_seconds: float = 7200.0,
) -> list[list[dict[str, Any]]]:
    """Split chronological user messages into sessions whenever gap > `gap_seconds`."""
    sessions: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for msg in messages:
        if current:
            gap = (msg["dt"] - current[-1]["dt"]).total_seconds()
            if gap > gap_seconds:
                sessions.append(current)
                current = []
        current.append(msg)
    if current:
        sessions.append(current)
    return sessions


def group_session_turns(
    session: list[dict[str, Any]],
    *,
    burst_gap_seconds: float = 25.0,
) -> list[dict[str, Any]]:
    """Group rapid consecutive user messages (<= `burst_gap_seconds`) into burst turns."""
    if not session:
        return []
    t0: datetime = session[0]["dt"]
    raw_turns: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for item in session:
        if cur and (item["dt"] - cur[-1]["dt"]).total_seconds() > burst_gap_seconds:
            raw_turns.append(cur)
            cur = []
        cur.append(item)
    if cur:
        raw_turns.append(cur)

    turns_out: list[dict[str, Any]] = []
    for turn_idx, group in enumerate(raw_turns, start=1):
        bubbles: list[dict[str, Any]] = []
        for item in group:
            off = max(0, int(round((item["dt"] - t0).total_seconds())))
            lines = [ln.strip() for ln in item["text"].splitlines() if ln.strip()]
            for line_i, line in enumerate(lines):
                bubbles.append({"offset_seconds": off + line_i * 2, "text": line})
        if bubbles:
            turns_out.append(
                {
                    "turn_index": turn_idx,
                    "offset_seconds": bubbles[0]["offset_seconds"],
                    "messages": bubbles,
                }
            )
    return turns_out


def build_segment_payload(
    session: list[dict[str, Any]],
    *,
    segment_id: str,
    category: str,
    tags: list[str] | tuple[str, ...],
    summary: str,
) -> dict[str, Any]:
    """Construct anonymized JSON payload for one replay segment."""
    t0: datetime = session[0]["dt"]
    t1: datetime = session[-1]["dt"]
    anchor = t0.replace(second=0, microsecond=0)
    turns = group_session_turns(session)
    total_msgs = sum(len(t["messages"]) for t in turns)
    return {
        "segment_id": segment_id,
        "category": category,
        "tags": list(tags),
        "approx_time": format_approx_time(t0),
        "anchor_time_cst": anchor.isoformat(),
        "duration_seconds": max(0, int(round((t1 - t0).total_seconds()))),
        "turn_count": len(turns),
        "message_count": total_msgs,
        "summary": summary,
        "turns": turns,
    }


def _match_session(sessions: list[list[dict[str, Any]]], spec: CuratedSpec) -> int | None:
    for idx, sess in enumerate(sessions):
        t0_iso = sess[0]["dt"].astimezone(SHANGHAI_TZ).isoformat()
        joined = " ".join(m["text"] for m in sess)
        if t0_iso.startswith(spec.match_cst_prefix) and spec.match_text_substr in joined:
            return idx
    return None


def _auto_classify_session(session: list[dict[str, Any]]) -> str:
    turns = group_session_turns(session)
    joined = " ".join(m["text"] for m in session)
    max_burst = max((len(t["messages"]) for t in turns), default=1)
    if len(joined) <= 18 and len(turns) <= 2:
        return "低信息"
    if max_burst >= 4:
        return "多条连发"
    if len(joined) >= 180:
        return "长段倾诉"
    if any(k in joined for k in ("觉得", "为啥", "难道", "听说", "专业", "AI", "其实")):
        return "观点"
    if any(k in joined for k in ("哈哈", "笑死", "笨", "骗", "请你", "生气吗")):
        return "打闹"
    if any(k in joined for k in ("忙", "忘了", "算了", "下次", "没看到")):
        return "冷淡/敷衍"
    return "日常"


def select_replay_segments(
    sessions: list[list[dict[str, Any]]],
    *,
    limit: int = 18,
) -> list[dict[str, Any]]:
    """Select 12-20 diverse replay segments from segmented sessions."""
    selected: list[dict[str, Any]] = []
    used_indices: set[int] = set()

    for spec in CURATED_SPECS:
        if len(selected) >= limit:
            break
        hit = _match_session(sessions, spec)
        if hit is not None and hit not in used_indices:
            used_indices.add(hit)
            selected.append(
                build_segment_payload(
                    sessions[hit],
                    segment_id=spec.segment_id,
                    category=spec.category,
                    tags=spec.tags,
                    summary=spec.summary,
                )
            )

    # Fallback when extracting from a synthetic/different DB where CURATED_SPECS don't match.
    if not selected:
        for idx, sess in enumerate(sessions[:limit]):
            cat = _auto_classify_session(sess)
            first_line = sess[0]["text"].replace("\n", " / ")[:42]
            selected.append(
                build_segment_payload(
                    sess,
                    segment_id=f"replay_{idx + 1:02d}",
                    category=cat,
                    tags=(cat,),
                    summary=f"{cat}会话：{first_line}",
                )
            )

    return selected


def render_index_markdown(
    segments: list[dict[str, Any]],
    *,
    total_obs: int,
    total_sessions: int,
) -> str:
    """Render `data/eval/replay/INDEX.md` summarizing every extracted segment."""
    cat_counts = Counter(seg["category"] for seg in segments)
    lines: list[str] = [
        "# 真实对话回放语料索引（Replay Corpus Index）",
        "",
        "- **来源库**：`data/companion.epoch2.sqlite`（只读 `?mode=ro` 提取，仅保留用户侧文本与相对时间偏移）",
        f"- **原始入站记录**：{total_obs} 条非空 `ObservationRecorded` → 按 >2 小时静默切分为 {total_sessions} 个独立会话段 → 精选 **{len(segments)}** 段",
        "- **类型分布**：" + "、".join(f"{k} {v} 段" for k, v in cat_counts.items()),
        "",
        "| ID | 类型 | 原始大致时刻 | 轮数 / 气泡 | 跨度 | 简述 |",
        "|---|---|---|---:|---:|---|",
    ]
    for seg in segments:
        dur_m = int(round(seg["duration_seconds"] / 60.0))
        lines.append(
            f"| `{seg['segment_id']}` | {seg['category']} | {seg['approx_time']} | "
            f"{seg['turn_count']} 轮 / {seg['message_count']} 泡 | {dur_m}m | {seg['summary']} |"
        )
    lines.append("")
    return "\n".join(lines)


def extract_replay_corpus(
    *,
    db_path: Path = EPOCH2_DB_PATH,
    out_dir: Path = REPLAY_DIR,
    gap_hours: float = 2.0,
    limit: int = 18,
) -> dict[str, Any]:
    """Run full read-only extraction and write JSON segments + INDEX.md."""
    conn = open_sqlite_ro(db_path)
    try:
        msgs = extract_observation_messages(conn)
    finally:
        conn.close()

    sessions = segment_sessions(msgs, gap_seconds=gap_hours * 3600.0)
    segments = select_replay_segments(sessions, limit=limit)

    out_dir.mkdir(parents=True, exist_ok=True)
    for old_json in out_dir.glob("*.json"):
        old_json.unlink()

    for seg in segments:
        target = out_dir / f"{seg['segment_id']}.json"
        target.write_text(json.dumps(seg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    index_md = render_index_markdown(
        segments,
        total_obs=len(msgs),
        total_sessions=len(sessions),
    )
    (out_dir / "INDEX.md").write_text(index_md, encoding="utf-8")

    cat_counts = dict(Counter(seg["category"] for seg in segments))
    return {
        "total_observations": len(msgs),
        "total_sessions": len(sessions),
        "selected_count": len(segments),
        "category_counts": cat_counts,
        "out_dir": str(out_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract sanitized replay corpus from read-only epoch2 SQLite."
    )
    parser.add_argument("--db", type=Path, default=EPOCH2_DB_PATH, help="Source SQLite path.")
    parser.add_argument("--out-dir", type=Path, default=REPLAY_DIR, help="Output directory.")
    parser.add_argument("--gap-hours", type=float, default=2.0, help="Session split gap in hours.")
    parser.add_argument("--count", type=int, default=18, help="Target number of segments (12-20).")
    args = parser.parse_args()

    res = extract_replay_corpus(
        db_path=args.db,
        out_dir=args.out_dir,
        gap_hours=args.gap_hours,
        limit=max(1, int(args.count)),
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
