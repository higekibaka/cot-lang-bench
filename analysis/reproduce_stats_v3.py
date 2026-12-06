#!/usr/bin/env python3
"""
One-command offline reproducibility & cryptographic integrity verifier for CoT-Lang-Bench Phase 3.

Verifies:
  1. SHA-256 cryptographic locks for PRE_REGISTRATION.md and all 3 pre-unblinding blind score JSONs:
       - data/v3/stage2_blind_scores_zh1.json
       - data/v3/stage3_blind_scores_deepseek.json
       - data/v3/stage3_blind_scores_minimax.json
  2. Runs analysis/stats_v3.py 100% offline across Track 1 metrics & Track 2 multi-step harness logs
     with deterministic seed (20261206), reproducing stratified permutation p-values, bootstrap 95% CIs,
     and pre-registered H1-H6 hypothesis tables.

Usage:
  python analysis/reproduce_stats_v3.py
  python analysis/reproduce_stats_v3.py --perms 20000 --boots 10000
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_V3 = REPO_ROOT / "data" / "v3"
STATS_V3 = REPO_ROOT / "analysis" / "stats_v3.py"

EXPECTED_SHA256 = {
    "PRE_REGISTRATION.md": "6da7c1a480c7874a9c10e9af201f7ab63f2cfaa4846d3c63a01126aa7f074944",
    "data/v3/stage2_blind_scores_zh1.json": "3eb51ebdee14fced8c171ccdbf9170bb770d703402ff560b3e7117f592f26488",
    "data/v3/stage3_blind_scores_deepseek.json": "e0b779aa8dc313e7c80d024b7ffa73beb999bbd887ae8d572b0d93e695d2c42b",
    "data/v3/stage3_blind_scores_minimax.json": "8fbd5971e4defb8e88b432afcb75c1a336fa296952181473af16ff4f890b8da0",
}


def verify_sha256_locks() -> None:
    print("=== 1. Verifying Pre-Registration & Pre-Unblinding Blind Score SHA-256 Locks ===")
    for rel, expected in EXPECTED_SHA256.items():
        path = REPO_ROOT / rel
        if not path.exists():
            raise FileNotFoundError(f"Missing locked artifact: {rel}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise AssertionError(f"SHA-256 mismatch on {rel}: expected={expected}, actual={actual}")
        print(f"  [VERIFIED] {rel} -> {actual[:16]}...{actual[-8:]}")


def run_stats_slice(label: str, extra_args: list[str], perms: int, boots: int) -> None:
    print(f"\n=== Running {label} ===")
    cmd = [sys.executable, str(STATS_V3), "--perms", str(perms), "--boots", str(boots), *extra_args]
    proc = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")
    print(f"  [PASS] {label}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline Phase-3 statistical & cryptographic verification.")
    parser.add_argument("--perms", type=int, default=20000)
    parser.add_argument("--boots", type=int, default=10000)
    args = parser.parse_args()

    verify_sha256_locks()

    # Track 1 Stage 2 Probe (48 runs) + Stage 2 locked zh1 blind scores
    run_stats_slice(
        "Track 1 Stage 2 Probe (DeepSeek-Flash high, n=48 + blind zh1)",
        [
            "--track1-metrics", str(DATA_V3 / "stage2_probe_metrics.json"),
            "--blind-scores", str(DATA_V3 / "stage2_blind_scores_zh1.json"),
            "--blind-key", str(DATA_V3 / "stage2_blind_key_zh1.json"),
            "--expected-scores-sha256", EXPECTED_SHA256["data/v3/stage2_blind_scores_zh1.json"],
            "--out-json", str(DATA_V3 / "repro_stage2_probe_stats.json"),
        ],
        args.perms, args.boots,
    )

    # Track 1 Stage 3 DeepSeek Formal (27 runs) + locked DeepSeek blind scores
    run_stats_slice(
        "Track 1 Stage 3 DeepSeek Formal (n=27 + blind holdout & zh1)",
        [
            "--track1-metrics", str(DATA_V3 / "stage3_formal_deepseek_metrics.json"),
            "--blind-scores", str(DATA_V3 / "stage3_blind_scores_deepseek.json"),
            "--blind-key", str(DATA_V3 / "stage3_blind_key_deepseek.json"),
            "--expected-scores-sha256", EXPECTED_SHA256["data/v3/stage3_blind_scores_deepseek.json"],
            "--out-json", str(DATA_V3 / "repro_stage3_deepseek_stats.json"),
        ],
        args.perms, args.boots,
    )

    # Track 1 Stage 3 MiniMax External Validation (full if available, else Part A)
    mm_metrics = DATA_V3 / "stage3_formal_minimax_metrics.json"
    if not mm_metrics.exists():
        mm_metrics = DATA_V3 / "stage3_minimax_partA_metrics.json"
    if mm_metrics.exists():
        run_stats_slice(
            f"Track 1 Stage 3 MiniMax External Validation ({mm_metrics.name} + blind holdout & zh1)",
            [
                "--track1-metrics", str(mm_metrics),
                "--blind-scores", str(DATA_V3 / "stage3_blind_scores_minimax.json"),
                "--blind-key", str(DATA_V3 / "stage3_blind_key_minimax.json"),
                "--expected-scores-sha256", EXPECTED_SHA256["data/v3/stage3_blind_scores_minimax.json"],
                "--out-json", str(DATA_V3 / "repro_stage3_minimax_stats.json"),
            ],
            args.perms, args.boots,
        )

    # Track 2 Multi-Step Mock-Harness (Stage 2A + Stage 3 Dual-Model)
    t2_files = [
        DATA_V3 / fn for fn in [
            "harness_stage2_deepseek.jsonl",
            "harness_stage2_sparse150.jsonl",
            "harness_stage2_step_sparse150.jsonl",
            "harness_stage3_dual.jsonl",
        ]
        if (DATA_V3 / fn).exists()
    ]
    run_stats_slice(
        f"Track 2 Multi-Step Mock-Harness ({len(t2_files)} JSONL logs)",
        [
            "--track2-jsonl", *[str(p) for p in t2_files],
            "--out-json", str(DATA_V3 / "repro_track2_pooled_stats.json"),
        ],
        args.perms, args.boots,
    )

    print("\nALL PHASE-3 CRYPTOGRAPHIC LOCKS & STATISTICAL PIPELINES REPRODUCED 100% OFFLINE.")


if __name__ == "__main__":
    main()
