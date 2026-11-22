#!/usr/bin/env python3
"""Zero-cost, strictly read-only (?mode=ro) long-horizon vitality & anti-collapse doctor.

Scans a World V2 SQLite database (and optional external perception SQLite DB) in < 2 seconds
with 0 LLM calls and 0 database writes, checking 8 long-term physical & behavioral vital signs:
  1. Physical storage, WAL health, prunable table bloat & 365-day growth projection
  2. Life richness, self-directed day_open cadence & location concentration
  3. Photo candidate -> media selection -> media delivery conversion funnel
  4. Outbound multimodal expression mix (text / voice / meme / photo / sticker)
  5. Relationship trajectory, zero-floor axes & silence-spiral drift guard
  6. Social (NPC) freshness, open-world places & aspirations/life-arc vitality
  7. External world perception source diversity & failure health
  8. Ephemeral appearance freshness, private impression age & model reliability

Exit codes:
  0 = HEALTHY (no WARN/CRIT)
  1 = WARN    (non-fatal drift or maintenance backlog)
  2 = CRIT    (severe physical/behavioral collapse risk)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _connect_ro(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    con = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=2.0)
    con.execute("PRAGMA query_only = ON")
    return con


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _load_head_items(con: sqlite3.Connection, world_id: str, field: str) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT item_json FROM world_v2_head_state_items WHERE world_id=? AND field=? ORDER BY idx",
        (world_id, field),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for (raw,) in rows:
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def _detect_primary_world(con: sqlite3.Connection, requested: str | None) -> str:
    if requested:
        return requested
    row = con.execute(
        "SELECT world_id FROM world_v2_events GROUP BY world_id ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise RuntimeError("No events found in world_v2_events")
    return str(row[0])


def run_doctor(
    *,
    db_path: Path,
    perception_db_path: Path | None,
    world_id: str | None = None,
    window_days: int = 14,
) -> dict[str, Any]:
    started = time.perf_counter()
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    con = _connect_ro(db_path)
    try:
        primary_world = _detect_primary_world(con, world_id)
        checks: list[dict[str, Any]] = []

        def add_check(name: str, status: str, summary: str, metrics: dict[str, Any]) -> None:
            checks.append(
                {
                    "name": name,
                    "status": status,
                    "summary": summary,
                    "metrics": metrics,
                }
            )

        # Anchor "now" to latest committed logical_time in the world
        event_refs = _load_head_items(con, primary_world, "committed_world_event_refs")
        times = [t for ref in event_refs if (t := _parse_iso(ref.get("logical_time"))) is not None]
        if times:
            first_dt = min(times)
            latest_dt = max(times)
        else:
            first_dt = datetime.now(timezone.utc)
            latest_dt = first_dt
        age_days = max(1.0, (latest_dt - first_dt).total_seconds() / 86400.0)
        window_start = latest_dt - timedelta(days=max(1, window_days))

        # ------------------------------------------------------------------
        # 1. Physical Storage & Growth Trajectory
        # ------------------------------------------------------------------
        db_bytes = db_path.stat().st_size
        wal_path = Path(str(db_path) + "-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        page_size = int(con.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(con.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(con.execute("PRAGMA freelist_count").fetchone()[0])
        active_mb = (page_count - freelist_count) * page_size / 1048576.0
        freelist_mb = freelist_count * page_size / 1048576.0
        db_mb = db_bytes / 1048576.0
        wal_mb = wal_bytes / 1048576.0
        mb_per_day = active_mb / age_days
        projected_365d_gb = (mb_per_day * 365.0) / 1024.0

        ckpt_count, ckpt_mb = (0, 0.0)
        if _table_exists(con, "replay_state_checkpoints"):
            row = con.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(state_compressed)), 0)/1048576.0 "
                "FROM replay_state_checkpoints WHERE world_id=?",
                (primary_world,),
            ).fetchone()
            ckpt_count, ckpt_mb = int(row[0]), float(row[1])

        outlook_attempts_cnt, outlook_attempts_mb = (0, 0.0)
        if _table_exists(con, "world_outlook_attempts"):
            row = con.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0)/1048576.0 "
                "FROM world_outlook_attempts WHERE world_id=?",
                (primary_world,),
            ).fetchone()
            outlook_attempts_cnt, outlook_attempts_mb = int(row[0]), float(row[1])

        turns_total, turns_expired_claimed, turns_mb = (0, 0, 0.0)
        if _table_exists(con, "world_v2_character_interior_turns"):
            row = con.execute(
                """SELECT COUNT(*),
                          SUM(CASE WHEN state='claimed' AND lease_expires_at IS NOT NULL
                                    AND lease_expires_at < ? THEN 1 ELSE 0 END),
                          COALESCE(SUM(LENGTH(COALESCE(authored_state_json,''))
                                     + LENGTH(COALESCE(terminal_result_json,''))), 0)/1048576.0
                   FROM world_v2_character_interior_turns WHERE world_id=?""",
                ((latest_dt - timedelta(days=7)).isoformat(), primary_world),
            ).fetchone()
            turns_total = int(row[0] or 0)
            turns_expired_claimed = int(row[1] or 0)
            turns_mb = float(row[2] or 0.0)

        storage_warns: list[str] = []
        storage_status = "OK"
        if ckpt_count > 4:
            storage_warns.append(f"replay_state_checkpoints={ckpt_count} ({ckpt_mb:.1f} MB > keep_latest=2)")
        if outlook_attempts_cnt > 180:
            storage_warns.append(f"world_outlook_attempts={outlook_attempts_cnt} ({outlook_attempts_mb:.1f} MB)")
        if turns_expired_claimed > 25:
            storage_warns.append(f"stale_claimed_turns(>7d)={turns_expired_claimed}")
        if wal_mb > 128.0:
            storage_warns.append(f"wal={wal_mb:.1f} MB")
        if projected_365d_gb > 12.0:
            storage_warns.append(f"projected_365d={projected_365d_gb:.2f} GB")
        if projected_365d_gb > 25.0 or wal_mb > 512.0:
            storage_status = "CRIT"
        elif storage_warns:
            storage_status = "WARN"
        add_check(
            "storage_vitality",
            storage_status,
            "; ".join(storage_warns) if storage_warns else f"{db_mb:.0f} MB ({mb_per_day:.1f} MB/d, proj {projected_365d_gb:.2f} GB/yr)",
            {
                "db_mb": round(db_mb, 2),
                "active_mb": round(active_mb, 2),
                "freelist_mb": round(freelist_mb, 2),
                "wal_mb": round(wal_mb, 2),
                "age_days": round(age_days, 1),
                "mb_per_day": round(mb_per_day, 2),
                "projected_365d_gb": round(projected_365d_gb, 2),
                "committed_world_event_refs": len(event_refs),
                "replay_checkpoints": ckpt_count,
                "replay_checkpoints_mb": round(ckpt_mb, 2),
                "outlook_attempts": outlook_attempts_cnt,
                "outlook_attempts_mb": round(outlook_attempts_mb, 2),
                "interior_turns": turns_total,
                "interior_turns_expired_claimed_7d": turns_expired_claimed,
                "interior_turns_mb": round(turns_mb, 2),
            },
        )

        # ------------------------------------------------------------------
        # 2. Life Richness, day_open Cadence & Location Diversity
        # ------------------------------------------------------------------
        occurrences = _load_head_items(con, primary_world, "world_occurrences")
        plans = _load_head_items(con, primary_world, "plans")
        world_places = _load_head_items(con, primary_world, "world_places")

        recent_occ = [
            o for o in occurrences
            if (dt := _parse_iso(o.get("settled_at") or o.get("activated_at"))) is not None
            and dt >= window_start
        ]
        recent_plans = [
            p for p in plans
            if (dt := _parse_iso(p.get("last_transitioned_at") or (p.get("authority_origin") or {}).get("accepted_at"))) is not None
            and dt >= window_start
        ]
        recent_day_open = [
            p for p in recent_plans if str(p.get("plan_id") or "").startswith("plan:day-open")
        ]
        loc_counter = Counter(
            str(o.get("location_ref"))
            for o in recent_occ
            if o.get("location_ref")
        )
        total_loc = sum(loc_counter.values())
        top_loc, top_loc_cnt = (loc_counter.most_common(1)[0] if loc_counter else (None, 0))
        top_loc_share = (top_loc_cnt / total_loc) if total_loc else 0.0

        life_warns: list[str] = []
        if len(recent_occ) == 0:
            life_warns.append(f"0 settled/active occurrences in last {window_days}d")
        if total_loc >= 6 and len(loc_counter) <= 2:
            life_warns.append(f"only {len(loc_counter)} distinct locations in last {window_days}d")
        if total_loc >= 6 and top_loc_share > 0.70:
            life_warns.append(f"top location {top_loc} concentration={top_loc_share:.0%}")
        if age_days >= 14 and len(recent_day_open) == 0:
            life_warns.append(f"0 day_open self-directed plans in last {window_days}d")
        life_status = "CRIT" if len(recent_occ) == 0 and age_days >= 3 else ("WARN" if life_warns else "OK")
        add_check(
            "life_richness",
            life_status,
            "; ".join(life_warns) if life_warns else f"{len(recent_occ)} occurrences, {len(recent_day_open)} day_open plans, {len(loc_counter)} places ({window_days}d)",
            {
                "window_days": window_days,
                "occurrences_total": len(occurrences),
                "occurrences_window": len(recent_occ),
                "plans_window": len(recent_plans),
                "day_open_plans_window": len(recent_day_open),
                "distinct_locations_window": len(loc_counter),
                "top_location_window": top_loc,
                "top_location_share": round(top_loc_share, 3),
                "open_world_places_total": len(world_places),
            },
        )

        # ------------------------------------------------------------------
        # 3. Photo Candidates & Media Pipeline Vitality
        # ------------------------------------------------------------------
        photo_candidates = _load_head_items(con, primary_world, "photo_candidates")
        media_deliveries = _load_head_items(con, primary_world, "media_deliveries")
        media_declined = _load_head_items(con, primary_world, "media_declined_candidate_revisions")
        recent_photo_cands = [
            c for c in photo_candidates
            if (dt := _parse_iso(c.get("ecology_observed_at") or c.get("created_at"))) is not None
            and dt >= window_start
        ]
        recent_media_sel_events = [
            r for r in event_refs
            if str(r.get("event_type") or "") in {
                "MediaSelectionProposalRecorded",
                "MediaOpportunityOpened",
                "MediaPlanCreated",
                "MediaDeliveryRecorded",
            }
            and (dt := _parse_iso(r.get("logical_time"))) is not None
            and dt >= window_start
        ]
        recent_media_turns_failed = 0
        recent_media_turns_total = 0
        if _table_exists(con, "world_v2_character_interior_turns"):
            row = con.execute(
                """SELECT COUNT(*),
                          SUM(CASE WHEN COALESCE(terminal_result_json,'') LIKE '%invalid%'
                                    OR COALESCE(terminal_result_json,'') LIKE '%rejected%' THEN 1 ELSE 0 END)
                   FROM world_v2_character_interior_turns
                   WHERE world_id=? AND purpose='media_selection' AND updated_at >= ?""",
                (primary_world, window_start.isoformat()),
            ).fetchone()
            recent_media_turns_total = int(row[0] or 0)
            recent_media_turns_failed = int(row[1] or 0)

        media_warns: list[str] = []
        if len(recent_photo_cands) >= 15 and len(recent_media_sel_events) == 0:
            media_warns.append(f"{len(recent_photo_cands)} photo candidates but 0 media opportunities/deliveries in {window_days}d")
        if recent_media_turns_total >= 5 and recent_media_turns_failed / max(1, recent_media_turns_total) > 0.5:
            media_warns.append(f"media_selection turn rejection={recent_media_turns_failed}/{recent_media_turns_total}")
        add_check(
            "media_vitality",
            "WARN" if media_warns else "OK",
            "; ".join(media_warns) if media_warns else f"{len(recent_photo_cands)} candidates ({window_days}d), {len(media_deliveries)} deliveries total",
            {
                "photo_candidates_total": len(photo_candidates),
                "photo_candidates_window": len(recent_photo_cands),
                "media_deliveries_total": len(media_deliveries),
                "media_declined_total": len(media_declined),
                "media_pipeline_events_window": len(recent_media_sel_events),
                "media_selection_turns_window": recent_media_turns_total,
            },
        )

        # ------------------------------------------------------------------
        # 4. Outbound Multimodal Expression Mix
        # ------------------------------------------------------------------
        stored_msgs = _load_head_items(con, primary_world, "stored_message_payloads")
        # Map recent expression payload refs via event_refs timestamp
        event_time_by_id = {
            str(r.get("event_id")): _parse_iso(r.get("logical_time"))
            for r in event_refs
            if r.get("event_id")
        }
        modality_counter: Counter[str] = Counter()
        recent_msg_count = 0
        for msg in stored_msgs:
            ev_dt = event_time_by_id.get(str(msg.get("event_ref") or ""))
            if ev_dt is None or ev_dt < window_start:
                continue
            recent_msg_count += 1
            ctype = str(msg.get("content_type") or "text/plain").lower()
            if ctype.startswith("audio/"):
                modality_counter["voice"] += 1
            elif ctype.startswith("image/"):
                modality_counter["image"] += 1
            elif "sticker" in ctype or "meme" in ctype:
                modality_counter["meme_or_sticker"] += 1
            else:
                modality_counter["text"] += 1
        # Also inspect world_v2_expression_payload for non-text modalities if present
        non_text_count = sum(v for k, v in modality_counter.items() if k != "text")
        expr_warns: list[str] = []
        if recent_msg_count >= 25 and non_text_count == 0:
            expr_warns.append(f"{recent_msg_count} outbound messages in {window_days}d are 100% plain text (0 voice/image/meme)")
        add_check(
            "expression_modality",
            "WARN" if expr_warns else "OK",
            "; ".join(expr_warns) if expr_warns else f"{recent_msg_count} outbound beats ({dict(modality_counter)})",
            {
                "outbound_messages_total": len(stored_msgs),
                "outbound_messages_window": recent_msg_count,
                "modality_breakdown_window": dict(modality_counter),
            },
        )

        # ------------------------------------------------------------------
        # 5. Relationship Trajectory & Silence-Spiral Guard
        # ------------------------------------------------------------------
        rel_states = _load_head_items(con, primary_world, "relationship_states")
        rel_adjustments = _load_head_items(con, primary_world, "relationship_adjustments")
        user_rels = [r for r in rel_states if str(r.get("subject_ref") or "").startswith("user:")]
        rel_warns: list[str] = []
        rel_summary_rows: list[dict[str, Any]] = []
        for rel in user_rels:
            vars_map = rel.get("variables") or {}
            zero_axes = [k for k, v in vars_map.items() if isinstance(v, (int, float)) and v <= 0]
            low_axes = [k for k, v in vars_map.items() if isinstance(v, (int, float)) and 0 < v <= 300]
            rel_summary_rows.append(
                {
                    "subject_ref": rel.get("subject_ref"),
                    "stage": rel.get("stage"),
                    "temperature": rel.get("temperature"),
                    "variables": vars_map,
                    "zero_axes": zero_axes,
                    "last_adjusted_at": rel.get("last_adjusted_at"),
                }
            )
            if zero_axes:
                rel_warns.append(f"{rel.get('subject_ref')} hit zero-floor on {zero_axes}")
            elif low_axes and rel.get("stage") not in {"stranger"}:
                rel_warns.append(f"{rel.get('subject_ref')} low axes (<300bp): {low_axes}")

        recent_neg_sum: Counter[str] = Counter()
        for adj in rel_adjustments:
            dt = _parse_iso(adj.get("adjusted_at"))
            if dt is None or dt < window_start:
                continue
            for axis, delta in (adj.get("accepted_deltas") or {}).items():
                if isinstance(delta, (int, float)) and delta < 0:
                    recent_neg_sum[axis] += int(delta)
        severe_drift = {k: v for k, v in recent_neg_sum.items() if v <= -500}
        if severe_drift:
            rel_warns.append(f"severe negative drift in {window_days}d: {severe_drift}")

        # Latest user message age
        msg_obs = _load_head_items(con, primary_world, "message_observations")
        user_obs_times = [
            ev_dt
            for obs in msg_obs
            if str(obs.get("actor") or "").startswith("user:")
            and (ev_dt := event_time_by_id.get(str(obs.get("event_ref") or ""))) is not None
        ]
        hours_since_user = (
            (latest_dt - max(user_obs_times)).total_seconds() / 3600.0
            if user_obs_times
            else None
        )
        add_check(
            "relationship_vitality",
            "WARN" if rel_warns else "OK",
            "; ".join(rel_warns) if rel_warns else f"{len(user_rels)} user rel(s) healthy",
            {
                "user_relationships": rel_summary_rows,
                "recent_negative_deltas_bp": dict(recent_neg_sum),
                "hours_since_last_user_msg": round(hours_since_user, 1) if hours_since_user is not None else None,
            },
        )

        # ------------------------------------------------------------------
        # 6. Social (NPC) Freshness & Open-World Growth
        # ------------------------------------------------------------------
        npcs = _load_head_items(con, primary_world, "npcs")
        active_npcs = [n for n in npcs if n.get("status") == "active"]
        npc_occ_times = [
            dt
            for o in occurrences
            if any(str(p).startswith("npc:") for p in (o.get("participant_refs") or ()))
            and (dt := _parse_iso(o.get("settled_at") or o.get("activated_at"))) is not None
        ]
        days_since_npc_occ = (
            (latest_dt - max(npc_occ_times)).total_seconds() / 86400.0
            if npc_occ_times
            else None
        )
        outlook_revs = 0
        if _table_exists(con, "world_outlook_revisions"):
            outlook_revs = int(
                con.execute(
                    "SELECT COUNT(*) FROM world_outlook_revisions WHERE world_id=?",
                    (primary_world,),
                ).fetchone()[0]
            )
        life_arcs = _load_head_items(con, primary_world, "life_arcs")
        social_warns: list[str] = []
        if days_since_npc_occ is not None and days_since_npc_occ > 14.0:
            social_warns.append(f"last NPC occurrence was {days_since_npc_occ:.1f}d ago")
        if age_days >= 30 and len(world_places) <= 1:
            social_warns.append(f"only {len(world_places)} open-world place after {age_days:.0f}d")
        add_check(
            "social_and_open_world",
            "WARN" if social_warns else "OK",
            "; ".join(social_warns) if social_warns else f"{len(active_npcs)} active NPCs, last NPC {days_since_npc_occ:.1f}d ago, {outlook_revs} outlook revs" if days_since_npc_occ is not None else f"{len(active_npcs)} active NPCs, {outlook_revs} outlook revs",
            {
                "npcs_total": len(npcs),
                "npcs_active": len(active_npcs),
                "days_since_npc_occurrence": round(days_since_npc_occ, 2) if days_since_npc_occ is not None else None,
                "world_places": len(world_places),
                "life_arcs": len(life_arcs),
                "world_outlook_revisions": outlook_revs,
            },
        )

        # ------------------------------------------------------------------
        # 7. External World Perception Diversity & Health
        # ------------------------------------------------------------------
        perc_metrics: dict[str, Any] = {"available": False}
        perc_warns: list[str] = []
        if perception_db_path is not None and perception_db_path.exists():
            pcon = _connect_ro(perception_db_path)
            try:
                perc_metrics["available"] = True
                src_rows = pcon.execute(
                    """SELECT source_id, is_configured, consecutive_failures,
                              accepted_revision_count, last_result
                       FROM external_perception_source_state"""
                ).fetchall()
                configured = [r for r in src_rows if int(r[1] or 0) == 1]
                failing = [r[0] for r in configured if int(r[2] or 0) >= 3]
                rev_counts = Counter(
                    str(r[0])
                    for r in pcon.execute(
                        "SELECT source_id FROM external_signal_revisions"
                    ).fetchall()
                )
                total_revs = sum(rev_counts.values())
                top_src, top_src_cnt = (rev_counts.most_common(1)[0] if rev_counts else (None, 0))
                top_src_share = (top_src_cnt / total_revs) if total_revs else 0.0
                if failing:
                    perc_warns.append(f"failing perception sources (>=3 errs): {failing}")
                if len(configured) == 1:
                    perc_warns.append("only 1 configured external perception source")
                elif total_revs >= 20 and top_src_share > 0.85:
                    perc_warns.append(f"source {top_src} concentration={top_src_share:.0%}")
                perc_metrics.update(
                    {
                        "configured_sources": len(configured),
                        "failing_sources": failing,
                        "revisions_by_source": dict(rev_counts),
                        "top_source_share": round(top_src_share, 3),
                    }
                )
            finally:
                pcon.close()
        add_check(
            "external_perception",
            "WARN" if perc_warns else "OK",
            "; ".join(perc_warns) if perc_warns else (
                f"{perc_metrics.get('configured_sources', 0)} configured sources, healthy"
                if perc_metrics.get("available")
                else "external perception DB not provided"
            ),
            perc_metrics,
        )

        # ------------------------------------------------------------------
        # 8. Ephemeral Appearance, Private Impressions & Model Reliability
        # ------------------------------------------------------------------
        appearances = _load_head_items(con, primary_world, "appearance_states")
        impressions = _load_head_items(con, primary_world, "private_impressions")
        stale_appearances = 0
        for ap in appearances:
            v_from = _parse_iso(ap.get("valid_from"))
            v_until = _parse_iso(ap.get("valid_until"))
            if v_from is not None and v_until is None and (latest_dt - v_from) > timedelta(hours=24):
                stale_appearances += 1

        stale_impressions_60d = 0
        for imp in impressions:
            ts = _parse_iso(imp.get("last_supported") or imp.get("first_seen"))
            if ts is not None and (latest_dt - ts) > timedelta(days=60):
                stale_impressions_60d += 1

        # Recent model failures from latest 500 audits
        recent_audits = con.execute(
            """SELECT item_json FROM world_v2_head_state_items
               WHERE world_id=? AND field='model_result_audits'
               ORDER BY idx DESC LIMIT 400""",
            (primary_world,),
        ).fetchall()
        audit_total = 0
        audit_failed = 0
        for (raw,) in recent_audits:
            try:
                item = json.loads(raw)
            except Exception:
                continue
            audit_total += 1
            if item.get("failure_code"):
                audit_failed += 1
        fail_rate = (audit_failed / audit_total) if audit_total else 0.0

        fresh_warns: list[str] = []
        if stale_appearances > 0:
            fresh_warns.append(f"{stale_appearances} appearance_states without expiry >24h")
        if len(impressions) > 250 and stale_impressions_60d / max(1, len(impressions)) > 0.6:
            fresh_warns.append(f"stale private_impressions(>60d)={stale_impressions_60d}/{len(impressions)}")
        if audit_total >= 50 and fail_rate > 0.15:
            fresh_warns.append(f"recent model failure_rate={fail_rate:.1%} ({audit_failed}/{audit_total})")
        fresh_status = "CRIT" if (audit_total >= 50 and fail_rate > 0.35) else ("WARN" if fresh_warns else "OK")
        add_check(
            "freshness_and_reliability",
            fresh_status,
            "; ".join(fresh_warns) if fresh_warns else f"model_fail_rate={fail_rate:.1%} ({audit_failed}/{audit_total}), {len(impressions)} impressions",
            {
                "appearance_states": len(appearances),
                "stale_appearances_gt_24h": stale_appearances,
                "private_impressions_total": len(impressions),
                "private_impressions_gt_60d": stale_impressions_60d,
                "recent_model_audits_sampled": audit_total,
                "recent_model_failures": audit_failed,
                "recent_model_failure_rate": round(fail_rate, 4),
            },
        )

        statuses = [c["status"] for c in checks]
        overall = "CRIT" if "CRIT" in statuses else ("WARN" if "WARN" in statuses else "OK")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return {
            "overall_status": overall,
            "world_id": primary_world,
            "db_path": str(db_path),
            "logical_time_range": {
                "first": first_dt.isoformat(),
                "latest": latest_dt.isoformat(),
                "age_days": round(age_days, 1),
            },
            "window_days": window_days,
            "scan_ms": round(elapsed_ms, 1),
            "checks": checks,
        }
    finally:
        con.close()


def _format_markdown(report: dict[str, Any]) -> str:
    icon = {"OK": "[OK]", "WARN": "[WARN]", "CRIT": "[CRIT]"}
    lines = [
        f"# World V2 Vitality Doctor — {icon[report['overall_status']]} {report['overall_status']}",
        f"- World: `{report['world_id']}` (`{report['db_path']}`)",
        f"- Span: `{report['logical_time_range']['first']}` -> `{report['logical_time_range']['latest']}` "
        f"(**{report['logical_time_range']['age_days']} days**, window={report['window_days']}d, scan={report['scan_ms']:.0f}ms)",
        "",
        "| Check | Status | Summary |",
        "| :--- | :---: | :--- |",
    ]
    for chk in report["checks"]:
        lines.append(f"| `{chk['name']}` | **{chk['status']}** | {chk['summary']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only World V2 long-horizon vitality doctor")
    parser.add_argument("--db", type=Path, default=Path("data/companion.epoch2.sqlite"))
    parser.add_argument(
        "--perception-db",
        type=Path,
        default=Path("data/external-world-perception.sqlite"),
    )
    parser.add_argument("--world-id", type=str, default=None)
    parser.add_argument("--window-days", type=int, default=14)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    report = run_doctor(
        db_path=args.db,
        perception_db_path=args.perception_db if args.perception_db.exists() else None,
        world_id=args.world_id,
        window_days=args.window_days,
    )
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_markdown(report))
    if report["overall_status"] == "CRIT":
        return 2
    if report["overall_status"] == "WARN":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
