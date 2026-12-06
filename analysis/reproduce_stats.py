#!/usr/bin/env python3
"""
One-command offline statistical reproduction for CoT-Lang-Bench (Phase 1 + Phase 2).

Runs:
  1. Phase 1 (72 runs, MiniMax-M4 2x2 factorial): analysis/stats_v1.py
     - Stratified permutation tests (20,000 perms) + within-cell bootstrap 95% CIs
     - Asserts 100% exact match with committed data/v1/stats_out.json
  2. Phase 2 (109 runs, DeepSeek-Flash + MiniMax-M4): analysis/stats_v2.py
     - Verifies locked pre-unblinding SHA-256 hashes of blind_scores_v2.json
       and blind_thinking_tags_v2.json
     - Stratified permutation tests (20,000 perms) + stratified bootstrap 95% CIs (10,000 reps)
     - Asserts 100% exact match with committed data/v2/stats_v2_out.json

Usage:
  python analysis/reproduce_stats.py          # Verify both Phase 1 & Phase 2
  python analysis/reproduce_stats.py --v1     # Phase 1 only
  python analysis/reproduce_stats.py --v2     # Phase 2 only
  python analysis/reproduce_stats.py --quiet  # Compact pass/fail summary
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ANALYSIS_DIR = Path(__file__).resolve().parent


def run_step(label: str, script_path: Path, quiet: bool) -> float:
    t0 = time.perf_counter()
    print(f"==> Running {label}: {script_path.name}", flush=True)
    proc = subprocess.run(
        [sys.executable, str(script_path)],
        capture_output=quiet,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        if quiet:
            sys.stdout.write(proc.stdout or "")
            sys.stderr.write(proc.stderr or "")
        raise RuntimeError(f"{label} failed with exit code {proc.returncode}")
    if quiet:
        for line in (proc.stdout or "").splitlines():
            if line.startswith("[VERIFIED]") or line.startswith("  VERIFIED"):
                print("   ", line)
    print(f"    [PASS] {label} reproduced in {elapsed:.2f}s\n", flush=True)
    return elapsed


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce all Phase 1 & Phase 2 statistics offline.")
    parser.add_argument("--v1", action="store_true", help="Run Phase 1 (72 runs) only")
    parser.add_argument("--v2", action="store_true", help="Run Phase 2 (109 runs) only")
    parser.add_argument("--quiet", action="store_true", help="Suppress verbose statistical tables")
    args = parser.parse_args()

    run_v1 = args.v1 or (not args.v1 and not args.v2)
    run_v2 = args.v2 or (not args.v1 and not args.v2)

    total_t = 0.0
    if run_v1:
        total_t += run_step("Phase 1 (72 runs, MiniMax-M4 2x2)", ANALYSIS_DIR / "stats_v1.py", args.quiet)
    if run_v2:
        total_t += run_step("Phase 2 (109 runs, DeepSeek + MiniMax)", ANALYSIS_DIR / "stats_v2.py", args.quiet)

    print(f"ALL REQUESTED STATISTICAL PIPELINES REPRODUCED 100% OFFLINE (total {total_t:.2f}s).")


if __name__ == "__main__":
    main()
