#!/usr/bin/env python3
"""Score blind pairwise A/B verdicts against `key.json` using `ab_verdict.py`."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import re
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
AB_VERDICT_PATH = (
    REPO_ROOT / ".agents" / "skills" / "girl-agent-iteration-discipline" / "scripts" / "ab_verdict.py"
)


def _load_ab_verdict_module() -> Any:
    spec = importlib.util.spec_from_file_location("ab_verdict", AB_VERDICT_PATH)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Cannot load ab_verdict.py from {AB_VERDICT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _normalize_choice(raw: str) -> str:
    clean = str(raw or "").strip().split("#", 1)[0].strip().upper()
    if clean in {"A", "VERSION A", "LEFT"}:
        return "A"
    if clean in {"B", "VERSION B", "RIGHT"}:
        return "B"
    if clean in {"平", "TIE", "DRAW", "T", "EQUAL", "平局", "="}:
        return "TIE"
    raise ValueError(f"Unrecognized blind verdict value: {raw!r} (expected A, B, or 平)")


def parse_verdicts_file(path: Path) -> dict[str, str]:
    """Parse verdicts from JSON (`{pair_id: choice}` or list) or text lines (`P01: A`)."""
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Empty verdicts file: {path}")

    if raw.startswith("{") or raw.startswith("["):
        data = json.loads(raw)
        if isinstance(data, dict):
            return {str(k).strip().upper(): _normalize_choice(str(v)) for k, v in data.items()}
        if isinstance(data, list):
            out: dict[str, str] = {}
            for item in data:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("pair_id") or item.get("id") or "").strip().upper()
                val = str(item.get("verdict") or item.get("choice") or "").strip()
                if pid:
                    out[pid] = _normalize_choice(val)
            return out

    out_txt: dict[str, str] = {}
    line_re = re.compile(r"^\s*[-*]?\s*(P\d+)\s*[:：=]\s*([^\s#]+)", re.IGNORECASE)
    for line in raw.splitlines():
        m = line_re.match(line)
        if m:
            out_txt[m.group(1).upper()] = _normalize_choice(m.group(2))
    if not out_txt:
        raise ValueError(f"No verdicts parsed from {path}")
    return out_txt


def score_blind_verdicts(
    *,
    key_data: dict[str, Any],
    verdicts: dict[str, str],
    candidate_arm: str = "run_b",
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Resolve blinded A/B/TIE choices into candidate wins/losses/ties + sign test."""
    ab_mod = _load_ab_verdict_module()
    pairs: list[dict[str, Any]] = list(key_data.get("pairs") or [])
    if not pairs:
        raise ValueError("key.json contains no pairs.")

    # Allow passing either "run_a"/"run_b" or the arm's label name.
    target_arm = candidate_arm
    if target_arm not in {"run_a", "run_b"}:
        if target_arm == str((key_data.get("run_a") or {}).get("label") or ""):
            target_arm = "run_a"
        elif target_arm == str((key_data.get("run_b") or {}).get("label") or ""):
            target_arm = "run_b"
        else:
            raise ValueError(f"Unknown candidate arm/label: {candidate_arm!r}")

    wins = 0
    losses = 0
    ties = 0
    missing: list[str] = []
    details: list[dict[str, Any]] = []

    for pair in pairs:
        pid = str(pair["pair_id"]).upper()
        if pid not in verdicts:
            missing.append(pid)
            continue
        choice = verdicts[pid]
        if choice == "TIE":
            ties += 1
            outcome = "tie"
        else:
            chosen_arm = pair["A_arm"] if choice == "A" else pair["B_arm"]
            if chosen_arm == target_arm:
                wins += 1
                outcome = "win"
            else:
                losses += 1
                outcome = "loss"
        details.append(
            {
                "pair_id": pid,
                "scenario_id": pair["scenario_id"],
                "choice": choice,
                "outcome_for_candidate": outcome,
            }
        )

    n = wins + losses
    p_value = float(ab_mod.one_sided_sign_p(wins, n)) if n > 0 else 1.0
    if n == 0:
        verdict_text = "无有效对"
    elif p_value <= alpha:
        verdict_text = "达到门槛：可宣称更好"
    else:
        verdict_text = "未检出差异：保留更简单的版本"

    return {
        "candidate_arm": target_arm,
        "candidate_label": (key_data.get(target_arm) or {}).get("label", target_arm),
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "effective_n": n,
        "alpha": alpha,
        "p_value": round(p_value, 6),
        "significant": bool(n > 0 and p_value <= alpha),
        "verdict": verdict_text,
        "missing_pairs": missing,
        "details": details,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Unblind pairwise verdicts using key.json and run ab_verdict sign test."
    )
    parser.add_argument("--key", type=Path, required=True, help="Path to key.json.")
    parser.add_argument("--verdicts", type=Path, required=True, help="Path to verdicts file (JSON or P01: A lines).")
    parser.add_argument(
        "--candidate",
        default="run_b",
        help="Which arm is the candidate ('run_b', 'run_a', or label name). Default: run_b.",
    )
    parser.add_argument("--alpha", type=float, default=0.05, help="Significance threshold (default: 0.05).")
    parser.add_argument("--json", action="store_true", help="Output raw JSON summary.")
    args = parser.parse_args()

    key_data = json.loads(args.key.read_text(encoding="utf-8"))
    verdicts = parse_verdicts_file(args.verdicts)
    res = score_blind_verdicts(
        key_data=key_data,
        verdicts=verdicts,
        candidate_arm=args.candidate,
        alpha=args.alpha,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(
        f"候选版本: {res['candidate_label']} ({res['candidate_arm']}) | "
        f"有效对数 n={res['effective_n']} | 胜={res['wins']} / 负={res['losses']} / 平={res['ties']}"
    )
    if res["effective_n"] > 0:
        print(f"单侧符号检验 p={res['p_value']:.4f} (alpha={res['alpha']})")
        if res["losses"] > res["wins"]:
            print("提示：对照版本胜场更多，请确认方向")
    print(f"结论：{res['verdict']}")
    if res["missing_pairs"]:
        print(f"未裁决配对：{', '.join(res['missing_pairs'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
