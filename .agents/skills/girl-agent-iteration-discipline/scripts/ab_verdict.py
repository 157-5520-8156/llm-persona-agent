#!/usr/bin/env python3
"""One-sided sign test verdict calculator for paired blind A/B evaluations."""

from __future__ import annotations

import argparse
import math


def one_sided_sign_p(wins: int, n: int) -> float:
    if n <= 0:
        return 1.0
    total = sum(math.comb(n, k) for k in range(wins, n + 1))
    return total / (2**n)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compute one-sided binomial sign test p-value for blind A/B pairs."
    )
    parser.add_argument("--wins", type=int, required=True, help="Number of wins for candidate.")
    parser.add_argument("--losses", type=int, required=True, help="Number of losses for candidate.")
    parser.add_argument("--ties", type=int, default=0, help="Number of ties (excluded from n).")
    parser.add_argument("--alpha", type=float, default=0.05, help="Significance threshold.")
    args = parser.parse_args()

    if args.wins < 0 or args.losses < 0 or args.ties < 0:
        parser.error("wins, losses, and ties must be non-negative.")

    n = args.wins + args.losses
    print(f"有效对数 n={n} | 胜={args.wins} / 负={args.losses} / 平={args.ties}")

    if n == 0:
        print("结论：无有效对")
        return 0

    p = one_sided_sign_p(args.wins, n)
    print(f"单侧符号检验 p={p:.4f} (alpha={args.alpha})")

    if args.losses > args.wins:
        print("提示：对方版本占优，请交换参数后再检验")

    if p <= args.alpha:
        print("结论：达到门槛：可宣称更好")
    else:
        print("结论：未检出差异：保留更简单的版本")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
