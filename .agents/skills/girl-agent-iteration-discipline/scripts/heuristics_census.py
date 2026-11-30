#!/usr/bin/env python3
"""Count heuristics/complexity budget items in mind_v3 Python sources."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

WALL_CLOCK_RE = re.compile(r"\bnow_shanghai\(\)|datetime\.now\(|\btime\.time\(\)")
THRESHOLD_RE = re.compile(r"(>=|<=|>|<)\s*0\.\d+")
TIME_WINDOW_TD_RE = re.compile(r"timedelta\(\s*(?:days|hours|minutes|seconds)\s*=\s*[\d.]+")
TIME_WINDOW_TS_RE = re.compile(r"total_seconds\(\)\s*(?:<=|>=|<|>)\s*[\d.]+")
CLIP_RE = re.compile(r"\[:\s*\d+\s*\]|_safe_clip_zh\(")
SECTION_RE = re.compile(r"【[^】\n]{2,30}】")

KEYS = ("wall_clock", "thresholds", "time_windows", "clips", "sections")


def repo_root() -> Path:
    out = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
    return Path(out)


def count_text(text: str) -> dict[str, int]:
    return {
        "wall_clock": len(WALL_CLOCK_RE.findall(text)),
        "thresholds": len(THRESHOLD_RE.findall(text)),
        "time_windows": len(TIME_WINDOW_TD_RE.findall(text)) + len(TIME_WINDOW_TS_RE.findall(text)),
        "clips": len(CLIP_RE.findall(text)),
        "sections": len(set(SECTION_RE.findall(text))),
    }


def scan_working_tree(root_dir: Path, repo: Path) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    per_file: dict[str, dict[str, int]] = {}
    totals = {k: 0 for k in KEYS}
    for path in sorted(root_dir.rglob("*.py")):
        rel = path.relative_to(repo).as_posix()
        counts = count_text(path.read_text(encoding="utf-8"))
        per_file[rel] = counts
        for k in KEYS:
            totals[k] += counts[k]
    return per_file, totals


def scan_git_rev(rev: str, rel_root: str, repo: Path) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    listing = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", rev, "--", rel_root],
        text=True,
    )
    per_file: dict[str, dict[str, int]] = {}
    totals = {k: 0 for k in KEYS}
    for line in listing.splitlines():
        rel = line.strip()
        if not rel.endswith(".py"):
            continue
        text = subprocess.check_output(
            ["git", "-C", str(repo), "show", f"{rev}:{rel}"],
            text=True,
        )
        counts = count_text(text)
        per_file[rel] = counts
        for k in KEYS:
            totals[k] += counts[k]
    return per_file, totals


def fmt_delta(val: int) -> str:
    return f"+{val}" if val > 0 else str(val)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Census of wall-clock calls, thresholds, time windows, clips, and prompt sections."
    )
    parser.add_argument(
        "--root",
        default="src/companion_daemon/mind_v3",
        help="Path relative to repository root (default: src/companion_daemon/mind_v3).",
    )
    parser.add_argument("--base", default=None, help="Optional git revision to diff totals against.")
    parser.add_argument("--json", action="store_true", help="Output JSON.")
    args = parser.parse_args()

    repo = repo_root()
    rel_root = args.root.strip("/")
    root_dir = repo / rel_root
    if not root_dir.is_dir():
        parser.error(f"Directory not found: {root_dir}")

    cur_files, cur_totals = scan_working_tree(root_dir, repo)
    payload: dict[str, object] = {
        "root": rel_root,
        "files": cur_files,
        "totals": cur_totals,
    }

    base_totals: dict[str, int] | None = None
    delta: dict[str, int] | None = None
    if args.base:
        _, base_totals = scan_git_rev(args.base, rel_root, repo)
        delta = {k: cur_totals[k] - base_totals[k] for k in KEYS}
        payload["base_rev"] = args.base
        payload["base_totals"] = base_totals
        payload["delta"] = delta

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    header = f"{'file':<52} " + " ".join(f"{k:>12}" for k in KEYS)
    print(header)
    print("-" * len(header))
    for rel, counts in cur_files.items():
        short = rel[len(rel_root) + 1 :] if rel.startswith(rel_root + "/") else rel
        print(f"{short:<52} " + " ".join(f"{counts[k]:>12}" for k in KEYS))
    print("-" * len(header))
    print(f"{'TOTAL (current)':<52} " + " ".join(f"{cur_totals[k]:>12}" for k in KEYS))
    if base_totals is not None and delta is not None:
        print(f"{f'TOTAL ({args.base})':<52} " + " ".join(f"{base_totals[k]:>12}" for k in KEYS))
        print(f"{'DELTA':<52} " + " ".join(f"{fmt_delta(delta[k]):>12}" for k in KEYS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
