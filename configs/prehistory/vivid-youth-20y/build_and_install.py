#!/usr/bin/env python3
"""Reproducible 20-year vivid prehistory compiler & autobiographical trace builder.

Usage:
  PYTHONPATH=src .venv/bin/python configs/prehistory/vivid-youth-20y/build_and_install.py \
      --source-db data/companion.epoch2.sqlite \
      --out-dir /tmp/vivid20y-pkg

To also install the compiled archive + active memory_candidates into a SQLite DB:
  PYTHONPATH=src .venv/bin/python configs/prehistory/vivid-youth-20y/build_and_install.py \
      --source-db data/companion.epoch2.sqlite \
      --install-db /tmp/test_vivid20y.sqlite \
      --out-dir /tmp/vivid20y-pkg
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from companion_daemon.world_v2.character_prehistory import (
    CompiledPrehistoryArchive,
    HistoricalEntity,
    PrehistoryArchiveDocument,
    PrehistoryRecord,
    digest,
)
from companion_daemon.world_v2.character_prehistory_runtime import PrehistoryArchiveRuntime
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.native_story import (
    NativeLegacyLink,
    NativeStoryBlock,
    NativeStoryLine,
    NativeStoryLink,
    NativeStoryScene,
    NativeStorySource,
    compile_native_story,
)
from companion_daemon.world_v2.prehistory_authoring import PrehistoryAuthoringBrief
from companion_daemon.world_v2.story_episode import StoryEpisode

PACKAGE_DIR = Path(__file__).resolve().parent
AUTHORING_DIR = PACKAGE_DIR / "authoring"
ENTITIES_PATH = PACKAGE_DIR / "entities.json"
EXISTING_TRACES_PATH = PACKAGE_DIR / "existing_traces.json"
TAXONOMY_PATH = PACKAGE_DIR / "taxonomy.json"
CAUSAL_ARCS_PATH = PACKAGE_DIR / "causal_arcs.json"
STANDALONE_TRACES_PATH = PACKAGE_DIR / "standalone_traces.json"
DEFAULT_TRACES_OUT_PATH = PACKAGE_DIR / "autobiographical_traces.json"

DEFAULT_WORLD_ID = "world:companion-v2:qq-c2c:geoff"
DEFAULT_ACTOR_REF = "agent:companion"
DEFAULT_ARCHIVE_ID = "prehistory-archive:celia-vivid-youth-20261117"
DEFAULT_AUTHORED_AT = "2026-11-17T14:00:00Z"
DEFAULT_KNOWLEDGE_CUTOFF = "2026-07-31T23:59:59+08:00"
DEFAULT_BORN_AT = "2005-04-12T00:00:00+08:00"


@dataclass(frozen=True)
class VolumeSpec:
    archive_id: str
    source_id: str
    title: str
    filenames: tuple[str, ...]


VOLUMES: tuple[VolumeSpec, ...] = (
    VolumeSpec(
        archive_id="prehistory-archive:celia-vivid-youth-20261117",
        source_id="celia-vivid-youth-20y",
        title="沈知栀二十年鲜活成长前史与校园生活实录（2005—2026）",
        filenames=(
            "2005-2016_childhood.md",
            "2017-2020_middle_school.md",
            "2020-2024_high_school.md",
            "2024-2026_university.md",
        ),
    ),
    VolumeSpec(
        archive_id="prehistory-archive:celia-vivid-panorama-20261117",
        source_id="celia-vivid-panorama-20y",
        title="沈知栀二十年全维度全景成长记忆补完卷（2005—2026）",
        filenames=(
            "2005-2016_childhood_panorama.md",
            "2017-2020_middle_school_panorama.md",
            "2020-2024_high_school_panorama.md",
            "2024-2026_university_panorama.md",
        ),
    ),
    VolumeSpec(
        archive_id="prehistory-archive:celia-vivid-causal-arcs-20261117",
        source_id="celia-vivid-causal-20y",
        title="沈知栀二十年跨年因果长线收束与故事弧（2026年7月下旬）",
        filenames=("2026_causal_arcs.md",),
    ),
)

ERA_ORDER = (
    ("childhood", "2005—2016 童年、嘉兴老街与父母书店"),
    ("middle_school", "2017—2020 初中同桌漫画、尴尬糗事与中考"),
    ("high_school", "2020—2024 高中《五三》摸鱼、校园八卦、乌龙与备考"),
    ("university", "2024—2026.07 华师大中文系、社团与沪嘉日常"),
)

FILENAME_TO_ERA = {
    "2005-2016_childhood.md": "childhood",
    "2005-2016_childhood_panorama.md": "childhood",
    "2017-2020_middle_school.md": "middle_school",
    "2017-2020_middle_school_panorama.md": "middle_school",
    "2020-2024_high_school.md": "high_school",
    "2020-2024_high_school_panorama.md": "high_school",
    "2024-2026_university.md": "university",
    "2024-2026_university_panorama.md": "university",
    "2026_causal_arcs.md": "university",
}

_FIELD_RE = re.compile(r"^-\s*([a-z_]+)\s*:\s*(.+)$")


@dataclass(frozen=True)
class AuthoredEpisode:
    era: str
    key: str
    dimension: str
    line_id: str
    line_title: str
    occurred_from: datetime
    occurred_until: datetime
    people: tuple[str, ...]
    trace: str
    scene: str
    think: str | None


def parse_authoring_markdown(path: Path, *, era: str) -> list[AuthoredEpisode]:
    """Parse structured `## <scene_key>` episodes from one authoring markdown file."""
    episodes: list[AuthoredEpisode] = []
    current_key: str | None = None
    fields: dict[str, str] = {}

    def flush() -> None:
        nonlocal current_key, fields
        if current_key is None:
            return
        line_raw = fields.get("line", "")
        if "|" not in line_raw:
            raise ValueError(f"{path.name}:{current_key}: invalid line field {line_raw!r}")
        line_id, line_title = (part.strip() for part in line_raw.split("|", 1))
        dimension = fields.get("dimension", "").strip()
        if not dimension:
            raise ValueError(f"{path.name}:{current_key}: missing dimension field")
        occurred_from = datetime.fromisoformat(fields["occurred_from"])
        occurred_until = datetime.fromisoformat(fields["occurred_until"])
        if occurred_from >= occurred_until:
            raise ValueError(f"{path.name}:{current_key}: occurred_from must be < occurred_until")
        people = tuple(p.strip() for p in fields["people"].split(",") if p.strip())
        if "celia-self" not in people:
            raise ValueError(f"{path.name}:{current_key}: must include celia-self in people")
        trace = fields["trace"].strip()
        scene = fields["scene"].strip()
        think = fields.get("think", "").strip() or None
        if not (25 <= len(trace) <= 115):
            raise ValueError(f"{path.name}:{current_key}: unexpected trace length {len(trace)}: {trace}")
        if not scene:
            raise ValueError(f"{path.name}:{current_key}: empty scene")
        episodes.append(
            AuthoredEpisode(
                era=era,
                key=current_key,
                dimension=dimension,
                line_id=line_id,
                line_title=line_title,
                occurred_from=occurred_from,
                occurred_until=occurred_until,
                people=people,
                trace=trace,
                scene=scene,
                think=think,
            )
        )
        current_key = None
        fields = {}

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("# ") and current_key is None:
            continue
        if line.startswith("## "):
            flush()
            current_key = line[3:].strip()
            if not re.fullmatch(r"[a-z0-9_]+", current_key):
                raise ValueError(f"{path.name}: invalid episode key {current_key!r}")
            continue
        if current_key is not None:
            match = _FIELD_RE.match(line)
            if match:
                fields[match.group(1)] = match.group(2).strip()
            elif line:
                raise ValueError(f"{path.name}:{current_key}: unexpected line {line!r}")

    flush()
    return episodes


def load_volume_episodes(authoring_dir: Path, filenames: tuple[str, ...]) -> list[AuthoredEpisode]:
    """Load and validate authoring markdown files for one archive volume."""
    episodes: list[AuthoredEpisode] = []
    seen_keys: set[str] = set()
    for name in filenames:
        path = authoring_dir / name
        era = FILENAME_TO_ERA.get(path.name)
        if era is None:
            raise ValueError(f"unmapped authoring markdown filename: {path.name}")
        for ep in parse_authoring_markdown(path, era=era):
            if ep.key in seen_keys:
                raise ValueError(f"duplicate episode key {ep.key}")
            seen_keys.add(ep.key)
            episodes.append(ep)
    if not episodes:
        raise ValueError(f"no episodes loaded for {filenames}")
    return episodes


def validate_panorama_coverage(
    *,
    all_episodes: list[AuthoredEpisode],
    existing_traces_raw: list[dict],
    taxonomy: dict,
) -> dict[str, int]:
    """Enforce 9-dimension coverage minimums and total trace budget from taxonomy.json."""
    dimensions_spec = taxonomy["dimensions"]
    counts: dict[str, int] = {dim: 0 for dim in dimensions_spec}
    for ep in all_episodes:
        if ep.dimension not in dimensions_spec:
            raise ValueError(f"episode {ep.key} has unknown dimension {ep.dimension!r}")
        counts[ep.dimension] += 1

    shortfalls = [
        f"{dim} ({counts[dim]} < {spec['min_episodes']})"
        for dim, spec in dimensions_spec.items()
        if counts[dim] < spec["min_episodes"]
    ]
    if shortfalls:
        raise ValueError("taxonomy coverage shortfall: " + ", ".join(shortfalls))

    min_authored = int(taxonomy["min_total_authored_episodes"])
    if len(all_episodes) < min_authored:
        raise ValueError(f"authored episodes {len(all_episodes)} < {min_authored}")

    seen_existing: set[str] = set()
    for item in existing_traces_raw:
        rid = item["record_id"]
        if rid in seen_existing:
            raise ValueError(f"duplicate existing trace record_id: {rid}")
        seen_existing.add(rid)

    total_traces = len(all_episodes) + len(existing_traces_raw)
    min_traces = int(taxonomy["min_total_traces"])
    if total_traces < min_traces:
        raise ValueError(f"total traces {total_traces} < {min_traces}")

    return counts


def _read_sqlite_authority(db_path: Path, *, world_id: str, actor_ref: str) -> tuple[dict, list[dict], tuple[PrehistoryArchiveDocument, ...]]:
    """Read WorldStarted, BiographicalTimelineConfigured, and accepted archives directly from SQLite."""
    conn = sqlite3.connect(str(db_path))
    try:
        early_rows = conn.execute(
            "SELECT ledger_sequence, event_hash, event_json FROM world_v2_events "
            "WHERE world_id = ? AND ledger_sequence <= 50 ORDER BY ledger_sequence",
            (world_id,),
        ).fetchall()
        world_started: dict | None = None
        bio_chronology: list[dict] = []
        for _, row_event_hash, raw_event in early_rows:
            ev = json.loads(raw_event)
            etype = ev.get("event_type")
            if etype == "WorldStarted":
                ev["event_hash"] = row_event_hash
                world_started = ev
            elif etype == "BiographicalTimelineConfigured":
                bio_chronology.append(
                    {
                        "event_ref": ev["event_id"],
                        "payload": json.loads(ev["payload_json"]),
                        "payload_hash": ev["payload_hash"],
                    }
                )
        if world_started is None or not bio_chronology:
            raise RuntimeError(f"missing WorldStarted or BiographicalTimelineConfigured in {db_path}")

        archive_rows = conn.execute(
            "SELECT item_json FROM world_v2_head_state_items "
            "WHERE world_id = ? AND field = 'prehistory_archives' ORDER BY idx",
            (world_id,),
        ).fetchall()
        record_rows = conn.execute(
            "SELECT item_json FROM world_v2_head_state_items "
            "WHERE world_id = ? AND field = 'prehistory_records' ORDER BY idx",
            (world_id,),
        ).fetchall()
    finally:
        conn.close()

    records_by_archive: dict[str, list[PrehistoryRecord]] = {}
    for (raw_rec,) in record_rows:
        item = json.loads(raw_rec)
        if item.get("actor_ref") != actor_ref:
            continue
        records_by_archive.setdefault(item["archive_id"], []).append(
            PrehistoryRecord.model_validate_json(json.dumps(item["record"]))
        )

    accepted_docs: list[PrehistoryArchiveDocument] = []
    for (raw_arch,) in archive_rows:
        arch = json.loads(raw_arch)
        manifest = arch["manifest"]
        if manifest.get("actor_ref") != actor_ref:
            continue
        archive_id = manifest["archive_id"]
        contract = (
            "character-prehistory-archive.3"
            if manifest.get("import_context") is not None
            else ("character-prehistory-archive.2" if arch.get("compilation") is not None else "character-prehistory-archive.1")
        )
        doc = PrehistoryArchiveDocument.model_validate_json(
            json.dumps(
                {
                    "contract": contract,
                    "archive_id": archive_id,
                    "world_id": manifest["world_id"],
                    "actor_ref": manifest["actor_ref"],
                    "source_artifact_ref": manifest["source_artifact_ref"],
                    "import_context": manifest.get("import_context"),
                    "episodes": manifest.get("episodes") or [],
                    "entities": manifest["entities"],
                    "records": [
                        r.model_dump(mode="json")
                        for r in sorted(
                            records_by_archive.get(archive_id, ()),
                            key=lambda r: r.record_id,
                        )
                    ],
                },
                ensure_ascii=False,
            )
        )
        expected_hash = digest(manifest)
        actual_hash = digest(doc.manifest())
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"reconstructed manifest mismatch for {archive_id}: {actual_hash} != {expected_hash}"
            )
        accepted_docs.append(doc)

    return world_started, bio_chronology, tuple(accepted_docs)


def build_brief(
    *,
    world_started: dict,
    bio_chronology: list[dict],
    accepted_archives: tuple[PrehistoryArchiveDocument, ...],
    authored_at: datetime,
    world_id: str,
    actor_ref: str,
    entities: tuple[HistoricalEntity, ...],
) -> PrehistoryAuthoringBrief:
    """Build PrehistoryAuthoringBrief pinned to live DB world_started and chronology."""
    profile_payload = {
        "name": "沈知栀",
        "birth_date": "2005-04-12",
        "hometown": "浙江嘉兴",
        "college": "华东师范大学 汉语言文学",
        "accepted_biographical_chronology": bio_chronology,
        "entities": [e.model_dump(mode="json") for e in entities],
    }
    return PrehistoryAuthoringBrief(
        world_id=world_id,
        actor_ref=actor_ref,
        world_started_at=datetime.fromisoformat(world_started["logical_time"]),
        world_start_event_ref=world_started["event_id"],
        world_start_event_hash=world_started["event_hash"],
        world_start_payload_hash=world_started["payload_hash"],
        born_at=datetime.fromisoformat(DEFAULT_BORN_AT),
        created_at=authored_at,
        author_ref="agent:vivid-youth-20y-builder",
        draft_source_ref="configs/prehistory/vivid-youth-20y/authoring",
        profile_source_ref="configs/character.yaml",
        profile_sha256=digest(profile_payload),
        profile=profile_payload,
        accepted_archives=accepted_archives,
    )


def compile_vivid_archive(
    *,
    episodes: list[AuthoredEpisode],
    entities: tuple[HistoricalEntity, ...],
    brief: PrehistoryAuthoringBrief,
    authored_at: datetime,
    knowledge_cutoff: datetime,
    archive_id: str,
    source_id: str,
    title: str,
    actor_ref: str,
    story_episodes: tuple[StoryEpisode, ...] = (),
    legacy_links: tuple[NativeLegacyLink, ...] = (),
) -> CompiledPrehistoryArchive:
    """Compile authored markdown episodes into a CompiledPrehistoryArchive."""
    entity_refs = {e.entity_ref for e in entities}
    lines_map: dict[str, str] = {}
    scenes: list[NativeStoryScene] = []
    links: list[NativeStoryLink] = []

    for ep in episodes:
        lines_map[ep.line_id] = ep.line_title
        participant_refs = tuple(f"history:person:{pid}" for pid in ep.people)
        missing = set(participant_refs) - entity_refs
        if missing:
            raise ValueError(f"episode {ep.key} references undeclared entities: {sorted(missing)}")

        event_block_id = f"{ep.key}_event"
        blocks: list[NativeStoryBlock] = [
            NativeStoryBlock(
                block_id=event_block_id,
                kind="event",
                text=ep.scene,
                knowledge="experienced",
                privacy_class="personal",
            )
        ]
        if ep.think:
            think_block_id = f"{ep.key}_think"
            blocks.append(
                NativeStoryBlock(
                    block_id=think_block_id,
                    kind="historical_interpretation",
                    subject_actor_ref=actor_ref,
                    text=ep.think,
                    knowledge="self_reflection",
                    privacy_class="personal",
                )
            )
            links.append(
                NativeStoryLink(
                    left_block_id=event_block_id,
                    right_block_id=think_block_id,
                    relation_kind="explicit_callback",
                    bridge_source_quote=ep.think,
                )
            )

        scenes.append(
            NativeStoryScene(
                event_ref=f"event:vivid20y:{ep.key}",
                title=ep.key.replace("_", " "),
                occurred_from=ep.occurred_from,
                occurred_until=ep.occurred_until,
                line_refs=(ep.line_id,),
                participant_refs=participant_refs,
                blocks=tuple(blocks),
            )
        )

    source = NativeStorySource(
        contract="native-story-source.2",
        episodes=story_episodes,
        source_id=source_id,
        title=title,
        authored_at=authored_at,
        author_ref="agent:vivid-youth-20y-authoring",
        actor_ref=actor_ref,
        knowledge_cutoff=knowledge_cutoff,
        entities=entities,
        storylines=tuple(
            NativeStoryLine(line_id=lid, title=title)
            for lid, title in sorted(lines_map.items())
        ),
        scenes=tuple(scenes),
        links=tuple(links),
        legacy_links=legacy_links,
        open_questions=(),
    )
    return compile_native_story(source, brief=brief, archive_id=archive_id)


def build_traces_payload(
    *,
    existing_traces_raw: list[dict],
    volume_episodes: list[tuple[VolumeSpec, list[AuthoredEpisode]]],
    record_occurred_from: dict[str, datetime],
    dimension_counts: dict[str, int],
    causal_arcs: list[dict],
    standalone_overrides: dict[str, str],
) -> dict:
    """Assemble the chronologically ordered + causal-arc-organized Resolution-1 traces payload."""
    by_era: dict[str, list[tuple[float, str, dict[str, str]]]] = {era: [] for era, _ in ERA_ORDER}

    for item in existing_traces_raw:
        era = item["era"]
        if era not in by_era:
            raise ValueError(f"unknown era {era!r} in existing_traces.json")
        rid = item["record_id"]
        dt = record_occurred_from.get(rid)
        if dt is None:
            raise ValueError(f"existing_traces.json references missing DB record: {rid}")
        by_era[era].append(
            (
                dt.timestamp(),
                rid,
                {"record_id": rid, "trace": item["trace"].strip()},
            )
        )

    for vol, episodes in volume_episodes:
        for ep in episodes:
            record_id = f"prehistory-record:{vol.source_id}.{ep.key}_event"
            by_era[ep.era].append(
                (
                    ep.occurred_from.timestamp(),
                    record_id,
                    {"record_id": record_id, "trace": ep.trace},
                )
            )

    arc_covered_ids: set[str] = {
        rid
        for arc in causal_arcs
        for rid in (*arc["member_record_ids"], arc["capstone_record_id"])
    }

    sections = []
    standalone_sections = []
    total_traces = 0
    total_trace_chars = 0
    for era, title in ERA_ORDER:
        sorted_entries = sorted(by_era[era], key=lambda row: (row[0], row[1]))
        items = [row[2] for row in sorted_entries]
        total_traces += len(items)
        total_trace_chars += sum(len(x["trace"]) for x in items)
        sections.append({"era": era, "title": title, "traces": items})
        standalone_items = [
            {
                "record_id": x["record_id"],
                "trace": standalone_overrides.get(x["record_id"], x["trace"]),
            }
            for x in items
            if x["record_id"] not in arc_covered_ids
        ]
        if standalone_items:
            standalone_sections.append(
                {"era": era, "title": title, "traces": standalone_items}
            )

    formatted_arcs = [
        {
            "arc_id": arc["arc_id"],
            "title": arc["title"],
            "capstone_record_id": arc["capstone_record_id"],
            "member_record_ids": arc["member_record_ids"],
            "narrative_1p": arc["narrative_1p"].strip(),
        }
        for arc in causal_arcs
    ]

    return {
        "schema": "autobiographical-traces.2",
        "companion_name": "沈知栀",
        "archive_ids": [vol.archive_id for vol, _ in volume_episodes],
        "dimension_counts": dimension_counts,
        "total_traces": total_traces,
        "total_trace_chars": total_trace_chars,
        "causal_arcs": formatted_arcs,
        "standalone_sections": standalone_sections,
        "sections": sections,
    }


def install_into_sqlite(
    *,
    db_path: Path,
    archive: CompiledPrehistoryArchive,
    world_id: str,
    actor_ref: str,
    created_at: datetime,
) -> dict:
    """Install the compiled archive into SQLiteWorldLedger and initialize active memory_candidates."""
    ledger = SQLiteWorldLedger(path=db_path, world_id=world_id)
    runtime = PrehistoryArchiveRuntime(ledger=ledger, owner_actor_ref=actor_ref)
    result = runtime.install_compiled(archive, created_at=created_at, memory_mode="direct")
    return {
        "installed_records": len(result.records),
        "memory_initialization": result.memory_initialization,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build & optionally install 20-year vivid panorama prehistory.")
    parser.add_argument("--source-db", type=Path, default=REPO_ROOT / "data" / "companion.epoch2.sqlite")
    parser.add_argument("--install-db", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--traces-out", type=Path, default=DEFAULT_TRACES_OUT_PATH)
    parser.add_argument("--world-id", default=DEFAULT_WORLD_ID)
    parser.add_argument("--actor-ref", default=DEFAULT_ACTOR_REF)
    args = parser.parse_args()

    authored_at = datetime.fromisoformat(DEFAULT_AUTHORED_AT.replace("Z", "+00:00"))
    knowledge_cutoff = datetime.fromisoformat(DEFAULT_KNOWLEDGE_CUTOFF)

    entities = tuple(
        HistoricalEntity.model_validate_json(json.dumps(item, ensure_ascii=False))
        for item in json.loads(ENTITIES_PATH.read_text(encoding="utf-8"))
    )
    existing_traces_raw = json.loads(EXISTING_TRACES_PATH.read_text(encoding="utf-8"))
    taxonomy = json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
    causal_arcs: list[dict] = (
        json.loads(CAUSAL_ARCS_PATH.read_text(encoding="utf-8"))
        if CAUSAL_ARCS_PATH.is_file()
        else []
    )
    standalone_overrides: dict[str, str] = (
        json.loads(STANDALONE_TRACES_PATH.read_text(encoding="utf-8"))
        if STANDALONE_TRACES_PATH.is_file()
        else {}
    )

    volume_episodes: list[tuple[VolumeSpec, list[AuthoredEpisode]]] = []
    all_episodes: list[AuthoredEpisode] = []
    seen_keys: set[str] = set()
    for vol in VOLUMES:
        eps = load_volume_episodes(AUTHORING_DIR, vol.filenames)
        for ep in eps:
            if ep.key in seen_keys:
                raise ValueError(f"duplicate episode key across volumes: {ep.key}")
            seen_keys.add(ep.key)
            all_episodes.append(ep)
        volume_episodes.append((vol, eps))

    dimension_counts = validate_panorama_coverage(
        all_episodes=all_episodes,
        existing_traces_raw=existing_traces_raw,
        taxonomy=taxonomy,
    )

    world_started, bio_chronology, accepted_archives = _read_sqlite_authority(
        args.source_db, world_id=args.world_id, actor_ref=args.actor_ref
    )
    accepted_by_id = {doc.archive_id: doc for doc in accepted_archives}
    record_occurred_from = {
        rec.record_id: rec.occurred_from
        for doc in accepted_archives
        for rec in doc.records
    }

    traces_payload = build_traces_payload(
        existing_traces_raw=existing_traces_raw,
        volume_episodes=volume_episodes,
        record_occurred_from=record_occurred_from,
        dimension_counts=dimension_counts,
        causal_arcs=causal_arcs,
        standalone_overrides=standalone_overrides,
    )

    if args.traces_out is not None:
        args.traces_out.parent.mkdir(parents=True, exist_ok=True)
        args.traces_out.write_text(
            json.dumps(traces_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    volume_summaries: list[dict[str, object]] = []
    volume_archive_ids = {vol.archive_id for vol in VOLUMES}
    rolling_accepted = [doc for doc in accepted_archives if doc.archive_id not in volume_archive_ids]
    arcs_by_capstone = {arc["capstone_key"]: arc for arc in causal_arcs}

    for idx, (vol, eps) in enumerate(volume_episodes):
        if args.install_db is not None and vol.archive_id not in accepted_by_id:
            _, _, live_accepted = _read_sqlite_authority(
                args.install_db, world_id=args.world_id, actor_ref=args.actor_ref
            )
            brief_archives = live_accepted
        else:
            brief_archives = tuple(rolling_accepted)

        vol_arcs = [arcs_by_capstone[ep.key] for ep in eps if ep.key in arcs_by_capstone]
        story_episodes = tuple(
            StoryEpisode(
                episode_ref=arc["arc_id"],
                title=arc["title"],
                revision=1,
                predecessor_hash=None,
                record_refs=tuple([*arc["member_record_ids"], arc["capstone_record_id"]]),
            )
            for arc in vol_arcs
        )
        legacy_links = tuple(
            NativeLegacyLink(
                new_block_id=f"{arc['capstone_key']}_event",
                prior_record_id=rid,
                relation_kind="episode_followup",
                old_is_left=True,
            )
            for arc in vol_arcs
            for rid in arc["member_record_ids"]
        )

        brief = build_brief(
            world_started=world_started,
            bio_chronology=bio_chronology,
            accepted_archives=brief_archives,
            authored_at=authored_at,
            world_id=args.world_id,
            actor_ref=args.actor_ref,
            entities=entities,
        )
        archive = compile_vivid_archive(
            episodes=eps,
            entities=entities,
            brief=brief,
            authored_at=authored_at,
            knowledge_cutoff=knowledge_cutoff,
            archive_id=vol.archive_id,
            source_id=vol.source_id,
            title=vol.title,
            actor_ref=args.actor_ref,
            story_episodes=story_episodes,
            legacy_links=legacy_links,
        )
        manifest_hash = digest(archive.document.manifest())

        existing_doc = accepted_by_id.get(vol.archive_id)
        if existing_doc is not None:
            existing_hash = digest(existing_doc.manifest())
            if manifest_hash != existing_hash:
                raise RuntimeError(
                    f"already-installed volume {vol.archive_id} manifest drifted: "
                    f"{manifest_hash} != {existing_hash}"
                )
            rolling_accepted.append(existing_doc)
            vol_status = "already_installed_verified"
        else:
            rolling_accepted.append(archive.document)
            vol_status = "compiled_pending_install"

        if args.out_dir is not None:
            vol_dir = args.out_dir / f"volume_{idx + 1}_{vol.source_id}"
            vol_dir.mkdir(parents=True, exist_ok=True)
            (vol_dir / "compiled_archive.json").write_text(
                archive.model_dump_json(indent=2), encoding="utf-8"
            )
            (vol_dir / "authoring_brief.json").write_text(
                brief.model_dump_json(indent=2), encoding="utf-8"
            )

        vol_report: dict[str, object] = {
            "archive_id": vol.archive_id,
            "source_id": vol.source_id,
            "authored_episodes": len(eps),
            "compiled_records": len(archive.document.records),
            "manifest_hash": manifest_hash,
            "status": vol_status,
        }

        if args.install_db is not None and existing_doc is None:
            install_report = install_into_sqlite(
                db_path=args.install_db,
                archive=archive,
                world_id=args.world_id,
                actor_ref=args.actor_ref,
                created_at=authored_at,
            )
            vol_report["status"] = "installed"
            vol_report["installation"] = install_report
            _, _, refreshed_accepted = _read_sqlite_authority(
                args.install_db, world_id=args.world_id, actor_ref=args.actor_ref
            )
            accepted_by_id = {doc.archive_id: doc for doc in refreshed_accepted}

        volume_summaries.append(vol_report)

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / "autobiographical_traces.json").write_text(
            json.dumps(traces_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    summary = {
        "volumes": volume_summaries,
        "dimension_counts": dimension_counts,
        "total_authored_episodes": len(all_episodes),
        "total_traces": traces_payload["total_traces"],
        "total_trace_chars": traces_payload["total_trace_chars"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
