#!/usr/bin/env python3
"""Create a randomized blind pairwise A/B evaluation pack (`blind_pack.md` + `key.json`).

Pairs samples of the same scenario across two runs (without exposing any model/version
labels) for pure 3-ruler blind auditing per `girl-agent-research-and-eval` §4.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.eval._common import BLIND_DIR, ParsedSample, parse_dialogue_markdown  # noqa: E402


def _resolve_dialogue_file(path: Path) -> Path:
    if path.is_dir():
        dlg = path / "dialogue_only.md"
        if not dlg.is_file():
            raise FileNotFoundError(f"Expected dialogue_only.md inside {path}")
        return dlg
    if not path.is_file():
        raise FileNotFoundError(f"Dialogue file not found: {path}")
    return path


def create_blind_pack(
    *,
    run_a: Path,
    run_b: Path,
    out_dir: Path,
    seed: int | None = None,
    label_a: str = "",
    label_b: str = "",
    shuffle_pairs: bool = True,
) -> dict[str, Any]:
    dlg_a_path = _resolve_dialogue_file(run_a)
    dlg_b_path = _resolve_dialogue_file(run_b)

    samples_a = parse_dialogue_markdown(dlg_a_path.read_text(encoding="utf-8"))
    samples_b = parse_dialogue_markdown(dlg_b_path.read_text(encoding="utf-8"))

    by_scen_a: dict[str, list[ParsedSample]] = {}
    by_scen_b: dict[str, list[ParsedSample]] = {}
    for s in samples_a:
        by_scen_a.setdefault(s.scenario_id, []).append(s)
    for s in samples_b:
        by_scen_b.setdefault(s.scenario_id, []).append(s)

    eff_seed = int(time.time()) if seed is None else int(seed)
    rng = random.Random(eff_seed)

    common_scenarios = [sid for sid in by_scen_a if sid in by_scen_b]
    if not common_scenarios:
        raise ValueError("No overlapping scenarios found between run_a and run_b.")

    raw_pairs: list[tuple[str, ParsedSample, ParsedSample]] = []
    for sid in common_scenarios:
        list_a = sorted(by_scen_a[sid], key=lambda x: x.sample_idx)
        list_b = sorted(by_scen_b[sid], key=lambda x: x.sample_idx)
        n = min(len(list_a), len(list_b))
        # Randomly permute run_b samples before pairing with run_a samples of the same scenario
        b_pool = list(list_b[:n])
        rng.shuffle(b_pool)
        for sa, sb in zip(list_a[:n], b_pool):
            raw_pairs.append((sid, sa, sb))

    if shuffle_pairs:
        rng.shuffle(raw_pairs)

    name_a = label_a.strip() or run_a.name
    name_b = label_b.strip() or run_b.name

    key_entries: list[dict[str, Any]] = []
    md_lines: list[str] = [
        "# 盲审成对比较包（Blind Pairwise A/B Pack）",
        "",
        "请仅依据**原始未剪辑对话原稿**，从以下三把尺子整体判断每一对中更像真实人类的版本：",
        "1. **心理学真实度**：情绪因果是否成立、是否有真实的克制/犹豫/自尊/信息差；",
        "2. **故事性与长程弧光**：回应是否推进或承接了情境，而非原地机械复读；",
        "3. **文学性与去语言恐怖谷**：是否像一个真实的 21 岁女生在手机 QQ 里的自然语感（有留白、零咨询师腔）。",
        "",
        "> 严禁根据触发了多少功能/表情/字数多寡做清单打卡式裁决。",
        "",
        "裁决记录格式（保存为文本或 JSON 后传给 `scripts/eval/score_blind.py`）：",
        "```text",
    ]

    pair_blocks: list[str] = []
    for idx, (sid, sa, sb) in enumerate(raw_pairs, start=1):
        pair_id = f"P{idx:02d}"
        a_on_left = rng.choice((True, False))
        left = sa if a_on_left else sb
        right = sb if a_on_left else sa
        left_arm = "run_a" if a_on_left else "run_b"
        right_arm = "run_b" if a_on_left else "run_a"

        key_entries.append(
            {
                "pair_id": pair_id,
                "scenario_id": sid,
                "A_arm": left_arm,
                "B_arm": right_arm,
                "A_label": name_a if left_arm == "run_a" else name_b,
                "B_label": name_a if right_arm == "run_a" else name_b,
                "A_sample_idx": left.sample_idx,
                "B_sample_idx": right.sample_idx,
            }
        )
        md_lines.append(f"{pair_id}: A  # 可填 A / B / 平")
        pair_blocks.append(
            "\n".join(
                [
                    f"## {pair_id} — `{sid}`",
                    "",
                    "### Version A",
                    "",
                    left.raw_markdown.strip(),
                    "",
                    "### Version B",
                    "",
                    right.raw_markdown.strip(),
                    "",
                    "---",
                ]
            )
        )

    md_lines.append("```")
    md_lines.append("")
    md_lines.append("---")
    md_lines.append("")
    md_lines.extend(pair_blocks)

    out_dir.mkdir(parents=True, exist_ok=True)
    pack_path = out_dir / "blind_pack.md"
    key_path = out_dir / "key.json"
    pack_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    key_payload = {
        "seed": eff_seed,
        "run_a": {"path": str(run_a), "label": name_a},
        "run_b": {"path": str(run_b), "label": name_b},
        "pair_count": len(key_entries),
        "pairs": key_entries,
    }
    key_path.write_text(json.dumps(key_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "pack_path": str(pack_path),
        "key_path": str(key_path),
        "pair_count": len(key_entries),
        "seed": eff_seed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a randomized blind pairwise A/B pack from two eval runs."
    )
    parser.add_argument("--run-a", type=Path, required=True, help="Baseline run dir or dialogue_only.md.")
    parser.add_argument("--run-b", type=Path, required=True, help="Candidate run dir or dialogue_only.md.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory for blind_pack.md & key.json.")
    parser.add_argument("--seed", type=int, default=None, help="Random seed for reproducible pairing.")
    parser.add_argument("--label-a", default="", help="Human label for run A in key.json.")
    parser.add_argument("--label-b", default="", help="Human label for run B in key.json.")
    parser.add_argument("--no-shuffle-pairs", action="store_true", help="Keep pairs grouped in original scenario order.")
    args = parser.parse_args()

    out_dir = args.out_dir or (BLIND_DIR / f"{args.run_a.name}_vs_{args.run_b.name}")
    res = create_blind_pack(
        run_a=args.run_a,
        run_b=args.run_b,
        out_dir=out_dir,
        seed=args.seed,
        label_a=args.label_a,
        label_b=args.label_b,
        shuffle_pairs=not args.no_shuffle_pairs,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
